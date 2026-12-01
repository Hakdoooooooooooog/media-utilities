from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.request
import webbrowser
import zipfile
import customtkinter as ctk

from shared.config_store import BASE_DIR
from shared.ui_styles import (
    APP_BG,
    BORDER_SUBTLE,
    DEFAULT_ACCENT,
    DEFAULT_ACCENT_HOVER,
    DONE_TEXT,
    ERR_TEXT,
    FONT_MICRO,
    FONT_SECTION,
    FONT_SMALL,
    FONT_SMALL_BOLD,
    INPUT_BG,
    SMALL_BTN_STYLE,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
)

def _resolve_app_version() -> str:
    try:
        from shared._version import APP_VERSION as stamped  # type: ignore[import-not-found]
        if stamped:
            return str(stamped).lstrip("vV")
    except Exception:
        pass
    if not getattr(sys, "frozen", False):
        try:
            res = subprocess.run(
                ["git", "describe", "--tags", "--abbrev=0"],
                cwd=BASE_DIR,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip().lstrip("vV")
        except Exception:
            pass
    return "0.0.0-dev"


APP_VERSION = _resolve_app_version()
GITHUB_REPO = "Hakdoooooooooooog/media-utilities"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

_INLINE_MD_RE = re.compile(r"(\*\*`[^`]+`\*\*|\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)]+\))")


@dataclass
class ReleaseInfo:
    version: str
    tag_name: str
    name: str
    notes: str
    html_url: str
    zip_url: str | None
    sha256_url: str | None


def parse_version(tag: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", tag or "")
    return tuple(int(n) for n in nums[:4]) if nums else (0,)


def is_newer_version(latest: str, current: str = APP_VERSION) -> bool:
    a = parse_version(latest)
    b = parse_version(current)
    max_len = max(len(a), len(b))
    return a + (0,) * (max_len - len(a)) > b + (0,) * (max_len - len(b))


def fetch_latest_release(timeout: int = 10) -> ReleaseInfo:
    req = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"MediaUtilities/{APP_VERSION}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    tag = str(data.get("tag_name") or "").strip()
    version = tag.lstrip("vV") or "0.0.0"
    name = str(data.get("name") or tag or f"v{version}").strip()
    notes = str(data.get("body") or "No release notes provided.").strip()
    html_url = str(data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases/latest")

    zip_url = None
    sha_url = None
    for asset in data.get("assets", []):
        aname = str(asset.get("name") or "").lower()
        dl = asset.get("browser_download_url")
        if not dl:
            continue
        if aname.endswith(".zip") and "win" in aname:
            zip_url = str(dl)
        elif aname.endswith(".zip") and zip_url is None:
            zip_url = str(dl)
        elif aname.endswith(".sha256"):
            sha_url = str(dl)

    return ReleaseInfo(
        version=version,
        tag_name=tag or f"v{version}",
        name=name,
        notes=notes,
        html_url=html_url,
        zip_url=zip_url,
        sha256_url=sha_url,
    )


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
    tb.tag_configure("codeblock", font=("Consolas", 9), foreground="#bae6fd", background="#141c27", lmargin1=12, lmargin2=12)
    tb.tag_configure("link", font=("Segoe UI", 10, "underline"), foreground="#60a5fa")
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
                tb.insert("end", label, (base_tag, "link"))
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
            tb.insert("end", "─" * 58 + "\n", ("rule",))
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


def _download_and_apply_windows_update(
    release: ReleaseInfo,
    progress_cb: Callable[[str, float], None],
    on_ready_to_exit: Callable[[], object],
):
    if not release.zip_url:
        raise RuntimeError("No downloadable Windows ZIP asset was found on this release.")

    update_root = tempfile.mkdtemp(prefix="media_util_update_")
    zip_path = os.path.join(update_root, "update.zip")
    extract_dir = os.path.join(update_root, "extracted")
    os.makedirs(extract_dir, exist_ok=True)

    headers = {"User-Agent": f"MediaUtilities/{APP_VERSION}"}
    req = urllib.request.Request(release.zip_url, headers=headers)

    progress_cb(f"Downloading {release.tag_name}...", 0.05)
    hasher = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=120) as resp, open(zip_path, "wb") as out_f:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            out_f.write(chunk)
            hasher.update(chunk)
            done += len(chunk)
            if total > 0:
                mb_done = done / (1024 * 1024)
                mb_tot = total / (1024 * 1024)
                progress_cb(
                    f"Downloading {release.tag_name} ({mb_done:.1f} / {mb_tot:.1f} MB)...",
                    0.05 + 0.70 * min(done / total, 1.0),
                )

    if release.sha256_url:
        progress_cb("Verifying SHA-256 checksum...", 0.78)
        sha_req = urllib.request.Request(release.sha256_url, headers=headers)
        with urllib.request.urlopen(sha_req, timeout=20) as resp:
            expected_line = resp.read().decode("utf-8", errors="ignore").strip()
        expected_hash = expected_line.split()[0].lower() if expected_line else ""
        actual_hash = hasher.hexdigest().lower()
        if expected_hash and expected_hash != actual_hash:
            raise RuntimeError("Downloaded update failed SHA-256 checksum verification.")

    progress_cb("Extracting update...", 0.85)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)

    source_root = extract_dir
    for root, _dirs, files in os.walk(extract_dir):
        if any(f.lower() == "mediautilities.exe" for f in files):
            source_root = root
            break

    target_dir = os.path.abspath(BASE_DIR)
    exe_path = os.path.join(target_dir, "MediaUtilities.exe")
    bat_path = os.path.join(update_root, "apply_update.bat")

    bat_content = (
        "@echo off\r\n"
        "timeout /t 2 /nobreak >nul\r\n"
        f'robocopy "{source_root}" "{target_dir}" /E /R:5 /W:1 >nul\r\n'
        f'start "" "{exe_path}"\r\n'
        f'rmdir /s /q "{update_root}" >nul 2>&1\r\n'
    )
    with open(bat_path, "w", encoding="utf-8") as f:
        f.write(bat_content)

    progress_cb("Restarting to apply update...", 1.0)
    subprocess.Popen(
        ["cmd", "/c", bat_path],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        close_fds=True,
    )
    on_ready_to_exit()


class UpdateDialog(ctk.CTkToplevel):
    """Modal showing formatted release notes and one-click install for a newer GitHub release."""

    def __init__(self, master, release: ReleaseInfo, on_exit_for_update: Callable[[], None]):
        super().__init__(master)
        self.title(f"Update Available — {release.tag_name}")
        self.geometry("640x460")
        self.minsize(520, 380)
        self.configure(fg_color=APP_BG)
        try:
            self.transient(master)
        except Exception:
            pass

        self._release = release
        self._on_exit_for_update = on_exit_for_update
        self._installing = False

        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _e: self._on_close())
        self.after(20, self._bring_to_front)

    def _bring_to_front(self):
        try:
            self.lift()
            self.attributes("-topmost", True)
            self.focus_force()
            self.after(150, lambda: self.winfo_exists() and self.attributes("-topmost", False))
        except Exception:
            pass

    def _build(self):
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=18, pady=(14, 6))

        ctk.CTkLabel(
            hdr,
            text=f"New Version Available: v{APP_VERSION} → {self._release.tag_name}",
            font=FONT_SECTION,
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            hdr,
            text=self._release.name,
            font=FONT_MICRO,
            text_color=TEXT_SECONDARY,
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        ctk.CTkLabel(
            self, text="Release Notes", font=FONT_SMALL_BOLD, text_color=TEXT_SECONDARY, anchor="w"
        ).pack(fill="x", padx=18, pady=(4, 4))

        notes_box = ctk.CTkTextbox(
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
        notes_box.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        _render_markdown_into_textbox(notes_box, self._release.notes)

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
            command=lambda: webbrowser.open(self._release.html_url),
            **SMALL_BTN_STYLE,
        ).pack(side="left")

        self.later_btn = ctk.CTkButton(
            btn_row, text="Later", width=72, command=self._on_close, **SMALL_BTN_STYLE
        )
        self.later_btn.pack(side="right")

        can_self_update = (
            os.name == "nt"
            and getattr(sys, "frozen", False)
            and bool(self._release.zip_url)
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
        else:
            note = (
                "Running from source — download the release or run 'git pull' to update."
                if not getattr(sys, "frozen", False)
                else "Open GitHub to download the latest build."
            )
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
                command=lambda: webbrowser.open(self._release.html_url),
            )
            self.install_btn.pack(side="right", padx=(0, 8))

    def _start_install(self):
        if self._installing:
            return
        self._installing = True
        self.install_btn.configure(state="disabled")
        self.later_btn.configure(state="disabled")
        self.progress.pack(fill="x", padx=18, pady=(4, 2), before=self.later_btn.master)

        def _prog(msg: str, frac: float):
            def _ui():
                if self.winfo_exists():
                    self.status_lbl.configure(text=msg, text_color=DONE_TEXT if frac >= 1.0 else "#60a5fa")
                    self.progress.set(min(max(frac, 0.0), 1.0))

            self.after(0, _ui)

        def _worker():
            try:
                _download_and_apply_windows_update(
                    self._release,
                    progress_cb=_prog,
                    on_ready_to_exit=lambda: self.after(150, self._on_exit_for_update),
                )
            except Exception as exc:
                def _fail():
                    self._installing = False
                    if self.winfo_exists():
                        self.install_btn.configure(state="normal")
                        self.later_btn.configure(state="normal")
                        self.status_lbl.configure(text=f"Update failed: {exc}", text_color=ERR_TEXT)

                self.after(0, _fail)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_close(self):
        if not self._installing:
            self.destroy()