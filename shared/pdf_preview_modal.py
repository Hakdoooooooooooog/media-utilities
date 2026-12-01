from __future__ import annotations

import contextlib
import os
import sys
import threading
import tkinter as tk
from collections.abc import Callable

import customtkinter as ctk
from PIL import Image, ImageOps, ImageTk

from shared.logging_setup import get_logger
from shared.ui_styles import (
    APP_BG,
    BORDER_SUBTLE,
    ENTRY_STYLE,
    ERR_TEXT,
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

logger = get_logger(__name__)

ZOOM_LEVELS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0)
MAX_RENDER_DIM = 4096
MAX_RENDER_PIXELS = 16_000_000


def _clamp_dimensions(w: int, h: int, max_dim: int = MAX_RENDER_DIM, max_pixels: int = MAX_RENDER_PIXELS) -> tuple[int, int]:
    w = max(1, w)
    h = max(1, h)
    scale = 1.0
    if w > max_dim or h > max_dim:
        scale = min(scale, max_dim / max(w, h))
    if (w * scale) * (h * scale) > max_pixels:
        scale = min(scale, (max_pixels / (w * h)) ** 0.5)
    return max(1, int(round(w * scale))), max(1, int(round(h * scale)))


class _BasePreviewModal(ctk.CTkToplevel):
    """Shared zoomable, pannable preview modal with async rendering and deterministic cleanup."""

    def __init__(self, master, title: str, hint_text: str):
        super().__init__(master)
        self.title(title)
        self.geometry("860x740")
        self.minsize(600, 480)
        self.configure(fg_color=APP_BG)
        with contextlib.suppress(tk.TclError):
            self.transient(master)

        self._zoom = 1.0
        self._fit_mode = True
        self._tk_img: ImageTk.PhotoImage | None = None
        self._canvas_img_id: int | None = None
        self._resize_timer: str | None = None
        self._render_gen_id = 0
        self._closed = False
        self._preserve_scroll_on_render = False
        self._pending_scroll: tuple[float, float] | None = None

        self._build_shell(hint_text)
        self._bind_common_events()
        self.after(20, self._bring_to_front)

    def _bring_to_front(self) -> None:
        try:
            if not self.winfo_exists():
                return
            self.lift()
            self.focus_force()
        except tk.TclError:
            pass

    def _build_shell(self, hint_text: str) -> None:
        bar = ctk.CTkFrame(
            self, fg_color=SURFACE_BG, border_width=1, border_color=BORDER_SUBTLE, corner_radius=0
        )
        bar.pack(side="top", fill="x")

        self.toolbar_inner = ctk.CTkFrame(bar, fg_color="transparent")
        self.toolbar_inner.pack(fill="x", padx=14, pady=8)

        self.prev_btn = ctk.CTkButton(
            self.toolbar_inner, text="◀ Prev", width=68, command=lambda: self._step_item(-1), **SMALL_BTN_STYLE
        )
        self.prev_btn.pack(side="left", padx=(0, 6))

        self.page_lbl = ctk.CTkLabel(
            self.toolbar_inner, text="0 / 0", font=FONT_SMALL_BOLD, text_color=TEXT_PRIMARY, width=88
        )
        self.page_lbl.pack(side="left")

        self.next_btn = ctk.CTkButton(
            self.toolbar_inner, text="Next ▶", width=68, command=lambda: self._step_item(1), **SMALL_BTN_STYLE
        )
        self.next_btn.pack(side="left", padx=(6, 12))

        self._build_extra_toolbar(self.toolbar_inner)

        ctk.CTkButton(
            self.toolbar_inner, text="Fit", width=44, command=self._set_fit_mode, **SMALL_BTN_STYLE
        ).pack(side="right", padx=(6, 0))
        ctk.CTkButton(
            self.toolbar_inner, text="+", width=32, command=lambda: self._step_zoom(1), **SMALL_BTN_STYLE
        ).pack(side="right", padx=(4, 0))
        self.zoom_lbl = ctk.CTkLabel(
            self.toolbar_inner, text="Fit", font=FONT_SMALL_BOLD, text_color=TEXT_SECONDARY, width=52
        )
        self.zoom_lbl.pack(side="right", padx=(4, 4))
        ctk.CTkButton(
            self.toolbar_inner, text="−", width=32, command=lambda: self._step_zoom(-1), **SMALL_BTN_STYLE
        ).pack(side="right")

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

        self.status_overlay = ctk.CTkLabel(
            body, text="", font=FONT_SMALL, text_color=TEXT_SECONDARY, fg_color=INPUT_BG
        )

        hint = ctk.CTkFrame(self, fg_color=SURFACE_BG, corner_radius=0)
        hint.pack(side="bottom", fill="x")
        ctk.CTkLabel(hint, text=hint_text, font=FONT_MICRO, text_color=TEXT_MUTED).pack(
            side="left", padx=14, pady=4
        )

    def _build_extra_toolbar(self, _toolbar: ctk.CTkFrame) -> None:
        pass

    def _bind_common_events(self) -> None:
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", self._on_escape)
        self.bind("<Left>", lambda _e: self._step_item(-1))
        self.bind("<Right>", lambda _e: self._step_item(1))
        self.bind("<Prior>", lambda _e: self._step_item(-1))
        self.bind("<Next>", lambda _e: self._step_item(1))
        self.bind("<Home>", lambda _e: self._jump_item(0))
        self.bind("<End>", lambda _e: self._jump_item(max(0, self._get_count() - 1)))
        self.bind("<plus>", lambda _e: self._step_zoom(1))
        self.bind("<equal>", lambda _e: self._step_zoom(1))
        self.bind("<KP_Add>", lambda _e: self._step_zoom(1))
        self.bind("<minus>", lambda _e: self._step_zoom(-1))
        self.bind("<KP_Subtract>", lambda _e: self._step_zoom(-1))
        self.bind("<0>", lambda _e: self._set_fit_mode())
        self.bind("<KP_0>", lambda _e: self._set_fit_mode())

        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.bind("<ButtonPress-1>", lambda e: self.canvas.scan_mark(e.x, e.y))
        self.canvas.bind("<B1-Motion>", lambda e: self.canvas.scan_dragto(e.x, e.y, gain=1))
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind("<Shift-MouseWheel>", self._on_shift_mousewheel)
        self.canvas.bind("<Control-MouseWheel>", self._on_ctrl_mousewheel)
        self.canvas.bind("<Button-4>", lambda _e: self.canvas.yview_scroll(-2, "units"))
        self.canvas.bind("<Button-5>", lambda _e: self.canvas.yview_scroll(2, "units"))

    def _on_escape(self, _event=None) -> str:
        self.destroy()
        return "break"

    def _on_mousewheel(self, event) -> str:
        if event.state & 0x4:
            self._step_zoom(1 if event.delta > 0 else -1)
            return "break"
        units = -event.delta if sys.platform == "darwin" else int(-1 * (event.delta / 120))
        if units == 0 and event.delta != 0:
            units = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(units, "units")
        return "break"

    def _on_shift_mousewheel(self, event) -> str:
        units = -event.delta if sys.platform == "darwin" else int(-1 * (event.delta / 120))
        if units == 0 and event.delta != 0:
            units = -1 if event.delta > 0 else 1
        self.canvas.xview_scroll(units, "units")
        return "break"

    def _on_ctrl_mousewheel(self, event) -> str:
        self._step_zoom(1 if event.delta > 0 else -1)
        return "break"

    def _on_canvas_resize(self, _event=None) -> None:
        if not self._fit_mode:
            self._center_image()
            return
        if self._resize_timer:
            with contextlib.suppress(tk.TclError):
                self.after_cancel(self._resize_timer)
        self._resize_timer = self.after(90, lambda: self._request_render(preserve_scroll=False))

    def _display_dpi(self) -> float:
        try:
            dpi = float(self.winfo_fpixels("1i"))
            return dpi if 48.0 <= dpi <= 480.0 else 96.0
        except tk.TclError:
            return 96.0

    def _capture_scroll_center(self) -> tuple[float, float]:
        x0, x1 = self.canvas.xview()
        y0, y1 = self.canvas.yview()
        return ((x0 + x1) * 0.5, (y0 + y1) * 0.5)

    def _step_zoom(self, direction: int) -> None:
        self._fit_mode = False
        if direction > 0:
            higher = [z for z in ZOOM_LEVELS if z > self._zoom + 0.02]
            self._zoom = higher[0] if higher else ZOOM_LEVELS[-1]
        else:
            lower = [z for z in ZOOM_LEVELS if z < self._zoom - 0.02]
            self._zoom = lower[-1] if lower else ZOOM_LEVELS[0]
        self._request_render(preserve_scroll=True)

    def _set_fit_mode(self) -> None:
        self._fit_mode = True
        self._request_render(preserve_scroll=False)

    def _center_image(self) -> None:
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
        if self._canvas_img_id is None:
            self._canvas_img_id = self.canvas.create_image(cx, cy, image=self._tk_img, anchor="center")
        else:
            self.canvas.itemconfigure(self._canvas_img_id, image=self._tk_img)
            self.canvas.coords(self._canvas_img_id, cx, cy)
        self.canvas.configure(scrollregion=(0, 0, total_w, total_h))

    def _apply_rendered_pil(self, pil_img: Image.Image, zoom_pct: int, gen_id: int) -> None:
        try:
            if self._closed or not self.winfo_exists() or gen_id != self._render_gen_id:
                return
            self.status_overlay.place_forget()
            self.zoom_lbl.configure(text=f"{zoom_pct}%")
            self._tk_img = ImageTk.PhotoImage(pil_img)
            self._center_image()

            if self._pending_scroll is not None:
                cx, cy = self._pending_scroll
                x0, x1 = self.canvas.xview()
                y0, y1 = self.canvas.yview()
                self.canvas.xview_moveto(max(0.0, min(1.0, cx - (x1 - x0) * 0.5)))
                self.canvas.yview_moveto(max(0.0, min(1.0, cy - (y1 - y0) * 0.5)))
            else:
                self.canvas.xview_moveto(0.0)
                self.canvas.yview_moveto(0.0)
        finally:
            pil_img.close()

    def _show_overlay(self, text: str, is_error: bool = False) -> None:
        if self._closed or not self.winfo_exists():
            return
        self.status_overlay.configure(text=text, text_color=ERR_TEXT if is_error else TEXT_SECONDARY)
        self.status_overlay.place(relx=0.5, rely=0.5, anchor="center")

    def _get_count(self) -> int:
        return 0

    def _step_item(self, _delta: int) -> None:
        pass

    def _jump_item(self, _index: int) -> None:
        pass

    def _request_render(self, preserve_scroll: bool = False) -> None:
        pass

    def _cleanup_resources(self) -> None:
        pass

    def destroy(self) -> None:
        self._closed = True
        self._render_gen_id += 1
        if self._resize_timer:
            with contextlib.suppress(tk.TclError, ValueError):
                self.after_cancel(self._resize_timer)
            self._resize_timer = None
        self._tk_img = None
        self._cleanup_resources()
        super().destroy()


class PdfPagePreviewModal(_BasePreviewModal):
    """Resizable, zoomable, pannable PDF page inspector with live page selection toggle."""

    def __init__(
        self,
        master,
        pdf_path: str,
        initial_page: int = 0,
        is_page_selected: Callable[[int], bool] | None = None,
        on_toggle_page: Callable[[int, bool], None] | None = None,
    ):
        self._pdf_path = os.path.abspath(pdf_path)
        self._is_page_selected = is_page_selected
        self._on_toggle_page = on_toggle_page
        self._doc = None
        self._doc_lock = threading.Lock()
        self._total_pages = 0
        self._page_idx = max(0, initial_page)
        self._open_error: str | None = None
        self._include_var = tk.BooleanVar(value=True)

        self._open_doc()
        super().__init__(
            master,
            title=f"Page Inspector — {os.path.basename(pdf_path)}",
            hint_text="Ctrl+Wheel or +/- to zoom  •  Drag to pan  •  ← / → pages  •  Space toggle include  •  Esc close",
        )
        self.bind("<space>", self._on_space_toggle)
        self.after(60, lambda: self._request_render(preserve_scroll=False))

    def _open_doc(self) -> None:
        try:
            import pypdfium2 as pdfium

            self._doc = pdfium.PdfDocument(self._pdf_path)
            self._total_pages = len(self._doc)
            self._page_idx = min(self._page_idx, max(0, self._total_pages - 1))
        except Exception as exc:
            logger.warning("Failed to open PDF for preview: %s", exc)
            self._open_error = "Could not preview PDF (file may be encrypted or damaged)."
            self._doc = None
            self._total_pages = 0

    def _build_extra_toolbar(self, toolbar: ctk.CTkFrame) -> None:
        self._jump_var = tk.StringVar()
        self._jump_entry = ctk.CTkEntry(
            toolbar,
            textvariable=self._jump_var,
            placeholder_text="Go #",
            width=54,
            **{**ENTRY_STYLE, "height": 28},
        )
        self._jump_entry.pack(side="left", padx=(0, 12))
        self._jump_entry.bind("<Return>", self._on_jump_submitted)

        if self._is_page_selected is not None and self._on_toggle_page is not None:
            self.include_chk = ctk.CTkCheckBox(
                toolbar,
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

    def _on_jump_submitted(self, _event=None) -> str:
        raw = self._jump_var.get().strip()
        if raw.isdigit() and self._total_pages > 0:
            target = max(0, min(int(raw) - 1, self._total_pages - 1))
            self._jump_item(target)
        self.focus_set()
        return "break"

    def _on_space_toggle(self, event) -> str | None:
        if isinstance(event.widget, (tk.Entry, tk.Text)):
            return None
        if self.include_chk is not None:
            self._include_var.set(not self._include_var.get())
            self._on_include_toggled()
            return "break"
        return None

    def _on_include_toggled(self) -> None:
        if self._on_toggle_page is not None:
            self._on_toggle_page(self._page_idx, bool(self._include_var.get()))

    def _get_count(self) -> int:
        return self._total_pages

    def _step_item(self, delta: int) -> None:
        self._jump_item(self._page_idx + delta)

    def _jump_item(self, index: int) -> None:
        if 0 <= index < self._total_pages and index != self._page_idx:
            self._page_idx = index
            self._request_render(preserve_scroll=False)

    def _request_render(self, preserve_scroll: bool = False) -> None:
        self._resize_timer = None
        if self._closed:
            return
        if self._open_error or self._doc is None or self._total_pages <= 0:
            self.page_lbl.configure(text="0 / 0")
            self.prev_btn.configure(state="disabled")
            self.next_btn.configure(state="disabled")
            self._show_overlay(self._open_error or "PDF has no pages.", is_error=bool(self._open_error))
            return

        self.page_lbl.configure(text=f"Page {self._page_idx + 1} / {self._total_pages}")
        self.prev_btn.configure(state="normal" if self._page_idx > 0 else "disabled")
        self.next_btn.configure(state="normal" if self._page_idx < self._total_pages - 1 else "disabled")
        if self.include_chk is not None and self._is_page_selected is not None:
            self._include_var.set(bool(self._is_page_selected(self._page_idx)))

        self._render_gen_id += 1
        gen_id = self._render_gen_id
        self._pending_scroll = self._capture_scroll_center() if preserve_scroll else None
        cw = max(self.canvas.winfo_width() - 48, 320)
        ch = max(self.canvas.winfo_height() - 48, 320)
        dpi = self._display_dpi()
        fit_mode = self._fit_mode
        zoom_snap = self._zoom
        page_idx = self._page_idx

        def _worker() -> None:
            with self._doc_lock:
                if self._closed or self._doc is None or gen_id != self._render_gen_id:
                    return
                page = self._doc[page_idx]
                try:
                    pw, ph = page.get_size()
                    dpi_scale = dpi / 72.0
                    if fit_mode:
                        scale = min(cw / max(pw, 1.0), ch / max(ph, 1.0))
                        scale = max(0.35, min(scale, 3.0))
                        eff_zoom = scale / dpi_scale
                    else:
                        eff_zoom = zoom_snap
                        scale = eff_zoom * dpi_scale

                    rw, rh = _clamp_dimensions(int(round(pw * scale)), int(round(ph * scale)))
                    clamped_scale = min(rw / max(pw, 1.0), rh / max(ph, 1.0))
                    bitmap = page.render(scale=max(0.1, clamped_scale))
                    try:
                        pil_img = bitmap.to_pil()
                    finally:
                        bitmap.close()
                finally:
                    page.close()

            if self._closed or gen_id != self._render_gen_id:
                pil_img.close()
                return

            zoom_pct = int(round(eff_zoom * 100))

            def _apply() -> None:
                self._zoom = eff_zoom
                self._apply_rendered_pil(pil_img, zoom_pct, gen_id)

            try:
                self.after(0, _apply)
            except tk.TclError:
                pil_img.close()

        threading.Thread(target=_worker, daemon=True).start()

    def _cleanup_resources(self) -> None:
        with self._doc_lock:
            if self._doc is not None:
                with contextlib.suppress(Exception):
                    self._doc.close()
                self._doc = None


class ImageSequencePreviewModal(_BasePreviewModal):
    """Resizable, zoomable, pannable image inspector with decoded-source caching."""

    def __init__(self, master, image_paths: list[str], initial_index: int = 0):
        self._paths = [os.path.abspath(p) for p in image_paths if os.path.isfile(p)]
        self._idx = max(0, min(initial_index, max(0, len(self._paths) - 1)))
        self._cached_idx: int = -1
        self._cached_pil: Image.Image | None = None
        self._img_lock = threading.Lock()

        super().__init__(
            master,
            title="Image Inspector — Media Utilities",
            hint_text="Ctrl+Wheel or +/- to zoom  •  Drag to pan  •  ← / → switch images  •  Esc close",
        )
        self.after(60, lambda: self._request_render(preserve_scroll=False))

    def _build_extra_toolbar(self, toolbar: ctk.CTkFrame) -> None:
        self.name_lbl = ctk.CTkLabel(
            toolbar, text="", font=FONT_SMALL, text_color=TEXT_SECONDARY, anchor="w"
        )
        self.name_lbl.pack(side="left", fill="x", expand=True)

    def _get_count(self) -> int:
        return len(self._paths)

    def _step_item(self, delta: int) -> None:
        self._jump_item(self._idx + delta)

    def _jump_item(self, index: int) -> None:
        if 0 <= index < len(self._paths) and index != self._idx:
            self._idx = index
            self._request_render(preserve_scroll=False)

    def _load_cached_source(self, idx: int) -> Image.Image:
        if self._cached_idx == idx and self._cached_pil is not None:
            return self._cached_pil
        if self._cached_pil is not None:
            self._cached_pil.close()
            self._cached_pil = None
        path = self._paths[idx]
        with Image.open(path) as raw_im:
            oriented = ImageOps.exif_transpose(raw_im)
            try:
                rgba = oriented.convert("RGBA")
            finally:
                if oriented is not raw_im:
                    oriented.close()
        self._cached_pil = rgba
        self._cached_idx = idx
        return rgba

    def _request_render(self, preserve_scroll: bool = False) -> None:
        self._resize_timer = None
        if self._closed:
            return
        if not self._paths:
            self.page_lbl.configure(text="0 / 0")
            self.name_lbl.configure(text="")
            self.prev_btn.configure(state="disabled")
            self.next_btn.configure(state="disabled")
            self._show_overlay("No valid image files available to preview.")
            return

        path = self._paths[self._idx]
        self.page_lbl.configure(text=f"{self._idx + 1} / {len(self._paths)}")
        self.name_lbl.configure(text=os.path.basename(path))
        self.prev_btn.configure(state="normal" if self._idx > 0 else "disabled")
        self.next_btn.configure(state="normal" if self._idx < len(self._paths) - 1 else "disabled")

        self._render_gen_id += 1
        gen_id = self._render_gen_id
        self._pending_scroll = self._capture_scroll_center() if preserve_scroll else None
        cw = max(self.canvas.winfo_width() - 48, 320)
        ch = max(self.canvas.winfo_height() - 48, 320)
        fit_mode = self._fit_mode
        zoom_snap = self._zoom
        idx = self._idx

        def _worker() -> None:
            try:
                with self._img_lock:
                    if self._closed or gen_id != self._render_gen_id:
                        return
                    src = self._load_cached_source(idx)
                    iw, ih = src.size
                    if fit_mode:
                        scale = min(cw / max(iw, 1), ch / max(ih, 1))
                        scale = max(0.1, min(scale, 3.0))
                    else:
                        scale = zoom_snap
                    rw, rh = _clamp_dimensions(int(round(iw * scale)), int(round(ih * scale)))
                    resized = src.resize((rw, rh), Image.Resampling.LANCZOS)
            except Exception as exc:
                logger.warning("Failed to render image preview: %s", exc)
                with contextlib.suppress(tk.TclError):
                    self.after(
                        0,
                        lambda: self._show_overlay("Could not preview image (corrupt or unsupported).", is_error=True),
                    )
                return

            if self._closed or gen_id != self._render_gen_id:
                resized.close()
                return

            zoom_pct = int(round(scale * 100))

            def _apply() -> None:
                self._zoom = scale
                self._apply_rendered_pil(resized, zoom_pct, gen_id)

            try:
                self.after(0, _apply)
            except tk.TclError:
                resized.close()

        threading.Thread(target=_worker, daemon=True).start()

    def _cleanup_resources(self) -> None:
        with self._img_lock:
            if self._cached_pil is not None:
                with contextlib.suppress(Exception):
                    self._cached_pil.close()
                self._cached_pil = None
                self._cached_idx = -1
