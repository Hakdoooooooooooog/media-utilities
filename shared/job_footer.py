from __future__ import annotations

import contextlib
import tkinter as tk
from collections import deque
from collections.abc import Callable
from datetime import datetime
from tkinter import filedialog

import customtkinter as ctk

from shared.ui_styles import (
    APP_BG,
    BORDER_SUBTLE,
    BTN_HOVER,
    DANGER_BG,
    DANGER_HOVER,
    DANGER_TEXT,
    DEFAULT_ACCENT,
    DEFAULT_ACCENT_HOVER,
    DONE_COLOR,
    DONE_HOVER,
    DONE_TEXT,
    ERR_COLOR,
    ERR_TEXT,
    FONT_MICRO,
    FONT_MICRO_BOLD,
    FONT_MONO_SMALL,
    FONT_SECTION,
    FONT_SMALL,
    INPUT_BG,
    SMALL_BTN_STYLE,
    SURFACE_ALT,
    SURFACE_BG,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    WARN_TEXT,
)

MAX_LOG_LINES = 500


class _LogModal(ctk.CTkToplevel):
    """Popout modal for viewing, filtering, copying, exporting, and clearing Activity Logs."""

    def __init__(
        self,
        master,
        get_entries: Callable[[], list[tuple[str, str]]],
        on_clear: Callable[[], None],
    ):
        super().__init__(master)
        self.title("Activity Log — Media Utilities")
        self.geometry("720x400")
        self.minsize(520, 280)
        self.configure(fg_color=APP_BG)
        self._get_entries = get_entries
        self._on_clear = on_clear
        self._filter_var = tk.StringVar(value="All")
        self._copy_reset_timer: str | None = None

        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=16, pady=(12, 8))

        ctk.CTkLabel(hdr, text="Activity Log", font=FONT_SECTION, text_color=TEXT_PRIMARY).pack(side="left")

        filter_seg = ctk.CTkSegmentedButton(
            hdr,
            values=["All", "WARN+", "ERR"],
            variable=self._filter_var,
            command=lambda _v: self.sync_entries(self._get_entries()),
            height=26,
            font=FONT_MICRO,
            width=150,
        )
        filter_seg.pack(side="left", padx=(14, 0))

        close_btn = ctk.CTkButton(hdr, text="Close", width=64, command=self.withdraw, **SMALL_BTN_STYLE)
        close_btn.pack(side="right")

        clear_btn = ctk.CTkButton(hdr, text="Clear", width=64, command=self._clear, **SMALL_BTN_STYLE)
        clear_btn.pack(side="right", padx=(0, 6))

        export_btn = ctk.CTkButton(hdr, text="Export", width=68, command=self._export_log, **SMALL_BTN_STYLE)
        export_btn.pack(side="right", padx=(0, 6))

        self.copy_btn = ctk.CTkButton(hdr, text="Copy All", width=76, command=self._copy_all, **SMALL_BTN_STYLE)
        self.copy_btn.pack(side="right", padx=(0, 6))

        self.textbox = ctk.CTkTextbox(
            self,
            fg_color=INPUT_BG,
            text_color="#cbd5e1",
            font=FONT_MONO_SMALL,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=8,
            wrap="word",
        )
        self.textbox.pack(fill="both", expand=True, padx=16, pady=(0, 14))
        tb = self.textbox._textbox
        tb.tag_configure("INFO", foreground="#cbd5e1")
        tb.tag_configure("OK", foreground=DONE_TEXT)
        tb.tag_configure("WARN", foreground=WARN_TEXT)
        tb.tag_configure("ERR", foreground=ERR_TEXT)
        self.textbox.configure(state="disabled")

        self.protocol("WM_DELETE_WINDOW", self.withdraw)
        self.bind("<Escape>", self._on_escape)
        self.sync_entries(get_entries())

    def _on_escape(self, _event=None) -> str:
        self.withdraw()
        return "break"

    def _passes_filter(self, level: str) -> bool:
        filt = self._filter_var.get()
        if filt == "ERR":
            return level == "ERR"
        if filt == "WARN+":
            return level in ("WARN", "ERR")
        return True

    def sync_entries(self, entries: list[tuple[str, str]]) -> None:
        tb = self.textbox._textbox
        tb.configure(state="normal")
        tb.delete("1.0", "end")
        for level, line in entries:
            if self._passes_filter(level):
                tb.insert("end", line, (level if level in ("INFO", "OK", "WARN", "ERR") else "INFO",))
        tb.see("end")
        tb.configure(state="disabled")

    def append_entry(self, level: str, line: str) -> None:
        if not self._passes_filter(level):
            return
        tb = self.textbox._textbox
        near_bottom = tb.yview()[1] >= 0.98
        tb.configure(state="normal")
        tb.insert("end", line, (level if level in ("INFO", "OK", "WARN", "ERR") else "INFO",))
        line_count = int(tb.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            excess = line_count - MAX_LOG_LINES
            tb.delete("1.0", f"{excess + 1}.0")
        if near_bottom:
            tb.see("end")
        tb.configure(state="disabled")

    def _copy_all(self) -> None:
        text = self.textbox.get("1.0", "end-1c")
        self.clipboard_clear()
        self.clipboard_append(text)
        self.copy_btn.configure(text="Copied!")
        if self._copy_reset_timer:
            with contextlib.suppress(tk.TclError, ValueError):
                self.after_cancel(self._copy_reset_timer)
        self._copy_reset_timer = self.after(
            1500, lambda: self.winfo_exists() and self.copy_btn.configure(text="Copy All")
        )

    def _export_log(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = filedialog.asksaveasfilename(
            parent=self,
            title="Export Activity Log",
            initialfile=f"media_utilities_log_{stamp}.txt",
            defaultextension=".txt",
            filetypes=[("Text log", "*.txt *.log"), ("All files", "*.*")],
        )
        if not path:
            return
        entries = self._get_entries()
        with open(path, "w", encoding="utf-8") as f:
            f.write("".join(line for _lvl, line in entries))

    def _clear(self) -> None:
        self._on_clear()
        self.sync_entries([])


class JobActionBar(ctk.CTkFrame):
    """Inline primary action row pinned above the status bar."""

    def __init__(
        self,
        parent,
        on_run: Callable[[], None],
        on_cancel: Callable[[], None],
        on_open_folder: Callable[[], None],
        add_tooltip: Callable,
    ):
        super().__init__(parent, fg_color="transparent")

        self.run_btn = ctk.CTkButton(
            self,
            text="Compress",
            width=146,
            height=34,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            fg_color=DEFAULT_ACCENT,
            hover_color=DEFAULT_ACCENT_HOVER,
            corner_radius=8,
            command=on_run,
        )
        self.run_btn.pack(side="left", padx=(0, 8))
        add_tooltip(self.run_btn, "Run the active tool (Ctrl+Enter).")

        self.cancel_btn = ctk.CTkButton(
            self,
            text="Cancel",
            width=92,
            height=34,
            font=FONT_SMALL,
            fg_color=DANGER_BG,
            hover_color=DANGER_HOVER,
            text_color=DANGER_TEXT,
            corner_radius=8,
            state="disabled",
            command=on_cancel,
        )
        self.cancel_btn.pack(side="left")
        add_tooltip(self.cancel_btn, "Stop the active job (Esc).")

        self.open_folder_btn = ctk.CTkButton(
            self,
            text="Reveal Output",
            width=118,
            height=34,
            font=FONT_SMALL,
            fg_color=SURFACE_ALT,
            hover_color=BTN_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=8,
            command=on_open_folder,
        )
        self.open_folder_btn.pack(side="right")
        add_tooltip(
            self.open_folder_btn, "Highlight the latest output file in Explorer, or open the output folder."
        )


class JobStatusBar(ctk.CTkFrame):
    """Slim pinned bottom status bar with integrated progress line, version/update pill, and Log modal button."""

    def __init__(
        self,
        parent,
        add_tooltip: Callable,
        app_version: str = "0.0.0-dev",
        on_check_update: Callable[[], None] | None = None,
    ):
        super().__init__(parent, fg_color=SURFACE_BG, corner_radius=0)
        self._app_root = parent
        self._log_entries: deque[tuple[str, str]] = deque(maxlen=MAX_LOG_LINES)
        self._log_modal: _LogModal | None = None
        self._unread_alert: str | None = None
        self._indeterminate = False

        self.progress_bar = ctk.CTkProgressBar(
            self, height=3, fg_color=BORDER_SUBTLE, progress_color=DEFAULT_ACCENT, corner_radius=0
        )
        self.progress_bar.pack(fill="x", side="top")
        self.progress_bar.set(0)

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=5)

        self.status_label = ctk.CTkLabel(
            row, text="Ready", font=FONT_MICRO, text_color=TEXT_SECONDARY, anchor="w"
        )
        self.status_label.pack(side="left", fill="x", expand=True)

        self.logs_btn = ctk.CTkButton(
            row,
            text="Logs",
            width=64,
            height=22,
            font=FONT_MICRO,
            fg_color=SURFACE_ALT,
            hover_color=BTN_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=6,
            command=self.open_log_modal,
        )
        self.logs_btn.pack(side="right", padx=(6, 0))
        add_tooltip(self.logs_btn, "Open Activity Log window (Ctrl+L).")

        ver_text = f"v{app_version}"
        self.version_btn = ctk.CTkButton(
            row,
            text=ver_text,
            width=max(64, len(ver_text) * 7 + 18),
            height=22,
            font=FONT_MICRO,
            fg_color="transparent",
            hover_color=SURFACE_ALT,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_MUTED,
            corner_radius=6,
            command=on_check_update or (lambda: None),
        )
        self.version_btn.pack(side="right", padx=(8, 0))
        add_tooltip(self.version_btn, "Click to check for updates and view release history.")

        self.pct_label = ctk.CTkLabel(
            row, text="0%", font=FONT_MICRO, text_color=TEXT_MUTED, anchor="e"
        )
        self.pct_label.pack(side="right")

    def set_update_available(self, tag_name: str) -> None:
        lbl = f"↑ {tag_name}"
        self.version_btn.configure(
            text=lbl,
            width=max(82, len(lbl) * 7 + 18),
            fg_color="#172b4d",
            hover_color="#1f3b6b",
            border_color=DEFAULT_ACCENT,
            text_color="#93c5fd",
        )

    def open_log_modal(self) -> None:
        self._unread_alert = None
        self.logs_btn.configure(text="Logs", text_color=TEXT_SECONDARY, border_color=BORDER_SUBTLE)

        if self._log_modal is None or not self._log_modal.winfo_exists():
            self._log_modal = _LogModal(self._app_root, lambda: list(self._log_entries), self.clear_log)
            with contextlib.suppress(tk.TclError):
                self._log_modal.transient(self._app_root)
        else:
            self._log_modal.sync_entries(list(self._log_entries))
            self._log_modal.deiconify()
        self._log_modal.lift()
        self._log_modal.focus_force()

    def clear_log(self) -> None:
        self._log_entries.clear()
        self._unread_alert = None
        self.logs_btn.configure(text="Logs", text_color=TEXT_SECONDARY, border_color=BORDER_SUBTLE)

    def append_log_now(self, text: str, level: str = "INFO", timestamp: str | None = None) -> None:
        """Appends a log entry on the Tk main thread."""
        if not self.winfo_exists():
            return
        stamp = timestamp or datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] [{level:<4}] {text}\n"
        self._log_entries.append((level, line))

        modal_visible = (
            self._log_modal is not None
            and self._log_modal.winfo_exists()
            and self._log_modal.state() == "normal"
        )
        if modal_visible and self._log_modal is not None:
            self._log_modal.append_entry(level, line)
        elif level in ("ERR", "WARN") and (level == "ERR" or self._unread_alert != "ERR"):
            self._unread_alert = level
            color = ERR_TEXT if level == "ERR" else WARN_TEXT
            self.logs_btn.configure(text="● Logs", text_color=color, border_color=color)

    def append_log(self, text: str, level: str = "INFO") -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        try:
            if self.winfo_exists():
                self.after(0, lambda t=text, lv=level, ts=stamp: self.append_log_now(t, lv, ts))
        except tk.TclError:
            pass

    def set_indeterminate(self, active: bool) -> None:
        if not self.winfo_exists():
            return
        if active and not self._indeterminate:
            self._indeterminate = True
            self.progress_bar.configure(mode="indeterminate")
            self.progress_bar.start()
        elif not active and self._indeterminate:
            self._indeterminate = False
            self.progress_bar.stop()
            self.progress_bar.configure(mode="determinate")

    def update_progress_now(self, label: str, fraction: float) -> None:
        if not self.winfo_exists():
            return
        self.set_indeterminate(False)
        clamped = min(max(fraction, 0.0), 1.0)
        pct = int(round(clamped * 100))
        self.progress_bar.set(clamped)
        self.status_label.configure(text=label)
        self.pct_label.configure(text=f"{pct}%")

    def close_modal(self) -> None:
        if self._log_modal is not None and self._log_modal.winfo_exists():
            with contextlib.suppress(tk.TclError):
                self._log_modal.destroy()
            self._log_modal = None


class JobFooter:
    """Facade coordinating the inline JobActionBar and pinned bottom JobStatusBar."""

    def __init__(
        self,
        action_bar: JobActionBar,
        status_bar: JobStatusBar,
        progress_sink: Callable[[str, float], None] | None = None,
        log_sink: Callable[[str, str], None] | None = None,
    ):
        self.action_bar = action_bar
        self.status_bar = status_bar
        self.run_btn = action_bar.run_btn
        self._progress_sink = progress_sink
        self._log_sink = log_sink

    def set_running(self, running: bool) -> None:
        self.action_bar.run_btn.configure(state="disabled" if running else "normal")
        self.action_bar.cancel_btn.configure(
            text="Cancel",
            state="normal" if running else "disabled",
        )

    def set_cancelling(self) -> None:
        self.action_bar.cancel_btn.configure(text="Cancelling...", state="disabled")

    def set_theme_variant(self, state: str) -> None:
        sb = self.status_bar
        ab = self.action_bar
        if state == "done":
            sb.progress_bar.configure(progress_color=DONE_COLOR)
            sb.status_label.configure(text_color=DONE_TEXT, font=FONT_MICRO_BOLD)
            sb.pct_label.configure(text_color=DONE_TEXT)
            ab.open_folder_btn.configure(
                fg_color=DONE_COLOR, hover_color=DONE_HOVER, border_color=DONE_COLOR
            )
        elif state == "error":
            sb.progress_bar.configure(progress_color=ERR_COLOR)
            sb.status_label.configure(text_color=ERR_TEXT, font=FONT_MICRO_BOLD)
            sb.pct_label.configure(text_color=ERR_TEXT)
            ab.open_folder_btn.configure(
                fg_color=SURFACE_ALT, hover_color=BTN_HOVER, border_color=BORDER_SUBTLE
            )
        else:
            sb.progress_bar.configure(progress_color=DEFAULT_ACCENT)
            sb.status_label.configure(text_color=TEXT_SECONDARY, font=FONT_MICRO)
            sb.pct_label.configure(text_color=TEXT_MUTED)
            ab.open_folder_btn.configure(
                fg_color=SURFACE_ALT, hover_color=BTN_HOVER, border_color=BORDER_SUBTLE
            )

    def update_progress(self, label: str, fraction: float) -> None:
        if self._progress_sink is not None:
            self._progress_sink(label, fraction)
            return
        clamped = min(max(fraction, 0.0), 1.0)
        try:
            if self.status_bar.winfo_exists():
                self.status_bar.after(
                    0, lambda lbl=label, fr=clamped: self.status_bar.update_progress_now(lbl, fr)
                )
        except tk.TclError:
            pass

    def append_log(self, text: str, level: str = "INFO") -> None:
        if self._log_sink is not None:
            self._log_sink(text, level)
            return
        self.status_bar.append_log(text, level)

    def open_logs(self) -> None:
        self.status_bar.open_log_modal()
