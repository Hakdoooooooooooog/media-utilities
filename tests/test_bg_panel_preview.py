from __future__ import annotations

import contextlib
import gc
import os
import tkinter as tk

import customtkinter as ctk
import pytest
from PIL import Image

from shared.panels.bg_panel import RemoveBgPanel


def _pump_events(root: tk.Tk, duration: float = 0.25) -> None:
    after_id = root.after(int(duration * 1000), root.quit)
    try:
        root.mainloop()
    finally:
        with contextlib.suppress(tk.TclError):
            root.after_cancel(after_id)


def test_bg_panel_switching_images_after_output_preview_no_tclerror(tmp_path) -> None:
    try:
        root = ctk.CTk()
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable: {exc}")

    root.withdraw()
    callback_errors: list[str] = []
    root.report_callback_exception = lambda _exc, val, _tb: callback_errors.append(str(val))
    try:
        panel = RemoveBgPanel(
            root,
            default_dir=str(tmp_path),
            on_change=lambda: None,
            on_immediate_save=lambda: None,
            log=lambda _msg, _lvl="INFO": None,
            add_tooltip=lambda *_a, **_kw: None,
        )
        panel.pack()

        img1 = tmp_path / "first.png"
        img2 = tmp_path / "second.png"
        out1 = tmp_path / "first_nobg.png"
        out2 = tmp_path / "second_nobg.png"
        for p, color in (
            (img1, (220, 60, 40, 255)),
            (img2, (40, 120, 220, 255)),
            (out1, (220, 60, 40, 180)),
            (out2, (40, 120, 220, 180)),
        ):
            Image.new("RGBA", (32, 32), color).save(p)

        panel.load_files([str(img1)], log_selection=False, append=False)
        panel.set_preview(str(out1))
        _pump_events(root, 0.3)

        # Loading a new image clears the output preview, then GC collects the old CTkImage.
        panel.load_files([str(img2)], log_selection=False, append=False)
        gc.collect()
        _pump_events(root, 0.3)

        assert os.path.abspath(panel.input_var.get()) == os.path.abspath(str(img2))

        panel.set_preview(str(out2))
        _pump_events(root, 0.3)
        assert panel._out_thumb is not None

        panel.set_input_preview(None)
        gc.collect()
        panel.load_files([str(img1)], log_selection=False, append=False)
        _pump_events(root, 0.3)
        assert os.path.abspath(panel.input_var.get()) == os.path.abspath(str(img1))
        assert callback_errors == []
    finally:
        panel.shutdown()
        root.destroy()
