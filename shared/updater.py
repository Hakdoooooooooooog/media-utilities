from __future__ import annotations

import contextlib
import os
import re
import sys
import threading
import tkinter as tk
import webbrowser
from collections.abc import Callable

import customtkinter as ctk

from shared.constants import GITHUB_ALLOWED_HOSTS
from shared.logging_setup import get_logger
from shared.security import validate_https_url
from shared.ui_styles import (
    APP_BG,
    BORDER_SUBTLE,
    DANGER_BG,
    DANGER_HOVER,
    DANGER_TEXT,
    DEFAULT_ACCENT,
    DEFAULT_ACCENT_HOVER,
    DONE_TEXT,
    ERR_TEXT,
    FONT_MICRO,
    FONT_SECTION,
    FONT_SMALL,
    FONT_SMALL_BOLD,
    INPUT_BG,
    MENU_STYLE,
    SMALL_BTN_STYLE,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
)
from shared.updater_core import (
    ReleaseInfo,
    build_combined_history_markdown,
    download_and_apply_windows_update,
    fetch_latest_release,
    fetch_release_history,
    format_release_date,
    select_windows_release_assets,
)
from shared.version import get_app_version, is_newer_version, parse_semver

logger = get_logger(__name__)

_INLINE_MD_RE = re.compile(r"(\*\*`[^`]+`\*\*|\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)]+\))")

parse_version = parse_semver

__all__ = [
    "ReleaseInfo",
    "UpdateDialog",
    "build_combined_history_markdown",
    "fetch_latest_release",
    "fetch_release_history",
    "format_release_date",
    "get_app_version",
    "is_newer_version",
    "parse_version",
    "select_windows_release_assets",
]


def __getattr__(name: str):
    if name == "APP_VERSION":
        return get_app_version()
    raise AttributeError(name)


def _render_markdown_into_textbox(textbox: ctk.CTkTextbox, md_text: str) -> None:
    """Renders GitHub release-note Markdown cleanly inside a CTkTextbox using Tk tags."""
    tb = textbox._textbox  # Underlying tk.Text widget
    tb.configure(state="normal")
    tb.delete("1.0", "end")

    tb.tag_configure("h1", font=("Segoe UI", 14, "bold"), foreground="#f8fafc", spacing1=6, spacing3=4)
    tb.tag_configure("h2", font=("Segoe UI", 12, "bold"), foreground="#93c5fd", spacing1=10, spacing3=3)
    tb.tag_configure("h3", font=("Segoe UI", 11, "bold"), foreground="#e2e8f0", spacing1=8, spacing3=2)
    tb.tag_configure("body", font=("Segoe UI", 10), foreground="#cbd5e1", spacing3=2)
    tb.tag_configure("bullet", font=("Segoe UI", 10), foreground="#cbd5e1", lmargin1=10, lmargin2=22, spacing3=3)
    tb.tag_configure("bold", font=("Segoe UI", 10, "bold"), foreground="#f1f5f9")
    tb.tag_configure("code", font=("Consolas", 10), foreground="#93c5fd")
    tb.tag_configure(
        "codeblock", font=("Consolas", 9), foreground="#bae6fd", background="#141c27", lmargin1=12, lmargin2=12
    )
    tb.tag_configure("rule", font=("Segoe UI", 4), foreground="#262d37", spacing1=4, spacing3=4)

    def _insert_inline(text: str, base_tag: str) -> None:
        pos = 0
        for m in _INLINE_MD_RE.finditer(text):
            if m.start() > pos:
                tb.insert("end", text[pos : m.start()], (base_tag,))
            tok = m.group(0)
            if tok.startswith("**`") and tok.endswith("`**"):
                tb.insert("end", tok[3:-3], (base_tag, "code"))
            elif tok.startswith("**") and tok.endswith("**"):
                tb.insert("end", tok[2:-2].replace("`", ""), (base_tag, "bold"))
            elif tok.startswith("`") and tok.endswith("`"):
                tb.insert("end", tok[1:-1], (base_tag, "code"))
            elif tok.startswith("[") and "](" in tok:
                label = tok[1 : tok.index("](")]
                tb.insert("end", label, (base_tag, "bold"))
            pos = m.end()
        if pos < len(text):
            tb.insert("end", text[pos:], (base_tag,))

    in_code_fence = False
    for raw_line in md_text.replace("\r\n", "\n").split("\n"):
        stripped = raw_line.strip()

        if stripped.startswith("```"):
            in_code_fence = not in_code_fence
            continue

        if in_code_fence:
            tb.insert("end", raw_line + "\n", ("codeblock",))
            continue

        if not stripped:
            tb.insert("end", "\n")
            continue

        if stripped in ("---", "***", "___"):
            tb.insert("end", "─" * 64 + "\n", ("rule",))
            continue

        if stripped.startswith("### "):
            _insert_inline(stripped[4:].strip(), "h3")
            tb.insert("end", "\n")
        elif stripped.startswith("## "):
            _insert_inline(stripped[3:].strip(), "h2")
            tb.insert("end", "\n")
        elif stripped.startswith("# "):
            _insert_inline(stripped[2:].strip(), "h1")
            tb.insert("end", "\n")
        elif stripped.startswith("- ") or stripped.startswith("* "):
            tb.insert("end", "•  ", ("bullet",))
            _insert_inline(stripped[2:].strip(), "bullet")
            tb.insert("end", "\n")
        else:
            _insert_inline(stripped, "body")
            tb.insert("end", "\n")

    tb.configure(state="disabled")


def _dedupe_releases(primary: ReleaseInfo, extra: list[ReleaseInfo] | None) -> list[ReleaseInfo]:
    items = list(extra) if extra else [primary]
    if not any(r.tag_name == primary.tag_name for r in items):
        items.insert(0, primary)
    seen: set[str] = set()
    unique: list[ReleaseInfo] = []
    for rel in items:
        key = rel.tag_name or rel.version
        if key in seen:
            continue
        seen.add(key)
        unique.append(rel)
    return unique


class UpdateDialog(ctk.CTkToplevel):
    """Modal showing release notes, full release history, and verified one-click update install."""

    def __init__(
        self,
        master,
        release: ReleaseInfo,
        on_exit_for_update: Callable[[], None],
        releases: list[ReleaseInfo] | None = None,
    ):
        super().__init__(master)
        self._releases = _dedupe_releases(release, releases)
        self._release = self._releases[0]
        self._selected_release = self._release
        self._on_exit_for_update = on_exit_for_update
        self._installing = False
        self._cancel_event = threading.Event()
        self._app_ver = get_app_version()
        self._has_update = is_newer_version(self._release.version, self._app_ver)

        title_text = (
            f"Update Available — {self._release.tag_name}"
            if self._has_update
            else f"Release History — v{self._app_ver}"
        )
        self.title(title_text)
        self.geometry("760x500")
        self.minsize(620, 420)
        self.configure(fg_color=APP_BG)
        with contextlib.suppress(tk.TclError):
            self.transient(master)

        self._view_var = tk.StringVar(value="Selected Release")
        self._version_label_var = tk.StringVar(value="")
        self._label_to_release: dict[str, ReleaseInfo] = {}

        self._build()
        self._refresh_release_selector()
        self._render_notes()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", self._on_escape)
        self.after(20, self._bring_to_front)

        if len(self._releases) <= 1:
            self._load_history_async()

    def _bring_to_front(self) -> None:
        try:
            if not self.winfo_exists():
                return
            self.lift()
            self.focus_force()
            self.grab_set()
        except tk.TclError:
            pass

    def _open_release_page(self) -> None:
        target = self._release if self._view_var.get() == "All History" else self._selected_release
        try:
            safe_url = validate_https_url(target.html_url, GITHUB_ALLOWED_HOSTS)
            webbrowser.open(safe_url)
        except Exception as exc:
            logger.warning("Blocked or failed opening release URL: %s", exc)
            self.status_lbl.configure(text="Could not open GitHub URL.", text_color=ERR_TEXT)

    def _format_selector_label(self, rel: ReleaseInfo, idx: int) -> str:
        tags: list[str] = []
        if idx == 0:
            tags.append("Latest")
        if rel.version.lstrip("vV") == self._app_ver.lstrip("vV"):
            tags.append("Current")
        if rel.prerelease:
            tags.append("Pre")
        date_str = format_release_date(rel.published_at)
        parts = [rel.tag_name]
        if date_str:
            parts.append(date_str)
        if tags:
            parts.append(f"({', '.join(tags)})")
        return "  •  ".join(parts)

    def _refresh_release_selector(self) -> None:
        self._label_to_release.clear()
        labels: list[str] = []
        selected_label: str | None = None
        for idx, rel in enumerate(self._releases):
            lbl = self._format_selector_label(rel, idx)
            self._label_to_release[lbl] = rel
            labels.append(lbl)
            if rel.tag_name == self._selected_release.tag_name:
                selected_label = lbl
        if not labels:
            return
        self.version_menu.configure(values=labels)
        chosen = selected_label or labels[0]
        self._version_label_var.set(chosen)
        self._selected_release = self._label_to_release[chosen]

    def _on_version_selected(self, label: str) -> None:
        rel = self._label_to_release.get(label)
        if rel is None:
            return
        self._selected_release = rel
        self._view_var.set("Selected Release")
        self._sync_toolbar_state()
        self._render_notes()

    def _on_view_mode_changed(self, _mode: str) -> None:
        self._sync_toolbar_state()
        self._render_notes()

    def _sync_toolbar_state(self) -> None:
        is_all = self._view_var.get() == "All History"
        self.version_menu.configure(state="disabled" if is_all else "normal")

    def _render_notes(self) -> None:
        if self._view_var.get() == "All History":
            md = build_combined_history_markdown(self._releases, self._app_ver)
            self.release_sub_lbl.configure(text=f"Showing {len(self._releases)} release(s)")
        else:
            rel = self._selected_release
            date_str = format_release_date(rel.published_at)
            sub = f"{rel.name}  •  {date_str}" if date_str and rel.name else (rel.name or date_str)
            self.release_sub_lbl.configure(text=sub)
            md = rel.notes
        _render_markdown_into_textbox(self.notes_box, md)

    def _load_history_async(self) -> None:
        def _worker() -> None:
            try:
                history = fetch_release_history(limit=15, timeout=10)
            except Exception as exc:
                logger.debug("Release history fetch skipped: %s", exc)
                return

            def _apply() -> None:
                if not self.winfo_exists():
                    return
                self._releases = _dedupe_releases(self._release, history)
                self._refresh_release_selector()
                self._render_notes()

            with contextlib.suppress(tk.TclError):
                if self.winfo_exists():
                    self.after(0, _apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _build(self) -> None:
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=18, pady=(14, 6))

        if self._has_update:
            heading = f"New Version Available: v{self._app_ver} → {self._release.tag_name}"
        else:
            heading = f"Up to Date — Media Utilities v{self._app_ver}"

        ctk.CTkLabel(
            hdr,
            text=heading,
            font=FONT_SECTION,
            text_color=TEXT_PRIMARY if self._has_update else DONE_TEXT,
            anchor="w",
        ).pack(fill="x")
        self.release_sub_lbl = ctk.CTkLabel(
            hdr,
            text=self._release.name,
            font=FONT_MICRO,
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.release_sub_lbl.pack(fill="x", pady=(2, 0))

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=18, pady=(4, 6))

        self.view_seg = ctk.CTkSegmentedButton(
            bar,
            values=["Selected Release", "All History"],
            variable=self._view_var,
            command=self._on_view_mode_changed,
            height=28,
            font=FONT_MICRO,
            width=220,
        )
        self.view_seg.pack(side="left")

        self.version_menu = ctk.CTkOptionMenu(
            bar,
            values=[self._release.tag_name],
            variable=self._version_label_var,
            command=self._on_version_selected,
            width=260,
            **{**MENU_STYLE, "height": 28, "font": FONT_MICRO},
        )
        self.version_menu.pack(side="right")

        self.notes_box = ctk.CTkTextbox(
            self,
            fg_color=INPUT_BG,
            text_color="#d5deea",
            font=FONT_SMALL,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=8,
            wrap="word",
            padx=8,
            pady=6,
        )
        self.notes_box.pack(fill="both", expand=True, padx=18, pady=(0, 10))

        self.status_lbl = ctk.CTkLabel(
            self, text="", font=FONT_MICRO, text_color=TEXT_MUTED, anchor="w"
        )
        self.status_lbl.pack(fill="x", padx=18)

        self.progress = ctk.CTkProgressBar(
            self, height=6, fg_color=BORDER_SUBTLE, progress_color=DEFAULT_ACCENT, corner_radius=999
        )
        self.progress.set(0)

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(fill="x", padx=18, pady=(8, 14))

        ctk.CTkButton(
            btn_row,
            text="View on GitHub",
            width=116,
            command=self._open_release_page,
            **SMALL_BTN_STYLE,
        ).pack(side="left")

        close_text = "Later" if self._has_update else "Close"
        self.later_btn = ctk.CTkButton(
            btn_row, text=close_text, width=76, command=self._on_close, **SMALL_BTN_STYLE
        )
        self.later_btn.pack(side="right")

        can_self_update = (
            self._has_update
            and os.name == "nt"
            and getattr(sys, "frozen", False)
            and bool(self._release.zip_url)
            and bool(self._release.sha256_url)
        )
        if can_self_update:
            self.install_btn = ctk.CTkButton(
                btn_row,
                text="Download & Install",
                width=142,
                height=30,
                font=FONT_SMALL_BOLD,
                fg_color=DEFAULT_ACCENT,
                hover_color=DEFAULT_ACCENT_HOVER,
                corner_radius=7,
                command=self._start_install,
            )
            self.install_btn.pack(side="right", padx=(0, 8))
        elif self._has_update:
            if not getattr(sys, "frozen", False):
                note = "Running from source — download the release or run 'git pull' to update."
            elif self._release.zip_url and not self._release.sha256_url:
                note = "Release checksum missing — download manually from GitHub."
            else:
                note = "Open GitHub to download the latest build."
            self.status_lbl.configure(text=note, text_color=TEXT_SECONDARY)
            self.install_btn = ctk.CTkButton(
                btn_row,
                text="Download Release",
                width=136,
                height=30,
                font=FONT_SMALL_BOLD,
                fg_color=DEFAULT_ACCENT,
                hover_color=DEFAULT_ACCENT_HOVER,
                corner_radius=7,
                command=self._open_release_page,
            )
            self.install_btn.pack(side="right", padx=(0, 8))
        else:
            self.status_lbl.configure(
                text=f"Running latest available build (latest tag: {self._release.tag_name}).",
                text_color=TEXT_SECONDARY,
            )
            self.install_btn = None

    def _start_install(self) -> None:
        if self._installing or self.install_btn is None:
            return
        self._installing = True
        self._cancel_event.clear()
        self.install_btn.configure(state="disabled")
        self.later_btn.configure(
            text="Cancel",
            fg_color=DANGER_BG,
            hover_color=DANGER_HOVER,
            text_color=DANGER_TEXT,
            command=self._cancel_install,
        )
        self.progress.pack(fill="x", padx=18, pady=(4, 2), before=self.later_btn.master)

        def _prog(msg: str, frac: float) -> None:
            def _ui() -> None:
                if self.winfo_exists():
                    self.status_lbl.configure(text=msg, text_color=DONE_TEXT if frac >= 1.0 else "#60a5fa")
                    self.progress.set(min(max(frac, 0.0), 1.0))

            with contextlib.suppress(tk.TclError):
                if self.winfo_exists():
                    self.after(0, _ui)

        def _worker() -> None:
            try:
                download_and_apply_windows_update(
                    self._release,
                    progress_cb=_prog,
                    on_ready_to_exit=lambda: self.winfo_exists() and self.after(150, self._on_exit_for_update),
                    cancel_event=self._cancel_event,
                )
            except Exception as exc:
                logger.exception("Self-update failed: %s", exc)
                cancelled = self._cancel_event.is_set()

                def _fail() -> None:
                    self._installing = False
                    if self.winfo_exists():
                        if self.install_btn is not None:
                            self.install_btn.configure(state="normal")
                        self.later_btn.configure(
                            text="Later",
                            fg_color=SMALL_BTN_STYLE["fg_color"],
                            hover_color=SMALL_BTN_STYLE["hover_color"],
                            text_color=SMALL_BTN_STYLE["text_color"],
                            command=self._on_close,
                        )
                        msg = "Update cancelled." if cancelled else "Update failed. Check Activity Log for details."
                        self.status_lbl.configure(text=msg, text_color=ERR_TEXT)

                with contextlib.suppress(tk.TclError):
                    if self.winfo_exists():
                        self.after(0, _fail)

        threading.Thread(target=_worker, daemon=True).start()

    def _cancel_install(self) -> None:
        if self._installing:
            self._cancel_event.set()
            self.later_btn.configure(state="disabled")
            self.status_lbl.configure(text="Cancelling update...", text_color=TEXT_SECONDARY)

    def _on_escape(self, _event=None) -> str:
        if self._installing:
            self._cancel_install()
        else:
            self._on_close()
        return "break"

    def _on_close(self) -> None:
        if self._installing:
            self._cancel_install()
            return
        with contextlib.suppress(tk.TclError):
            self.grab_release()
        self.destroy()
