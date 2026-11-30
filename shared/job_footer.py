from collections.abc import Callable
from datetime import datetime
import customtkinter as ctk

from shared.ui_styles import (
    DEFAULT_ACCENT,
    DEFAULT_ACCENT_HOVER,
    DEFAULT_BORDER,
    DONE_COLOR,
    DONE_HOVER,
    DONE_TEXT,
    ERR_COLOR,
    ERR_TEXT,
    SMALL_BTN_STYLE,
    make_card,
)


class JobFooter(ctk.CTkFrame):
    def __init__(
        self,
        parent,
        on_run: Callable[[], None],
        on_cancel: Callable[[], None],
        on_open_folder: Callable[[], None],
        add_tooltip: Callable,
        **pack_kwargs,
    ):
        super().__init__(parent, fg_color="transparent", **pack_kwargs)
        self._build(on_run, on_cancel, on_open_folder, add_tooltip)

    def _build(self, on_run, on_cancel, on_open_folder, add_tooltip):
        self.prog_card = make_card(self, padx=18, pady=(0, 8))

        ctrl_row = ctk.CTkFrame(self.prog_card, fg_color="transparent")
        ctrl_row.pack(fill="x", padx=14, pady=(10, 6))

        self.run_btn = ctk.CTkButton(
            ctrl_row,
            text="Compress",
            height=34,
            font=ctk.CTkFont(weight="bold"),
            fg_color=DEFAULT_ACCENT,
            hover_color=DEFAULT_ACCENT_HOVER,
            command=on_run,
        )
        self.run_btn.pack(side="left", padx=(0, 8))
        add_tooltip(self.run_btn, "Run the active tool.")

        self.cancel_btn = ctk.CTkButton(
            ctrl_row,
            text="Cancel",
            width=86,
            height=34,
            fg_color="#7c2330",
            hover_color="#5e1923",
            state="disabled",
            command=on_cancel,
        )
        self.cancel_btn.pack(side="left", padx=(0, 8))
        add_tooltip(self.cancel_btn, "Stop after current step.")

        self.open_folder_btn = ctk.CTkButton(
            ctrl_row,
            text="Open Folder",
            width=120,
            height=34,
            fg_color="#2a313c",
            hover_color="#363f4d",
            command=on_open_folder,
        )
        self.open_folder_btn.pack(side="right")
        add_tooltip(self.open_folder_btn, "Open output folder for the active tool.")

        status_row = ctk.CTkFrame(self.prog_card, fg_color="transparent")
        status_row.pack(fill="x", padx=14)
        self.status_label = ctk.CTkLabel(status_row, text="Ready", font=ctk.CTkFont(size=12), anchor="w")
        self.status_label.pack(side="left", fill="x", expand=True)

        self.pct_label = ctk.CTkLabel(
            status_row,
            text="0%",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#8e99a8",
            anchor="e",
        )
        self.pct_label.pack(side="right")

        self.progress_bar = ctk.CTkProgressBar(self.prog_card, height=10, progress_color=DEFAULT_ACCENT)
        self.progress_bar.pack(fill="x", padx=14, pady=(6, 10))
        self.progress_bar.set(0)

        log_card = make_card(self, padx=18, pady=(0, 6))
        log_hdr = ctk.CTkFrame(log_card, fg_color="transparent")
        log_hdr.pack(fill="x", padx=14, pady=(10, 4))
        ctk.CTkLabel(
            log_hdr,
            text="Activity Log",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#d0d7e2",
            anchor="w",
        ).pack(side="left")

        clear_btn = ctk.CTkButton(log_hdr, text="Clear", width=64, command=self.clear_log, **SMALL_BTN_STYLE)
        clear_btn.pack(side="right")
        add_tooltip(clear_btn, "Clear log output.")

        self.log_box = ctk.CTkTextbox(
            log_card,
            height=190,
            fg_color="#101215",
            text_color="#cfd7e3",
            font=ctk.CTkFont(family="Consolas", size=11),
            corner_radius=8,
            wrap="word",
        )
        self.log_box.pack(fill="x", expand=False, padx=14, pady=(0, 14))
        self.log_box.configure(state="disabled")

    def set_running(self, running: bool):
        self.run_btn.configure(state="disabled" if running else "normal")
        self.cancel_btn.configure(state="normal" if running else "disabled")

    def set_theme_variant(self, state: str):
        if state == "done":
            self.prog_card.configure(border_color=DONE_COLOR)
            self.progress_bar.configure(progress_color=DONE_COLOR)
            self.status_label.configure(text_color=DONE_TEXT, font=ctk.CTkFont(size=12, weight="bold"))
            self.pct_label.configure(text_color=DONE_TEXT)
            self.open_folder_btn.configure(fg_color=DONE_COLOR, hover_color=DONE_HOVER)
        elif state == "error":
            self.prog_card.configure(border_color=ERR_COLOR)
            self.progress_bar.configure(progress_color=ERR_COLOR)
            self.status_label.configure(text_color=ERR_TEXT, font=ctk.CTkFont(size=12, weight="bold"))
            self.pct_label.configure(text_color=ERR_TEXT)
            self.open_folder_btn.configure(fg_color="#2a313c", hover_color="#363f4d")
        else:
            self.prog_card.configure(border_color=DEFAULT_BORDER)
            self.progress_bar.configure(progress_color=DEFAULT_ACCENT)
            self.status_label.configure(text_color="#e6edf3", font=ctk.CTkFont(size=12))
            self.pct_label.configure(text_color="#8e99a8")
            self.open_folder_btn.configure(fg_color="#2a313c", hover_color="#363f4d")

    def update_progress(self, label: str, fraction: float):
        clamped = min(max(fraction, 0.0), 1.0)
        pct = int(round(clamped * 100))

        def _apply():
            self.progress_bar.configure(mode="determinate")
            self.progress_bar.set(clamped)
            self.status_label.configure(text=label)
            self.pct_label.configure(text=f"{pct}%")

        self.after(0, _apply)

    def append_log(self, text: str, level: str = "INFO"):
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] [{level:<4}] {text}\n"

        def _write():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", line)
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        self.after(0, _write)

    def clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")