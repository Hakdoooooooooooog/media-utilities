from __future__ import annotations

import contextlib
import io
import threading
import tkinter as tk


class _HoverTooltip:
    """Hover tooltip popup bound cleanly to widget lifetime."""

    def __init__(self, widget: tk.Misc, text: str, delay_ms: int = 300):
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._after_id: str | None = None
        self._tip_win: tk.Toplevel | None = None

        try:
            widget._mu_tooltip = self  # type: ignore[attr-defined]
            self.widget.bind("<Enter>", self._schedule, add="+")
            self.widget.bind("<Leave>", self._hide, add="+")
            self.widget.bind("<ButtonPress>", self._hide, add="+")
            self.widget.bind("<Unmap>", self._hide, add="+")
            self.widget.bind("<Destroy>", self._on_destroy, add="+")
        except (NotImplementedError, AttributeError, tk.TclError):
            pass

    def update_text(self, text: str) -> None:
        self.text = text

    def _schedule(self, _event=None) -> None:
        self._cancel_timer()
        try:
            if self.widget.winfo_exists():
                self._after_id = self.widget.after(self.delay_ms, self._show)
        except tk.TclError:
            pass

    def _cancel_timer(self) -> None:
        if self._after_id is not None:
            with contextlib.suppress(tk.TclError, ValueError):
                self.widget.after_cancel(self._after_id)
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        try:
            if self._tip_win is not None or not self.widget.winfo_exists() or not self.text:
                return
        except tk.TclError:
            return

        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.configure(bg="#2b323d")
        with contextlib.suppress(tk.TclError):
            tip.attributes("-topmost", True)

        label = tk.Label(
            tip,
            text=self.text,
            justify="left",
            wraplength=320,
            bg="#14181e",
            fg="#e6edf3",
            font=("Segoe UI", 10),
            padx=10,
            pady=7,
        )
        label.pack(padx=1, pady=1)

        tip.update_idletasks()
        x = self.widget.winfo_rootx() + 8
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6

        try:
            vx = self.widget.winfo_vrootx()
            vy = self.widget.winfo_vrooty()
            vw = max(self.widget.winfo_vrootwidth(), self.widget.winfo_screenwidth())
            vh = max(self.widget.winfo_vrootheight(), self.widget.winfo_screenheight())
        except tk.TclError:
            vx, vy = 0, 0
            vw = self.widget.winfo_screenwidth()
            vh = self.widget.winfo_screenheight()

        w = tip.winfo_reqwidth()
        h = tip.winfo_reqheight()

        if x + w > vx + vw - 12:
            x = max(vx + 12, vx + vw - w - 12)
        if y + h > vy + vh - 12:
            y = max(vy + 12, self.widget.winfo_rooty() - h - 6)

        tip.wm_geometry(f"+{x}+{y}")
        self._tip_win = tip

    def _hide(self, _event=None) -> None:
        self._cancel_timer()
        if self._tip_win is not None:
            with contextlib.suppress(tk.TclError):
                self._tip_win.destroy()
            self._tip_win = None

    def _on_destroy(self, _event=None) -> None:
        self._hide()


class _LogStream(io.TextIOBase):
    """Thread-safe stream forwarding lines into an emit callback with bounded buffering."""

    MAX_BUFFER_CHARS = 16_384

    def __init__(self, emit_fn):
        super().__init__()
        self._emit_fn = emit_fn
        self._buf = ""
        self._lock = threading.Lock()

    @property
    def encoding(self) -> str:
        return "utf-8"

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return False

    def write(self, s: str) -> int:
        if not s:
            return 0
        lines_to_emit: list[tuple[str, str]] = []
        with self._lock:
            self._buf += s.replace("\r\n", "\n").replace("\r", "\n")
            if len(self._buf) > self.MAX_BUFFER_CHARS and "\n" not in self._buf:
                lines_to_emit.append((self._buf.strip(), "INFO"))
                self._buf = ""
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                cleaned = line.strip()
                if cleaned:
                    low = cleaned.lower()
                    level = "WARN" if low.startswith("warning") else ("ERR" if low.startswith("error") else "INFO")
                    lines_to_emit.append((cleaned, level))
        for text, level in lines_to_emit:
            self._emit_fn(text, level)
        return len(s)

    def flush(self) -> None:
        leftover = ""
        with self._lock:
            if self._buf.strip():
                leftover = self._buf.strip()
            self._buf = ""
        if leftover:
            self._emit_fn(leftover, "INFO")
