from __future__ import annotations

import os
import tkinter as tk
from collections.abc import Callable
from tkinter import filedialog

import customtkinter as ctk

from shared.ui_styles import (
    BORDER_SUBTLE,
    DANGER_BG,
    DANGER_HOVER,
    DANGER_TEXT,
    DEFAULT_ACCENT,
    FONT_MICRO,
    FONT_SMALL_BOLD,
    INPUT_BG,
    SMALL_BTN_STYLE,
    TEXT_MUTED,
    TEXT_PRIMARY,
)
from shared.validators import sanitize_filename


class BatchQueueList(ctk.CTkFrame):
    """Compact removable batch queue list for Compress Video and Remove BG panels."""

    def __init__(
        self,
        parent,
        on_add: Callable[[], None],
        on_remove: Callable[[int], None],
        on_clear: Callable[[], None],
        add_tooltip: Callable,
    ):
        super().__init__(
            parent, fg_color=INPUT_BG, border_width=1, border_color=BORDER_SUBTLE, corner_radius=8
        )
        self._on_remove = on_remove
        self._files: list[str] = []

        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=10, pady=(6, 4))

        self.summary_lbl = ctk.CTkLabel(
            hdr, text="Batch Queue (0 files)", font=FONT_SMALL_BOLD, text_color=TEXT_PRIMARY, anchor="w"
        )
        self.summary_lbl.pack(side="left")

        self.clear_btn = ctk.CTkButton(
            hdr,
            text="Clear",
            width=54,
            height=24,
            font=FONT_MICRO,
            fg_color=DANGER_BG,
            hover_color=DANGER_HOVER,
            text_color=DANGER_TEXT,
            corner_radius=6,
            command=on_clear,
        )
        self.clear_btn.pack(side="right")

        self.remove_btn = ctk.CTkButton(
            hdr, text="Remove", width=66, command=self._remove_selected, **{**SMALL_BTN_STYLE, "height": 24, "font": FONT_MICRO}
        )
        self.remove_btn.pack(side="right", padx=(0, 4))

        self.add_btn = ctk.CTkButton(
            hdr, text="+ Add", width=56, command=on_add, **{**SMALL_BTN_STYLE, "height": 24, "font": FONT_MICRO}
        )
        self.add_btn.pack(side="right", padx=(0, 4))

        add_tooltip(self.add_btn, "Append more files to the active batch.")
        add_tooltip(self.remove_btn, "Remove the selected file from the batch (Delete).")
        add_tooltip(self.clear_btn, "Clear all queued files.")

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="x", padx=8, pady=(0, 6))

        self._scroll = ctk.CTkScrollbar(
            body,
            orientation="vertical",
            width=12,
            button_color="#262e3a",
            button_hover_color="#374254",
        )
        self.listbox = tk.Listbox(
            body,
            height=4,
            bg=INPUT_BG,
            fg="#cbd5e1",
            selectbackground=DEFAULT_ACCENT,
            selectforeground="#ffffff",
            activestyle="none",
            borderwidth=0,
            highlightthickness=0,
            font=("Consolas", 10),
            yscrollcommand=self._scroll.set,
        )
        self._scroll.configure(command=self.listbox.yview)
        self.listbox.pack(side="left", fill="both", expand=True)
        self._scroll.pack(side="right", fill="y", padx=(4, 0))

        self.listbox.bind("<Delete>", lambda _e: self._remove_selected())
        self.listbox.bind("<BackSpace>", lambda _e: self._remove_selected())

    def _remove_selected(self) -> None:
        if not self._files:
            return
        sel = self.listbox.curselection()
        idx = sel[0] if sel else len(self._files) - 1
        self._on_remove(idx)

    def set_items(self, paths: list[str], select_idx: int = 0) -> None:
        self._files = list(paths)
        self.listbox.delete(0, "end")
        total_mb = 0.0
        for i, p in enumerate(self._files, start=1):
            try:
                sz_mb = os.path.getsize(p) / (1024 * 1024)
            except OSError:
                sz_mb = 0.0
            total_mb += sz_mb
            self.listbox.insert("end", f"{i:02d}.  {os.path.basename(p)}  ({sz_mb:.1f} MB)")

        if self._files:
            clamped = max(0, min(select_idx, len(self._files) - 1))
            self.listbox.selection_set(clamped)
            self.listbox.see(clamped)
            self.summary_lbl.configure(
                text=f"Batch Queue ({len(self._files)} files • {total_mb:.1f} MB)",
                text_color=TEXT_PRIMARY,
            )
        else:
            self.summary_lbl.configure(text="Batch Queue (0 files)", text_color=TEXT_MUTED)

    def set_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for btn in (self.add_btn, self.remove_btn, self.clear_btn):
            btn.configure(state=state)
        self.listbox.configure(state=state)


class BaseToolPanel(ctk.CTkFrame):
    """Shared base class for tool panels managing output paths, dialogs, and locking."""

    def __init__(
        self,
        parent,
        default_dir: str,
        on_change: Callable[[], None],
        on_immediate_save: Callable[[], None],
        log: Callable[[str, str], None],
        add_tooltip: Callable,
    ):
        super().__init__(parent, fg_color="transparent")
        self.default_dir = default_dir
        self.last_dir = default_dir
        self._on_change = on_change
        self._on_immediate_save = on_immediate_save
        self._log = log
        self._add_tooltip = add_tooltip

        self._custom_output = False
        self._suppress = False
        self._controls_enabled = True
        self.output_var = tk.StringVar()

    def _folder_leaf_name(self) -> str:
        target = os.path.abspath(self.last_dir or self.default_dir)
        return os.path.basename(target) or sanitize_filename(os.path.basename(self.default_dir), "output")

    def _on_manual_output(self, _e=None) -> None:
        val = self.output_var.get().strip()
        self._custom_output = bool(val)
        if val:
            candidate = os.path.abspath(val) if os.path.isdir(val) else os.path.dirname(os.path.abspath(val))
            if (
                candidate
                and os.path.isdir(candidate)
                and os.path.normcase(candidate) != os.path.normcase(self.last_dir or "")
            ):
                self.last_dir = candidate
                self._on_change()

    @staticmethod
    def _safe_initial_dir(candidate: str | None) -> str:
        cur = os.path.abspath(candidate) if candidate else os.path.expanduser("~")
        while cur and not os.path.isdir(cur):
            parent = os.path.dirname(cur)
            if not parent or parent == cur:
                return os.path.expanduser("~")
            cur = parent
        return cur or os.path.expanduser("~")

    def _choose_output_dir(self, title: str = "Select Output Folder") -> str | None:
        init_dir = self._safe_initial_dir(self.last_dir or self.default_dir)
        folder = filedialog.askdirectory(
            parent=self.winfo_toplevel(), title=title, initialdir=init_dir
        )
        return os.path.abspath(folder) if folder else None

    def _choose_save_file(
        self,
        *,
        title: str,
        initial_dir: str,
        initial_file: str,
        default_extension: str,
        filetypes: list[tuple[str, str]],
    ) -> str | None:
        safe_dir = self._safe_initial_dir(initial_dir)
        return filedialog.asksaveasfilename(
            parent=self.winfo_toplevel(),
            title=title,
            initialdir=safe_dir,
            initialfile=initial_file,
            defaultextension=default_extension,
            filetypes=filetypes,
        ) or None

    def get_output_target(self) -> tuple[str, str]:
        return self.output_var.get().strip(), self.last_dir

    def set_controls_enabled(self, enabled: bool) -> None:
        self._controls_enabled = enabled

    def cancel_timers(self) -> None:
        pass

    def shutdown(self) -> None:
        self.cancel_timers()
