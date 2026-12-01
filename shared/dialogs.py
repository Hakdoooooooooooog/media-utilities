from __future__ import annotations

import contextlib
import tkinter as tk

import customtkinter as ctk

from shared.ui_styles import (
    APP_BG,
    BORDER_SUBTLE,
    DANGER_BG,
    DANGER_HOVER,
    DANGER_TEXT,
    DEFAULT_ACCENT,
    DEFAULT_ACCENT_HOVER,
    ENTRY_STYLE,
    ERR_TEXT,
    FONT_MICRO,
    FONT_SECTION,
    FONT_SMALL,
    FONT_SMALL_BOLD,
    INPUT_BG,
    SMALL_BTN_STYLE,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    WARN_TEXT,
)


def _center_over_parent(win: ctk.CTkToplevel, master: tk.Misc, width: int, height: int) -> None:
    try:
        top = master.winfo_toplevel()
        top.update_idletasks()
        px = top.winfo_rootx() + max(0, (top.winfo_width() - width) // 2)
        py = top.winfo_rooty() + max(0, (top.winfo_height() - height) // 2)
        win.geometry(f"{width}x{height}+{px}+{py}")
    except tk.TclError:
        win.geometry(f"{width}x{height}")


class ThemedInputDialog(ctk.CTkToplevel):
    """Dark-themed modal text input dialog replacing unstyled Tk simpledialog."""

    def __init__(
        self,
        master: tk.Misc,
        title: str,
        prompt: str,
        initial: str = "",
        max_len: int | None = None,
    ):
        super().__init__(master)
        self.title(title)
        self.resizable(False, False)
        self.configure(fg_color=APP_BG)
        self._max_len = max_len
        self.result: str | None = None

        with contextlib.suppress(tk.TclError):
            self.transient(master.winfo_toplevel())

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=16)

        ctk.CTkLabel(body, text=prompt, font=FONT_SMALL_BOLD, text_color=TEXT_PRIMARY, anchor="w").pack(
            fill="x", pady=(0, 8)
        )

        self._var = tk.StringVar(value=initial)
        self._entry = ctk.CTkEntry(body, textvariable=self._var, **ENTRY_STYLE)
        self._entry.pack(fill="x")

        self._err_lbl = ctk.CTkLabel(body, text="", font=FONT_MICRO, text_color=ERR_TEXT, anchor="w")
        self._err_lbl.pack(fill="x", pady=(6, 0))

        btns = ctk.CTkFrame(body, fg_color="transparent")
        btns.pack(fill="x", pady=(12, 0))

        ctk.CTkButton(btns, text="Cancel", width=78, command=self._cancel, **SMALL_BTN_STYLE).pack(side="right")
        ctk.CTkButton(
            btns,
            text="OK",
            width=82,
            height=28,
            font=FONT_SMALL_BOLD,
            fg_color=DEFAULT_ACCENT,
            hover_color=DEFAULT_ACCENT_HOVER,
            corner_radius=7,
            command=self._submit,
        ).pack(side="right", padx=(0, 8))

        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.bind("<Return>", lambda _e: self._submit())
        self.bind("<Escape>", self._cancel)
        _center_over_parent(self, master, 380, 170)

        self.after(20, self._focus_entry)

    def _focus_entry(self) -> None:
        try:
            if not self.winfo_exists():
                return
            self.lift()
            self.grab_set()
            self._entry.focus_set()
            self._entry.select_range(0, "end")
        except tk.TclError:
            pass

    def _submit(self, _event=None) -> str:
        clean = " ".join(self._var.get().split())
        if not clean:
            self._err_lbl.configure(text="Please enter a non-empty name.")
            return "break"
        if self._max_len is not None and len(clean) > self._max_len:
            self._err_lbl.configure(text=f"Name must be {self._max_len} characters or fewer.")
            return "break"
        self.result = clean
        self._close()
        return "break"

    def _cancel(self, _event=None) -> str:
        self.result = None
        self._close()
        return "break"

    def _close(self) -> None:
        with contextlib.suppress(tk.TclError):
            self.grab_release()
        self.destroy()


class ThemedConfirmDialog(ctk.CTkToplevel):
    """Dark-themed modal Yes/No confirmation dialog."""

    def __init__(
        self,
        master: tk.Misc,
        title: str,
        message: str,
        confirm_label: str = "Yes",
        cancel_label: str = "Cancel",
        destructive: bool = False,
    ):
        super().__init__(master)
        self.title(title)
        self.resizable(False, False)
        self.configure(fg_color=APP_BG)
        self.result = False

        with contextlib.suppress(tk.TclError):
            self.transient(master.winfo_toplevel())

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=16)

        ctk.CTkLabel(body, text=title, font=FONT_SECTION, text_color=TEXT_PRIMARY, anchor="w").pack(
            fill="x", pady=(0, 6)
        )
        ctk.CTkLabel(
            body,
            text=message,
            font=FONT_SMALL,
            text_color=TEXT_SECONDARY,
            anchor="w",
            justify="left",
            wraplength=360,
        ).pack(fill="x")

        btns = ctk.CTkFrame(body, fg_color="transparent")
        btns.pack(fill="x", pady=(16, 0))

        ctk.CTkButton(btns, text=cancel_label, width=82, command=self._cancel, **SMALL_BTN_STYLE).pack(
            side="right"
        )
        ok_fg = DANGER_BG if destructive else DEFAULT_ACCENT
        ok_hover = DANGER_HOVER if destructive else DEFAULT_ACCENT_HOVER
        ok_txt = DANGER_TEXT if destructive else TEXT_PRIMARY
        ctk.CTkButton(
            btns,
            text=confirm_label,
            width=92,
            height=28,
            font=FONT_SMALL_BOLD,
            fg_color=ok_fg,
            hover_color=ok_hover,
            text_color=ok_txt,
            corner_radius=7,
            command=self._confirm,
        ).pack(side="right", padx=(0, 8))

        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.bind("<Return>", self._confirm)
        self.bind("<Escape>", self._cancel)
        self.update_idletasks()
        h = max(150, min(280, body.winfo_reqheight() + 34))
        _center_over_parent(self, master, 400, h)
        self.after(20, self._focus_self)

    def _focus_self(self) -> None:
        try:
            if self.winfo_exists():
                self.lift()
                self.focus_force()
                self.grab_set()
        except tk.TclError:
            pass

    def _confirm(self, _event=None) -> str:
        self.result = True
        self._close()
        return "break"

    def _cancel(self, _event=None) -> str:
        self.result = False
        self._close()
        return "break"

    def _close(self) -> None:
        with contextlib.suppress(tk.TclError):
            self.grab_release()
        self.destroy()


class ThemedMessageDialog(ctk.CTkToplevel):
    """Dark-themed modal notification dialog (info / warning / error)."""

    def __init__(self, master: tk.Misc, title: str, message: str, level: str = "info"):
        super().__init__(master)
        self.title(title)
        self.resizable(False, False)
        self.configure(fg_color=APP_BG)

        with contextlib.suppress(tk.TclError):
            self.transient(master.winfo_toplevel())

        title_color = ERR_TEXT if level == "error" else (WARN_TEXT if level == "warning" else TEXT_PRIMARY)
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=16)

        ctk.CTkLabel(body, text=title, font=FONT_SECTION, text_color=title_color, anchor="w").pack(
            fill="x", pady=(0, 8)
        )

        if len(message) > 220 or "\n" in message:
            box = ctk.CTkTextbox(
                body,
                height=110,
                fg_color=INPUT_BG,
                text_color=TEXT_SECONDARY,
                font=FONT_SMALL,
                border_width=1,
                border_color=BORDER_SUBTLE,
                corner_radius=7,
                wrap="word",
            )
            box.pack(fill="both", expand=True)
            box.insert("1.0", message)
            box.configure(state="disabled")
        else:
            ctk.CTkLabel(
                body,
                text=message,
                font=FONT_SMALL,
                text_color=TEXT_SECONDARY,
                anchor="w",
                justify="left",
                wraplength=380,
            ).pack(fill="x")

        btns = ctk.CTkFrame(body, fg_color="transparent")
        btns.pack(fill="x", pady=(14, 0))
        ctk.CTkButton(
            btns,
            text="OK",
            width=82,
            height=28,
            font=FONT_SMALL_BOLD,
            fg_color=DEFAULT_ACCENT,
            hover_color=DEFAULT_ACCENT_HOVER,
            corner_radius=7,
            command=self._close,
        ).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Return>", self._close)
        self.bind("<Escape>", self._close)
        self.update_idletasks()
        h = max(145, min(320, body.winfo_reqheight() + 34))
        _center_over_parent(self, master, 420, h)
        self.after(20, self._focus_self)

    def _focus_self(self) -> None:
        try:
            if self.winfo_exists():
                self.lift()
                self.focus_force()
                self.grab_set()
        except tk.TclError:
            pass

    def _close(self, _event=None) -> str:
        with contextlib.suppress(tk.TclError):
            self.grab_release()
        self.destroy()
        return "break"


def ask_text(
    master: tk.Misc, title: str, prompt: str, initial: str = "", max_len: int | None = None
) -> str | None:
    dlg = ThemedInputDialog(master, title, prompt, initial=initial, max_len=max_len)
    dlg.wait_window()
    return dlg.result


def ask_confirm(
    master: tk.Misc,
    title: str,
    message: str,
    confirm_label: str = "Yes",
    destructive: bool = False,
) -> bool:
    dlg = ThemedConfirmDialog(master, title, message, confirm_label=confirm_label, destructive=destructive)
    dlg.wait_window()
    return dlg.result


def show_info(master: tk.Misc, title: str, message: str) -> None:
    ThemedMessageDialog(master, title, message, level="info").wait_window()


def show_warning(master: tk.Misc, title: str, message: str) -> None:
    ThemedMessageDialog(master, title, message, level="warning").wait_window()


def show_error(master: tk.Misc, title: str, message: str) -> None:
    ThemedMessageDialog(master, title, message, level="error").wait_window()
