from __future__ import annotations

from collections.abc import Callable
import os
import tkinter as tk
import customtkinter as ctk
from PIL import Image, ImageOps, ImageTk

from shared.ui_styles import (
    APP_BG,
    BORDER_SUBTLE,
    FONT_MICRO,
    FONT_SMALL,
    FONT_SMALL_BOLD,
    INPUT_BG,
    SMALL_BTN_STYLE,
    SURFACE_BG,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
)

ZOOM_LEVELS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0)


class PdfPagePreviewModal(ctk.CTkToplevel):
    """Resizable, zoomable, pannable PDF page inspector with live page selection toggle."""

    def __init__(
        self,
        master,
        pdf_path: str,
        initial_page: int = 0,
        is_page_selected: Callable[[int], bool] | None = None,
        on_toggle_page: Callable[[int, bool], None] | None = None,
    ):
        super().__init__(master)
        self.title(f"Page Inspector — {os.path.basename(pdf_path)}")
        self.geometry("860x740")
        self.minsize(600, 480)
        self.configure(fg_color=APP_BG)

        # Keep modal permanently above the parent window on Windows
        try:
            self.transient(master)
        except Exception:
            pass

        self._pdf_path = os.path.abspath(pdf_path)
        self._is_page_selected = is_page_selected
        self._on_toggle_page = on_toggle_page
        self._doc = None
        self._total_pages = 0
        self._page_idx = max(0, initial_page)
        self._zoom = 1.0
        self._fit_mode = True
        self._tk_img: ImageTk.PhotoImage | None = None
        self._resize_timer: str | None = None

        self._include_var = tk.BooleanVar(value=True)

        self._open_doc()
        self._build_ui()
        self._bind_events()
        self.after(20, self._bring_to_front)
        self.after(60, self._render_current_page)

    def _bring_to_front(self):
        try:
            self.lift()
            self.attributes("-topmost", True)
            self.focus_force()
            self.after(150, lambda: self.winfo_exists() and self.attributes("-topmost", False))
        except Exception:
            pass

    def _open_doc(self):
        import pypdfium2 as pdfium

        self._doc = pdfium.PdfDocument(self._pdf_path)
        self._total_pages = len(self._doc)
        self._page_idx = min(self._page_idx, max(0, self._total_pages - 1))

    def _build_ui(self):
        # Top toolbar
        bar = ctk.CTkFrame(self, fg_color=SURFACE_BG, border_width=1, border_color=BORDER_SUBTLE, corner_radius=0)
        bar.pack(side="top", fill="x")

        inner = ctk.CTkFrame(bar, fg_color="transparent")
        inner.pack(fill="x", padx=14, pady=8)

        # Navigation
        self.prev_btn = ctk.CTkButton(inner, text="◀ Prev", width=68, command=lambda: self._step_page(-1), **SMALL_BTN_STYLE)
        self.prev_btn.pack(side="left", padx=(0, 6))

        self.page_lbl = ctk.CTkLabel(
            inner, text="Page 1 / 1", font=FONT_SMALL_BOLD, text_color=TEXT_PRIMARY, width=96
        )
        self.page_lbl.pack(side="left")

        self.next_btn = ctk.CTkButton(inner, text="Next ▶", width=68, command=lambda: self._step_page(1), **SMALL_BTN_STYLE)
        self.next_btn.pack(side="left", padx=(6, 14))

        # Live include toggle synced with parent checkboxes
        if self._is_page_selected is not None and self._on_toggle_page is not None:
            self.include_chk = ctk.CTkCheckBox(
                inner,
                text="Include in export",
                variable=self._include_var,
                font=FONT_SMALL,
                checkbox_width=18,
                checkbox_height=18,
                command=self._on_include_toggled,
            )
            self.include_chk.pack(side="left")
        else:
            self.include_chk = None

        # Zoom controls (right-aligned)
        ctk.CTkButton(inner, text="Fit", width=44, command=self._set_fit_mode, **SMALL_BTN_STYLE).pack(
            side="right", padx=(6, 0)
        )
        ctk.CTkButton(inner, text="+", width=32, command=lambda: self._step_zoom(1), **SMALL_BTN_STYLE).pack(
            side="right", padx=(4, 0)
        )
        self.zoom_lbl = ctk.CTkLabel(inner, text="Fit", font=FONT_SMALL_BOLD, text_color=TEXT_SECONDARY, width=50)
        self.zoom_lbl.pack(side="right", padx=(4, 4))
        ctk.CTkButton(inner, text="−", width=32, command=lambda: self._step_zoom(-1), **SMALL_BTN_STYLE).pack(
            side="right"
        )

        # Scrollable & pannable viewport canvas
        body = ctk.CTkFrame(self, fg_color=INPUT_BG, corner_radius=0)
        body.pack(side="top", fill="both", expand=True)
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)

        self.canvas = tk.Canvas(
            body, bg=INPUT_BG, highlightthickness=0, borderwidth=0, cursor="fleur"
        )
        self.v_scroll = ctk.CTkScrollbar(body, orientation="vertical", command=self.canvas.yview)
        self.h_scroll = ctk.CTkScrollbar(body, orientation="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.v_scroll.set, xscrollcommand=self.h_scroll.set)

        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.v_scroll.grid(row=0, column=1, sticky="ns")
        self.h_scroll.grid(row=1, column=0, sticky="ew")

        # Bottom hint bar
        hint = ctk.CTkFrame(self, fg_color=SURFACE_BG, corner_radius=0)
        hint.pack(side="bottom", fill="x")
        ctk.CTkLabel(
            hint,
            text="Ctrl+Wheel or +/- to zoom  •  Drag to pan  •  ← / → switch pages  •  Esc close",
            font=FONT_MICRO,
            text_color=TEXT_MUTED,
        ).pack(side="left", padx=14, pady=4)

    def _bind_events(self):
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _e: self._on_close())
        self.bind("<Left>", lambda _e: self._step_page(-1))
        self.bind("<Right>", lambda _e: self._step_page(1))
        self.bind("<plus>", lambda _e: self._step_zoom(1))
        self.bind("<equal>", lambda _e: self._step_zoom(1))
        self.bind("<minus>", lambda _e: self._step_zoom(-1))
        self.bind("<0>", lambda _e: self._set_fit_mode())

        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.bind("<ButtonPress-1>", self._on_pan_start)
        self.canvas.bind("<B1-Motion>", self._on_pan_move)
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind("<Control-MouseWheel>", self._on_ctrl_mousewheel)

    def _on_pan_start(self, event):
        self.canvas.scan_mark(event.x, event.y)

    def _on_pan_move(self, event):
        self.canvas.scan_dragto(event.x, event.y, gain=1)

    def _on_mousewheel(self, event):
        if event.state & 0x4:  # Control pressed
            self._step_zoom(1 if event.delta > 0 else -1)
            return "break"
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        return "break"

    def _on_ctrl_mousewheel(self, event):
        self._step_zoom(1 if event.delta > 0 else -1)
        return "break"

    def _on_canvas_resize(self, _event=None):
        if not self._fit_mode:
            self._center_image()
            return
        if self._resize_timer:
            try:
                self.after_cancel(self._resize_timer)
            except Exception:
                pass
        self._resize_timer = self.after(90, self._render_current_page)

    def _on_include_toggled(self):
        if self._on_toggle_page is not None:
            self._on_toggle_page(self._page_idx, bool(self._include_var.get()))

    def _step_page(self, delta: int):
        nxt = self._page_idx + delta
        if 0 <= nxt < self._total_pages:
            self._page_idx = nxt
            self._render_current_page()

    def _step_zoom(self, direction: int):
        self._fit_mode = False
        if direction > 0:
            higher = [z for z in ZOOM_LEVELS if z > self._zoom + 0.02]
            self._zoom = higher[0] if higher else ZOOM_LEVELS[-1]
        else:
            lower = [z for z in ZOOM_LEVELS if z < self._zoom - 0.02]
            self._zoom = lower[-1] if lower else ZOOM_LEVELS[0]
        self._render_current_page()

    def _set_fit_mode(self):
        self._fit_mode = True
        self._render_current_page()

    def _center_image(self):
        if self._tk_img is None:
            return
        cw = max(self.canvas.winfo_width(), 1)
        ch = max(self.canvas.winfo_height(), 1)
        iw = self._tk_img.width()
        ih = self._tk_img.height()
        pad = 24
        total_w = max(cw, iw + pad * 2)
        total_h = max(ch, ih + pad * 2)
        cx = total_w // 2
        cy = total_h // 2
        self.canvas.delete("all")
        self.canvas.create_image(cx, cy, image=self._tk_img, anchor="center")
        self.canvas.configure(scrollregion=(0, 0, total_w, total_h))

    def _render_current_page(self):
        self._resize_timer = None
        if self._doc is None or self._total_pages <= 0:
            return

        self.page_lbl.configure(text=f"Page {self._page_idx + 1} / {self._total_pages}")
        self.prev_btn.configure(state="normal" if self._page_idx > 0 else "disabled")
        self.next_btn.configure(state="normal" if self._page_idx < self._total_pages - 1 else "disabled")

        if self.include_chk is not None and self._is_page_selected is not None:
            self._include_var.set(bool(self._is_page_selected(self._page_idx)))

        page = self._doc[self._page_idx]
        try:
            pw, ph = page.get_size()  # PDF points (72 DPI)
            cw = max(self.canvas.winfo_width() - 48, 320)
            ch = max(self.canvas.winfo_height() - 48, 320)

            if self._fit_mode:
                scale = min(cw / max(pw, 1.0), ch / max(ph, 1.0))
                scale = max(0.35, min(scale, 3.0))
                self._zoom = scale / (96.0 / 72.0)
                self.zoom_lbl.configure(text=f"{int(round(self._zoom * 100))}%")
            else:
                scale = self._zoom * (96.0 / 72.0)
                self.zoom_lbl.configure(text=f"{int(round(self._zoom * 100))}%")

            bitmap = page.render(scale=scale)
            try:
                pil_img = bitmap.to_pil()
                try:
                    self._tk_img = ImageTk.PhotoImage(pil_img)
                finally:
                    pil_img.close()
            finally:
                bitmap.close()
        finally:
            page.close()

        self._center_image()
        self.canvas.xview_moveto(0.0)
        self.canvas.yview_moveto(0.0)

    def _on_close(self):
        if self._resize_timer:
            try:
                self.after_cancel(self._resize_timer)
            except Exception:
                pass
        if self._doc is not None:
            try:
                self._doc.close()
            except Exception:
                pass
            self._doc = None
        self.destroy()

class ImageSequencePreviewModal(ctk.CTkToplevel):
    """Resizable, zoomable, pannable image inspector for queued Images-to-PDF files."""

    def __init__(self, master, image_paths: list[str], initial_index: int = 0):
        super().__init__(master)
        self._paths = [os.path.abspath(p) for p in image_paths if os.path.isfile(p)]
        self._idx = max(0, min(initial_index, max(0, len(self._paths) - 1)))
        self._zoom = 1.0
        self._fit_mode = True
        self._tk_img: ImageTk.PhotoImage | None = None
        self._resize_timer: str | None = None

        self.title("Image Inspector — Media Utilities")
        self.geometry("860x740")
        self.minsize(600, 480)
        self.configure(fg_color=APP_BG)
        try:
            self.transient(master)
        except Exception:
            pass

        self._build_ui()
        self._bind_events()
        self.after(20, self._bring_to_front)
        self.after(60, self._render_current)

    def _bring_to_front(self):
        try:
            self.lift()
            self.attributes("-topmost", True)
            self.focus_force()
            self.after(150, lambda: self.winfo_exists() and self.attributes("-topmost", False))
        except Exception:
            pass

    def _build_ui(self):
        bar = ctk.CTkFrame(self, fg_color=SURFACE_BG, border_width=1, border_color=BORDER_SUBTLE, corner_radius=0)
        bar.pack(side="top", fill="x")

        inner = ctk.CTkFrame(bar, fg_color="transparent")
        inner.pack(fill="x", padx=14, pady=8)

        self.prev_btn = ctk.CTkButton(inner, text="◀ Prev", width=68, command=lambda: self._step(-1), **SMALL_BTN_STYLE)
        self.prev_btn.pack(side="left", padx=(0, 6))

        self.page_lbl = ctk.CTkLabel(inner, text="1 / 1", font=FONT_SMALL_BOLD, text_color=TEXT_PRIMARY, width=76)
        self.page_lbl.pack(side="left")

        self.next_btn = ctk.CTkButton(inner, text="Next ▶", width=68, command=lambda: self._step(1), **SMALL_BTN_STYLE)
        self.next_btn.pack(side="left", padx=(6, 12))

        self.name_lbl = ctk.CTkLabel(inner, text="", font=FONT_SMALL, text_color=TEXT_SECONDARY, anchor="w")
        self.name_lbl.pack(side="left", fill="x", expand=True)

        ctk.CTkButton(inner, text="Fit", width=44, command=self._set_fit_mode, **SMALL_BTN_STYLE).pack(side="right", padx=(6, 0))
        ctk.CTkButton(inner, text="+", width=32, command=lambda: self._step_zoom(1), **SMALL_BTN_STYLE).pack(side="right", padx=(4, 0))
        self.zoom_lbl = ctk.CTkLabel(inner, text="Fit", font=FONT_SMALL_BOLD, text_color=TEXT_SECONDARY, width=50)
        self.zoom_lbl.pack(side="right", padx=(4, 4))
        ctk.CTkButton(inner, text="−", width=32, command=lambda: self._step_zoom(-1), **SMALL_BTN_STYLE).pack(side="right")

        body = ctk.CTkFrame(self, fg_color=INPUT_BG, corner_radius=0)
        body.pack(side="top", fill="both", expand=True)
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)

        self.canvas = tk.Canvas(body, bg=INPUT_BG, highlightthickness=0, borderwidth=0, cursor="fleur")
        self.v_scroll = ctk.CTkScrollbar(body, orientation="vertical", command=self.canvas.yview)
        self.h_scroll = ctk.CTkScrollbar(body, orientation="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.v_scroll.set, xscrollcommand=self.h_scroll.set)

        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.v_scroll.grid(row=0, column=1, sticky="ns")
        self.h_scroll.grid(row=1, column=0, sticky="ew")

        hint = ctk.CTkFrame(self, fg_color=SURFACE_BG, corner_radius=0)
        hint.pack(side="bottom", fill="x")
        ctk.CTkLabel(
            hint,
            text="Ctrl+Wheel or +/- to zoom  •  Drag to pan  •  ← / → switch images  •  Esc close",
            font=FONT_MICRO,
            text_color=TEXT_MUTED,
        ).pack(side="left", padx=14, pady=4)

    def _bind_events(self):
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _e: self._on_close())
        self.bind("<Left>", lambda _e: self._step(-1))
        self.bind("<Right>", lambda _e: self._step(1))
        self.bind("<plus>", lambda _e: self._step_zoom(1))
        self.bind("<equal>", lambda _e: self._step_zoom(1))
        self.bind("<minus>", lambda _e: self._step_zoom(-1))
        self.bind("<0>", lambda _e: self._set_fit_mode())

        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.bind("<ButtonPress-1>", lambda e: self.canvas.scan_mark(e.x, e.y))
        self.canvas.bind("<B1-Motion>", lambda e: self.canvas.scan_dragto(e.x, e.y, gain=1))
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind("<Control-MouseWheel>", self._on_ctrl_mousewheel)

    def _on_mousewheel(self, event):
        if event.state & 0x4:
            self._step_zoom(1 if event.delta > 0 else -1)
            return "break"
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        return "break"

    def _on_ctrl_mousewheel(self, event):
        self._step_zoom(1 if event.delta > 0 else -1)
        return "break"

    def _on_canvas_resize(self, _event=None):
        if not self._fit_mode:
            self._center_image()
            return
        if self._resize_timer:
            try:
                self.after_cancel(self._resize_timer)
            except Exception:
                pass
        self._resize_timer = self.after(90, self._render_current)

    def _step(self, delta: int):
        nxt = self._idx + delta
        if 0 <= nxt < len(self._paths):
            self._idx = nxt
            self._render_current()

    def _step_zoom(self, direction: int):
        self._fit_mode = False
        if direction > 0:
            higher = [z for z in ZOOM_LEVELS if z > self._zoom + 0.02]
            self._zoom = higher[0] if higher else ZOOM_LEVELS[-1]
        else:
            lower = [z for z in ZOOM_LEVELS if z < self._zoom - 0.02]
            self._zoom = lower[-1] if lower else ZOOM_LEVELS[0]
        self._render_current()

    def _set_fit_mode(self):
        self._fit_mode = True
        self._render_current()

    def _center_image(self):
        if self._tk_img is None:
            return
        cw = max(self.canvas.winfo_width(), 1)
        ch = max(self.canvas.winfo_height(), 1)
        iw = self._tk_img.width()
        ih = self._tk_img.height()
        pad = 24
        total_w = max(cw, iw + pad * 2)
        total_h = max(ch, ih + pad * 2)
        self.canvas.delete("all")
        self.canvas.create_image(total_w // 2, total_h // 2, image=self._tk_img, anchor="center")
        self.canvas.configure(scrollregion=(0, 0, total_w, total_h))

    def _render_current(self):
        self._resize_timer = None
        if not self._paths:
            return
        path = self._paths[self._idx]
        self.page_lbl.configure(text=f"{self._idx + 1} / {len(self._paths)}")
        self.name_lbl.configure(text=os.path.basename(path))
        self.prev_btn.configure(state="normal" if self._idx > 0 else "disabled")
        self.next_btn.configure(state="normal" if self._idx < len(self._paths) - 1 else "disabled")

        with Image.open(path) as raw_im:
            oriented = ImageOps.exif_transpose(raw_im).convert("RGBA")
            iw, ih = oriented.size
            cw = max(self.canvas.winfo_width() - 48, 320)
            ch = max(self.canvas.winfo_height() - 48, 320)

            if self._fit_mode:
                scale = min(cw / max(iw, 1), ch / max(ih, 1))
                scale = max(0.1, min(scale, 3.0))
                self._zoom = scale
            else:
                scale = self._zoom

            self.zoom_lbl.configure(text=f"{int(round(self._zoom * 100))}%")
            rw = max(1, int(round(iw * scale)))
            rh = max(1, int(round(ih * scale)))
            resized = oriented.resize((rw, rh), Image.Resampling.LANCZOS)
            self._tk_img = ImageTk.PhotoImage(resized)
            resized.close()
            oriented.close()

        self._center_image()
        self.canvas.xview_moveto(0.0)
        self.canvas.yview_moveto(0.0)

    def _on_close(self):
        if self._resize_timer:
            try:
                self.after_cancel(self._resize_timer)
            except Exception:
                pass
        self.destroy()
