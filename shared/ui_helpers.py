import io
import tkinter as tk

DEFAULT_ACCENT = "#1f6aa5"
DEFAULT_ACCENT_HOVER = "#144870"
DEFAULT_BORDER = "#2a3038"

DONE_COLOR = "#2ea043"
DONE_HOVER = "#238636"
DONE_TEXT = "#56d364"

ERR_COLOR = "#da3633"
ERR_TEXT = "#f85149"


class _HoverTooltip:
    """Hover tooltip popup for UI widgets."""

    def __init__(self, widget: tk.Misc, text: str, delay_ms: int = 300):
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._after_id: str | None = None
        self._tip_win: tk.Toplevel | None = None
        
        try:
            self.widget.bind("<Enter>", self._schedule, add="+")
            self.widget.bind("<Leave>", self._hide, add="+")
            self.widget.bind("<ButtonPress>", self._hide, add="+")
        except (NotImplementedError, AttributeError, tk.TclError):
            pass

    def _schedule(self, _event=None):
        self._cancel_timer()
        self._after_id = self.widget.after(self.delay_ms, self._show)

    def _cancel_timer(self):
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _show(self):
        self._after_id = None
        if self._tip_win is not None or not self.widget.winfo_exists():
            return

        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.configure(bg="#2b323d")
        try:
            tip.attributes("-topmost", True)
        except Exception:
            pass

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

        screen_w = self.widget.winfo_screenwidth()
        screen_h = self.widget.winfo_screenheight()
        w = tip.winfo_reqwidth()
        h = tip.winfo_reqheight()

        if x + w > screen_w - 12:
            x = max(12, screen_w - w - 12)
        if y + h > screen_h - 12:
            y = max(12, self.widget.winfo_rooty() - h - 6)

        tip.wm_geometry(f"+{x}+{y}")
        self._tip_win = tip

    def _hide(self, _event=None):
        self._cancel_timer()
        if self._tip_win is not None:
            try:
                self._tip_win.destroy()
            except Exception:
                pass
            self._tip_win = None


class _LogStream(io.TextIOBase):
    """Forwards stdout lines from worker threads into the log box."""

    def __init__(self, emit_fn):
        super().__init__()
        self._emit_fn = emit_fn
        self._buf = ""

    def write(self, s: str) -> int:
        if not s:
            return 0
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            cleaned = line.strip()
            if cleaned:
                level = "WARN" if cleaned.lower().startswith("warning") else "INFO"
                self._emit_fn(cleaned, level)
        return len(s)

    def flush(self):
        if self._buf.strip():
            self._emit_fn(self._buf.strip(), "INFO")
            self._buf = ""