from collections.abc import Callable
from datetime import datetime
import customtkinter as ctk

from shared.ui_styles import (
    APP_BG,
    BORDER_SUBTLE,
    DEFAULT_ACCENT,
    DEFAULT_ACCENT_HOVER,
    DONE_COLOR,
    DONE_HOVER,
    DONE_TEXT,
    ERR_COLOR,
    ERR_TEXT,
    FONT_MICRO,
    FONT_MONO_SMALL,
    FONT_SECTION,
    FONT_SMALL,
    FONT_SMALL_BOLD,
    INPUT_BG,
    SMALL_BTN_STYLE,
    SURFACE_ALT,
    SURFACE_BG,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
)


class _LogModal(ctk.CTkToplevel):
    """Reusable popout modal window for viewing, copying, and clearing Activity Logs."""

    def __init__(self, master, get_lines: Callable[[], list[str]], on_clear: Callable[[], None]):
        super().__init__(master)
        self.title("Activity Log — Media Utilities")
        self.geometry("680x380")
        self.minsize(500, 260)
        self.configure(fg_color=APP_BG)
        self._on_clear = on_clear

        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=16, pady=(12, 8))

        ctk.CTkLabel(hdr, text="Activity Log", font=FONT_SECTION, text_color=TEXT_PRIMARY).pack(side="left")

        close_btn = ctk.CTkButton(hdr, text="Close", width=64, command=self.withdraw, **SMALL_BTN_STYLE)
        close_btn.pack(side="right")

        clear_btn = ctk.CTkButton(hdr, text="Clear", width=64, command=self._clear, **SMALL_BTN_STYLE)
        clear_btn.pack(side="right", padx=(0, 6))

        copy_btn = ctk.CTkButton(hdr, text="Copy All", width=76, command=self._copy_all, **SMALL_BTN_STYLE)
        copy_btn.pack(side="right", padx=(0, 6))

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
        self.textbox.configure(state="disabled")

        self.protocol("WM_DELETE_WINDOW", self.withdraw)
        self.bind("<Escape>", lambda _e: self.withdraw())
        self.sync_lines(get_lines())

    def sync_lines(self, lines: list[str]):
        self.textbox.configure(state="normal")
        self.textbox.delete("1.0", "end")
        if lines:
            self.textbox.insert("end", "".join(lines))
            self.textbox.see("end")
        self.textbox.configure(state="disabled")

    def append_line(self, line: str):
        self.textbox.configure(state="normal")
        self.textbox.insert("end", line)
        self.textbox.see("end")
        self.textbox.configure(state="disabled")

    def _copy_all(self):
        text = self.textbox.get("1.0", "end-1c")
        self.clipboard_clear()
        self.clipboard_append(text)

    def _clear(self):
        self._on_clear()
        self.sync_lines([])


class JobActionBar(ctk.CTkFrame):
    """Inline primary action row placed directly beneath the active tool panel."""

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
            width=78,
            height=34,
            font=FONT_SMALL,
            fg_color="#3b1d22",
            hover_color="#58262e",
            text_color="#fca5a5",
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
            hover_color="#28313e",
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=8,
            command=on_open_folder,
        )
        self.open_folder_btn.pack(side="right")
        add_tooltip(self.open_folder_btn, "Highlight the latest output file in Explorer, or open the output folder.")


class JobStatusBar(ctk.CTkFrame):
    """Slim pinned bottom status bar with integrated progress line, version/update pill, and Log modal button."""

    def __init__(
        self,
        parent,
        add_tooltip: Callable,
        app_version: str = "1.0.4",
        on_check_update: Callable[[], None] | None = None,
    ):
        super().__init__(parent, fg_color=SURFACE_BG, corner_radius=0)
        self._app_root = parent
        self._log_lines: list[str] = []
        self._log_modal: _LogModal | None = None
        self._unread_alert: str | None = None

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
            width=58,
            height=22,
            font=FONT_MICRO,
            fg_color=SURFACE_ALT,
            hover_color="#28313e",
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=6,
            command=self.open_log_modal,
        )
        self.logs_btn.pack(side="right", padx=(6, 0))
        add_tooltip(self.logs_btn, "Open Activity Log window (Ctrl+L).")

        self.version_btn = ctk.CTkButton(
            row,
            text=f"v{app_version}",
            width=62,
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
        add_tooltip(self.version_btn, "Click to check for updates on GitHub.")

        self.pct_label = ctk.CTkLabel(
            row, text="0%", font=FONT_MICRO, text_color=TEXT_MUTED, anchor="e"
        )
        self.pct_label.pack(side="right")

    def set_update_available(self, tag_name: str):
        self.version_btn.configure(
            text=f"↑ {tag_name}",
            width=82,
            fg_color="#172b4d",
            hover_color="#1f3b6b",
            border_color=DEFAULT_ACCENT,
            text_color="#93c5fd",
        )

    def open_log_modal(self):
        self._unread_alert = None
        self.logs_btn.configure(text="Logs", text_color=TEXT_SECONDARY, border_color=BORDER_SUBTLE)

        if self._log_modal is None or not self._log_modal.winfo_exists():
            self._log_modal = _LogModal(self._app_root, lambda: list(self._log_lines), self.clear_log)
            try:
                self._log_modal.transient(self._app_root)
            except Exception:
                pass
        else:
            self._log_modal.sync_lines(self._log_lines)
            self._log_modal.deiconify()
        self._log_modal.lift()
        self._log_modal.focus_force()

    def clear_log(self):
        self._log_lines.clear()
        self._unread_alert = None
        self.logs_btn.configure(text="Logs", text_color=TEXT_SECONDARY, border_color=BORDER_SUBTLE)

    def append_log(self, text: str, level: str = "INFO"):
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] [{level:<4}] {text}\n"

        def _write():
            self._log_lines.append(line)
            if len(self._log_lines) > 500:
                self._log_lines = self._log_lines[-500:]

            modal_visible = (
                self._log_modal is not None
                and self._log_modal.winfo_exists()
                and self._log_modal.state() == "normal"
            )
            if modal_visible and self._log_modal is not None:
                self._log_modal.append_line(line)
            elif level in ("ERR", "WARN"):
                if level == "ERR" or self._unread_alert != "ERR":
                    self._unread_alert = level
                    color = ERR_TEXT if level == "ERR" else "#fbbf24"
                    self.logs_btn.configure(text="● Logs", text_color=color, border_color=color)

        self.after(0, _write)


class JobFooter:
    """Facade coordinating the inline JobActionBar and pinned bottom JobStatusBar."""

    def __init__(self, action_bar: JobActionBar, status_bar: JobStatusBar):
        self.action_bar = action_bar
        self.status_bar = status_bar
        self.run_btn = action_bar.run_btn

    def set_running(self, running: bool):
        self.action_bar.run_btn.configure(state="disabled" if running else "normal")
        self.action_bar.cancel_btn.configure(state="normal" if running else "disabled")

    def set_theme_variant(self, state: str):
        sb = self.status_bar
        ab = self.action_bar
        if state == "done":
            sb.progress_bar.configure(progress_color=DONE_COLOR)
            sb.status_label.configure(text_color=DONE_TEXT, font=FONT_SMALL_BOLD)
            sb.pct_label.configure(text_color=DONE_TEXT)
            ab.open_folder_btn.configure(fg_color=DONE_COLOR, hover_color=DONE_HOVER, border_color=DONE_COLOR)
        elif state == "error":
            sb.progress_bar.configure(progress_color=ERR_COLOR)
            sb.status_label.configure(text_color=ERR_TEXT, font=FONT_SMALL_BOLD)
            sb.pct_label.configure(text_color=ERR_TEXT)
            ab.open_folder_btn.configure(fg_color=SURFACE_ALT, hover_color="#28313e", border_color=BORDER_SUBTLE)
        else:
            sb.progress_bar.configure(progress_color=DEFAULT_ACCENT)
            sb.status_label.configure(text_color=TEXT_SECONDARY, font=FONT_MICRO)
            sb.pct_label.configure(text_color=TEXT_MUTED)
            ab.open_folder_btn.configure(fg_color=SURFACE_ALT, hover_color="#28313e", border_color=BORDER_SUBTLE)

    def update_progress(self, label: str, fraction: float):
        clamped = min(max(fraction, 0.0), 1.0)
        pct = int(round(clamped * 100))

        def _apply():
            self.status_bar.progress_bar.configure(mode="determinate")
            self.status_bar.progress_bar.set(clamped)
            self.status_bar.status_label.configure(text=label)
            self.status_bar.pct_label.configure(text=f"{pct}%")

        self.status_bar.after(0, _apply)

    def append_log(self, text: str, level: str = "INFO"):
        self.status_bar.append_log(text, level)

    def open_logs(self):
        self.status_bar.open_log_modal()
