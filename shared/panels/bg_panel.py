from __future__ import annotations

import contextlib
import os
import threading
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from tkinter import filedialog

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageOps

from builders.bg_remove.remover import build_bg_output_path
from shared.constants import BG_BACKDROP_OPTIONS, BG_MODELS, IMAGE_EXTS
from shared.dialogs import show_error
from shared.panels.base_panel import BaseToolPanel, BatchQueueList
from shared.quick_io import copy_image_to_clipboard, grab_clipboard_files
from shared.ui_styles import (
    BORDER_SUBTLE,
    BTN_HOVER,
    DONE_TEXT,
    ENTRY_STYLE,
    FONT_MICRO,
    FONT_SECTION,
    FONT_SMALL,
    INPUT_BG,
    MENU_STYLE,
    SMALL_BTN_STYLE,
    SURFACE_ALT,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    make_card,
)
from shared.validators import (
    clean_path,
    dedupe_and_filter_files,
    sanitize_output_dir_path,
    sanitize_output_file_path,
    validate_writable_dir,
)

THUMB_SIZE = (88, 88)
_CHECKERBOARD_TEMPLATE: Image.Image | None = None


@dataclass(frozen=True)
class BgJobSpec:
    inputs: list[str]
    output_path: str | None
    output_dir: str
    model: str
    alpha_matting: bool
    bg_color: str | None
    force: bool


def _get_checkerboard_template(width: int, height: int, tile: int = 12) -> Image.Image:
    global _CHECKERBOARD_TEMPLATE
    if _CHECKERBOARD_TEMPLATE is not None and _CHECKERBOARD_TEMPLATE.size == (width, height):
        return _CHECKERBOARD_TEMPLATE.copy()
    bg = Image.new("RGBA", (width, height), (30, 35, 44, 255))
    draw = ImageDraw.Draw(bg)
    for y in range(0, height, tile):
        for x in range(0, width, tile):
            if ((x // tile) + (y // tile)) % 2 == 1:
                draw.rectangle([x, y, x + tile - 1, y + tile - 1], fill=(46, 53, 66, 255))
    _CHECKERBOARD_TEMPLATE = bg
    return bg.copy()


class RemoveBgPanel(BaseToolPanel):
    def __init__(
        self,
        parent,
        default_dir: str,
        on_change: Callable[[], None],
        on_immediate_save: Callable[[], None],
        log: Callable[[str, str], None],
        add_tooltip: Callable,
    ):
        super().__init__(parent, default_dir, on_change, on_immediate_save, log, add_tooltip)

        self._in_thumb: ctk.CTkImage | None = None
        self._out_thumb: ctk.CTkImage | None = None
        self._in_thumb_gen = 0
        self._out_thumb_gen = 0
        self._last_result_path: str | None = None
        self.queued_files: list[str] = []
        self._lockable_widgets: list = []

        self.input_var = tk.StringVar()
        self.model_var = tk.StringVar(value="u2netp")
        self.color_var = tk.StringVar(value="Transparent")
        self.matting_var = tk.BooleanVar(value=False)
        self.force_var = tk.BooleanVar(value=False)
        self.auto_copy_var = tk.BooleanVar(value=False)

        self._build()
        self._bind_traces()

    def _output_hint_text(self) -> str:
        return f"defaults to {self._folder_leaf_name()}/<name>_nobg.png"

    @staticmethod
    def _render_thumb_and_meta(
        image_path: str, checkerboard: bool
    ) -> tuple[Image.Image | None, int, int, float]:
        w, h = THUMB_SIZE
        kb = os.path.getsize(image_path) / 1024
        with Image.open(image_path) as im:
            oriented = ImageOps.exif_transpose(im)
            rgba = oriented.convert("RGBA")
            try:
                orig_w, orig_h = rgba.size
                scale = min((w * 2) / max(orig_w, 1), (h * 2) / max(orig_h, 1))
                rw = max(1, int(round(orig_w * scale)))
                rh = max(1, int(round(orig_h * scale)))
                resized = rgba.resize((rw, rh), Image.Resampling.LANCZOS)
                try:
                    canvas = (
                        _get_checkerboard_template(w * 2, h * 2)
                        if checkerboard
                        else Image.new("RGBA", (w * 2, h * 2), (13, 17, 23, 255))
                    )
                    canvas.paste(resized, ((w * 2 - rw) // 2, (h * 2 - rh) // 2), resized)
                finally:
                    resized.close()
            finally:
                rgba.close()
                if oriented is not im:
                    oriented.close()
        return canvas, orig_w, orig_h, kb

    def _build(self) -> None:
        files_card = make_card(self, pady=(0, 10))

        in_hdr = ctk.CTkFrame(files_card, fg_color="transparent")
        in_hdr.pack(fill="x", padx=14, pady=(12, 4))
        in_lbl = ctk.CTkLabel(in_hdr, text="Source Image", font=FONT_SECTION, text_color=TEXT_PRIMARY, anchor="w")
        in_lbl.pack(side="left")
        ctk.CTkLabel(
            in_hdr, text="drop image(s) or Ctrl+V screenshot", font=FONT_MICRO, text_color=TEXT_MUTED
        ).pack(side="left", padx=(8, 0))

        self.paste_btn = ctk.CTkButton(
            in_hdr, text="Paste", width=64, command=self.paste_from_clipboard, **SMALL_BTN_STYLE
        )
        self.paste_btn.pack(side="right")
        self._add_tooltip(self.paste_btn, "Load an image or file directly from the clipboard (Ctrl+V).")

        self.in_row = ctk.CTkFrame(files_card, fg_color="transparent")
        self.in_row.pack(fill="x", padx=14, pady=(0, 10))
        self.in_entry = ctk.CTkEntry(
            self.in_row, textvariable=self.input_var, placeholder_text="Select or drop PNG, JPG, or WebP...", **ENTRY_STYLE
        )
        self.in_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.browse_in_btn = ctk.CTkButton(
            self.in_row, text="Browse", width=92, height=32, corner_radius=7, command=self._browse_input
        )
        self.browse_in_btn.pack(side="right")
        self._add_tooltip([in_lbl, self.in_entry, self.browse_in_btn], "Image file(s) for background removal.")

        self.batch_queue = BatchQueueList(
            files_card,
            on_add=self._browse_add_more,
            on_remove=self._remove_queued_at,
            on_clear=self._clear_queue,
            add_tooltip=self._add_tooltip,
        )

        self.prev_box = ctk.CTkFrame(
            files_card, fg_color=INPUT_BG, border_width=1, border_color=BORDER_SUBTLE, corner_radius=8
        )
        self.prev_box.pack(fill="x", padx=14, pady=(0, 10))

        prev_row = ctk.CTkFrame(self.prev_box, fg_color="transparent")
        prev_row.pack(fill="x", padx=10, pady=10)

        self.in_preview_lbl = ctk.CTkLabel(
            prev_row,
            text="Input",
            width=THUMB_SIZE[0],
            height=THUMB_SIZE[1],
            fg_color="#161b22",
            text_color=TEXT_MUTED,
            font=FONT_MICRO,
            corner_radius=6,
        )
        self.in_preview_lbl.pack(side="left")

        ctk.CTkLabel(prev_row, text="→", font=FONT_SECTION, text_color=TEXT_MUTED, width=26).pack(side="left")

        self.out_preview_lbl = ctk.CTkLabel(
            prev_row,
            text="Output",
            width=THUMB_SIZE[0],
            height=THUMB_SIZE[1],
            fg_color="#161b22",
            text_color=TEXT_MUTED,
            font=FONT_MICRO,
            corner_radius=6,
        )
        self.out_preview_lbl.pack(side="left", padx=(0, 14))

        info_col = ctk.CTkFrame(prev_row, fg_color="transparent")
        info_col.pack(side="left", fill="both", expand=True)

        self.info_label = ctk.CTkLabel(
            info_col,
            text="No image selected",
            font=FONT_SMALL,
            text_color=TEXT_MUTED,
            anchor="w",
            justify="left",
            wraplength=420,
        )
        self.info_label.pack(fill="x", anchor="w")
        prev_row.bind("<Configure>", lambda e: self.info_label.configure(wraplength=max(180, e.width - 230)), add="+")

        self.copy_out_btn = ctk.CTkButton(
            info_col,
            text="Copy Result",
            width=110,
            state="disabled",
            command=self.copy_last_result,
            **SMALL_BTN_STYLE,
        )
        self.copy_out_btn.pack(anchor="w", pady=(8, 0))
        self._add_tooltip(self.copy_out_btn, "Copy the latest cutout image to your clipboard.")

        out_hdr = ctk.CTkFrame(files_card, fg_color="transparent")
        out_hdr.pack(fill="x", padx=14, pady=(0, 4))
        out_lbl = ctk.CTkLabel(out_hdr, text="Output", font=FONT_SECTION, text_color=TEXT_PRIMARY, anchor="w")
        out_lbl.pack(side="left")
        self.output_hint_label = ctk.CTkLabel(
            out_hdr, text=self._output_hint_text(), font=FONT_MICRO, text_color=TEXT_MUTED
        )
        self.output_hint_label.pack(side="left", padx=(8, 0))

        out_row = ctk.CTkFrame(files_card, fg_color="transparent")
        out_row.pack(fill="x", padx=14, pady=(0, 14))
        self.output_entry = ctk.CTkEntry(
            out_row, textvariable=self.output_var, placeholder_text="Auto-generated output path...", **ENTRY_STYLE
        )
        self.output_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.output_entry.bind("<KeyRelease>", self._on_manual_output)
        self.browse_out_btn = ctk.CTkButton(
            out_row,
            text="Save As",
            width=92,
            height=32,
            corner_radius=7,
            fg_color=SURFACE_ALT,
            hover_color=BTN_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            command=self._browse_output,
        )
        self.browse_out_btn.pack(side="right")

        opts_card = make_card(self, pady=(0, 4))
        grid = ctk.CTkFrame(opts_card, fg_color="transparent")
        grid.pack(fill="x", padx=10, pady=(10, 6))
        grid.columnconfigure((0, 1), weight=1)

        mdl_lbl = ctk.CTkLabel(grid, text="Model", font=FONT_SMALL, text_color=TEXT_SECONDARY)
        mdl_lbl.grid(row=0, column=0, padx=6, pady=(0, 3), sticky="w")
        mdl_menu = ctk.CTkOptionMenu(grid, values=BG_MODELS, variable=self.model_var, **MENU_STYLE)
        mdl_menu.grid(row=1, column=0, padx=6, pady=(0, 4), sticky="ew")
        self._add_tooltip(
            [mdl_lbl, mdl_menu],
            (
                "u2netp: fastest (~4 MB). u2net: balanced (~176 MB). "
                "isnet-general-use: crisp edges (~179 MB). "
                "birefnet-general-lite: highest accuracy on fur & low-contrast backgrounds (~214 MB)."
            ),
        )

        col_lbl = ctk.CTkLabel(grid, text="Backdrop", font=FONT_SMALL, text_color=TEXT_SECONDARY)
        col_lbl.grid(row=0, column=1, padx=6, pady=(0, 3), sticky="w")
        col_menu = ctk.CTkOptionMenu(
            grid, values=list(BG_BACKDROP_OPTIONS), variable=self.color_var, **MENU_STYLE
        )
        col_menu.grid(row=1, column=1, padx=6, pady=(0, 4), sticky="ew")
        self._add_tooltip([col_lbl, col_menu], "Transparent PNG/WebP or solid color background fill.")

        toggles = ctk.CTkFrame(opts_card, fg_color="transparent")
        toggles.pack(fill="x", padx=16, pady=(4, 12))
        matting_chk = ctk.CTkCheckBox(toggles, text="Alpha Matting", variable=self.matting_var)
        matting_chk.pack(side="left", padx=(0, 18))
        self._add_tooltip(matting_chk, "Refines hair/fur edges via rembg (slower first-run JIT warmup).")

        force_chk = ctk.CTkCheckBox(toggles, text="Force Overwrite", variable=self.force_var)
        force_chk.pack(side="left", padx=(0, 18))
        self._add_tooltip(force_chk, "Replace output image if it already exists.")

        autocopy_chk = ctk.CTkCheckBox(toggles, text="Auto-Copy Result", variable=self.auto_copy_var)
        autocopy_chk.pack(side="left")
        self._add_tooltip(autocopy_chk, "Automatically copy completed cutout to clipboard.")

        self._lockable_widgets = [
            self.paste_btn,
            self.in_entry,
            self.browse_in_btn,
            self.output_entry,
            self.browse_out_btn,
            mdl_menu,
            col_menu,
            matting_chk,
            force_chk,
            autocopy_chk,
        ]

    def set_controls_enabled(self, enabled: bool) -> None:
        super().set_controls_enabled(enabled)
        state = "normal" if enabled else "disabled"
        for w in self._lockable_widgets:
            with contextlib.suppress(tk.TclError):
                w.configure(state=state)
        self.batch_queue.set_enabled(enabled)

    def paste_from_clipboard(self) -> None:
        files, note = grab_clipboard_files()
        if not files:
            self._log("Clipboard does not contain an image or image file.", "WARN")
            return
        self.load_files(files, log_selection=False, append=False)
        if note:
            self._log(note, "INFO")

    def copy_last_result(self) -> None:
        target = self._last_result_path
        if not target or not os.path.isfile(target):
            return
        self.copy_out_btn.configure(state="disabled", text="Copying...")

        def _worker() -> None:
            ok, msg = copy_image_to_clipboard(target)

            def _done() -> None:
                if not self.winfo_exists():
                    return
                self.copy_out_btn.configure(state="normal", text="Copy Result")
                self._log(msg, "OK" if ok else "WARN")

            with contextlib.suppress(tk.TclError, RuntimeError):
                self.after(0, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _show_single_input_mode(self) -> None:
        self.batch_queue.pack_forget()
        if not self.in_row.winfo_ismapped():
            self.in_row.pack(fill="x", padx=14, pady=(0, 10), before=self.prev_box)

    def _show_batch_mode(self) -> None:
        self.in_row.pack_forget()
        if not self.batch_queue.winfo_ismapped():
            self.batch_queue.pack(fill="x", padx=14, pady=(0, 10), before=self.prev_box)

    def load_files(self, paths: list[str], log_selection: bool = True, append: bool = False) -> None:
        existing = self.queued_files if append else ()
        valid, dupes, invalid = dedupe_and_filter_files(paths, existing, IMAGE_EXTS)
        if dupes or invalid:
            self._log(
                f"Filtered image selection (skipped {dupes} duplicate(s), {invalid} unsupported/empty).",
                "WARN",
            )
        if not valid:
            return

        if append and self.queued_files:
            combined = self.queued_files + valid
        elif append and not self.queued_files:
            cur_single = clean_path(self.input_var.get())
            if cur_single and os.path.isfile(cur_single):
                extra, _, _ = dedupe_and_filter_files(valid, [cur_single], IMAGE_EXTS)
                combined = [os.path.abspath(cur_single), *extra]
            else:
                combined = valid
        else:
            combined = valid

        self._clear_output_preview()
        if len(combined) == 1:
            self._custom_output = False
            self.queued_files = []
            self._show_single_input_mode()
            self._suppress = True
            try:
                self.input_var.set(combined[0])
                self.output_var.set(self.default_output_for(combined[0]))
            finally:
                self._suppress = False
            self.set_input_preview(combined[0])
            if log_selection:
                self._log(f"Image: {os.path.basename(combined[0])}", "INFO")
            return

        self.queued_files = combined
        self._show_batch_mode()
        self.batch_queue.set_items(combined)
        self._suppress = True
        try:
            self.input_var.set("")
            if not self._custom_output:
                self.output_var.set(os.path.abspath(self.last_dir or self.default_dir))
        finally:
            self._suppress = False
        self.set_input_preview(combined[0], note=f"Batch queue: {len(combined)} images")
        if log_selection:
            self._log(f"Queued {len(combined)} images for background removal.", "INFO")

    def _remove_queued_at(self, idx: int) -> None:
        if not (0 <= idx < len(self.queued_files)):
            return
        removed = self.queued_files.pop(idx)
        self._log(f"Removed '{os.path.basename(removed)}' from batch.", "INFO")
        if not self.queued_files:
            self._clear_queue()
        elif len(self.queued_files) == 1:
            self.load_files([self.queued_files[0]], log_selection=False, append=False)
        else:
            self.batch_queue.set_items(self.queued_files, select_idx=min(idx, len(self.queued_files) - 1))
            self.set_input_preview(self.queued_files[0], note=f"Batch queue: {len(self.queued_files)} images")

    def _clear_queue(self) -> None:
        self.queued_files = []
        self._show_single_input_mode()
        self.input_var.set("")
        if not self._custom_output:
            self.output_var.set("")
        self.set_input_preview(None)
        self._clear_output_preview()

    @staticmethod
    def _clear_label_image(label: ctk.CTkLabel, text: str) -> None:
        # CTkLabel._update_image() leaves the prior Tcl photoimage bound when image=None.
        with contextlib.suppress(tk.TclError):
            label._label.configure(image="")
        label.configure(image=None, text=text)

    def _clear_output_preview(self) -> None:
        self._out_thumb_gen += 1
        self._last_result_path = None
        self._clear_label_image(self.out_preview_lbl, "Output")
        self._out_thumb = None
        self.copy_out_btn.configure(state="disabled")

    def _load_preview_async(
        self,
        image_path: str,
        *,
        checkerboard: bool,
        is_output: bool,
        note: str | None,
    ) -> None:
        if is_output:
            self._out_thumb_gen += 1
            gen_id = self._out_thumb_gen
        else:
            self._in_thumb_gen += 1
            gen_id = self._in_thumb_gen

        abs_path = os.path.abspath(image_path)

        def _worker() -> None:
            canvas: Image.Image | None = None
            w = h = 0
            kb = 0.0
            try:
                canvas, w, h, kb = self._render_thumb_and_meta(abs_path, checkerboard)
            except Exception:
                canvas = None

            def _apply() -> None:
                cur_gen = self._out_thumb_gen if is_output else self._in_thumb_gen
                if not self.winfo_exists() or gen_id != cur_gen:
                    if canvas is not None:
                        canvas.close()
                    return
                if canvas is not None:
                    ctk_img = ctk.CTkImage(light_image=canvas, dark_image=canvas, size=THUMB_SIZE)
                    target_lbl = self.out_preview_lbl if is_output else self.in_preview_lbl
                    target_lbl.configure(image=ctk_img)
                    target_lbl.configure(text="")
                    if is_output:
                        self._out_thumb = ctk_img
                    else:
                        self._in_thumb = ctk_img
                else:
                    if is_output:
                        self._clear_label_image(self.out_preview_lbl, "Output")
                        self._out_thumb = None
                    else:
                        self._clear_label_image(self.in_preview_lbl, "Input")
                        self._in_thumb = None

                color = DONE_TEXT if is_output else TEXT_SECONDARY
                if w > 0:
                    base = f"{os.path.basename(abs_path)}  •  {w}x{h}  •  {kb:.1f} KB"
                    self.info_label.configure(text=f"{note}\n{base}" if note else base, text_color=color)
                else:
                    self.info_label.configure(text=note or os.path.basename(abs_path), text_color=color)

            try:
                self.after(0, _apply)
            except (tk.TclError, RuntimeError):
                if canvas is not None:
                    canvas.close()

        threading.Thread(target=_worker, daemon=True).start()

    def set_input_preview(self, image_path: str | None, note: str | None = None) -> None:
        if not image_path or not os.path.isfile(image_path):
            self._in_thumb_gen += 1
            self._clear_label_image(self.in_preview_lbl, "Input")
            self._in_thumb = None
            self.info_label.configure(text=note or "No image selected", text_color=TEXT_MUTED)
            return

        self.info_label.configure(text=note or os.path.basename(image_path), text_color=TEXT_SECONDARY)
        self._load_preview_async(image_path, checkerboard=False, is_output=False, note=note)

    def set_preview(self, image_path: str | None, note: str | None = None) -> None:
        if not image_path or not os.path.isfile(image_path):
            self._clear_output_preview()
            return

        self._last_result_path = os.path.abspath(image_path)
        self.copy_out_btn.configure(state="normal")
        self._load_preview_async(image_path, checkerboard=True, is_output=True, note=note)
        if self.auto_copy_var.get():
            self.copy_last_result()

    def _bind_traces(self) -> None:
        for v in (self.model_var, self.color_var, self.matting_var, self.force_var, self.auto_copy_var):
            v.trace_add("write", lambda *_a: None if self._suppress else self._on_change())
        self.input_var.trace_add("write", lambda *_a: self._on_input_changed())

    def apply_norm(self, norm: dict) -> None:
        self._suppress = True
        try:
            self.model_var.set(norm["bg_model"] if norm["bg_model"] in BG_MODELS else "u2netp")
            self.matting_var.set(norm["bg_alpha_matting"])
            self.color_var.set(norm["bg_color"] if norm["bg_color"] in BG_BACKDROP_OPTIONS else "Transparent")
            self.force_var.set(norm["bg_force"])
            self.auto_copy_var.set(norm.get("bg_auto_copy", False))
            self.last_dir = norm["bg_output_dir"]
            self.output_hint_label.configure(text=self._output_hint_text())
            in_path = clean_path(self.input_var.get())
            if in_path and not self.queued_files and not self._custom_output:
                self.output_var.set(self.default_output_for(in_path))
        finally:
            self._suppress = False

    def collect_dict(self) -> dict:
        out_dir = os.path.abspath(self.last_dir or self.default_dir)
        return {
            "bg_model": self.model_var.get(),
            "bg_alpha_matting": bool(self.matting_var.get()),
            "bg_color": self.color_var.get(),
            "bg_force": bool(self.force_var.get()),
            "bg_auto_copy": bool(self.auto_copy_var.get()),
            "bg_output_dir": out_dir,
        }

    def default_output_for(self, input_path: str) -> str:
        return build_bg_output_path(
            os.path.abspath(input_path), None, os.path.abspath(self.last_dir or self.default_dir)
        )

    def _on_manual_output(self, _e=None) -> None:
        super()._on_manual_output(_e)
        self.output_hint_label.configure(text=self._output_hint_text())

    def _on_input_changed(self) -> None:
        if self._suppress:
            return
        if self.queued_files:
            self.queued_files = []
            self._show_single_input_mode()
        raw = clean_path(self.input_var.get())
        if raw and os.path.isfile(raw):
            if not self._custom_output:
                self.output_var.set(self.default_output_for(raw))
            self.set_input_preview(raw)
        elif not raw:
            self.set_input_preview(None)
            self._clear_output_preview()

    def _browse_input(self) -> None:
        paths = filedialog.askopenfilenames(
            parent=self.winfo_toplevel(),
            title="Select Image(s)",
            filetypes=[("Image files", "*.png *.jpg *.jpeg *.webp *.bmp *.tiff *.tif"), ("All files", "*.*")],
        )
        if paths:
            self.load_files(list(paths), log_selection=True, append=False)

    def _browse_add_more(self) -> None:
        paths = filedialog.askopenfilenames(
            parent=self.winfo_toplevel(),
            title="Add Image(s) to Batch",
            filetypes=[("Image files", "*.png *.jpg *.jpeg *.webp *.bmp *.tiff *.tif"), ("All files", "*.*")],
        )
        if paths:
            self.load_files(list(paths), log_selection=True, append=True)

    def _browse_output(self) -> None:
        if self.queued_files:
            folder = self._choose_output_dir("Select Batch Output Folder")
            if folder:
                self.output_var.set(folder)
                self.last_dir = folder
                self._custom_output = True
                self.output_hint_label.configure(text=self._output_hint_text())
                self._on_immediate_save()
                self._log(f"Batch output folder: {folder}", "INFO")
            return

        cur = self.output_var.get().strip()
        in_p = clean_path(self.input_var.get())
        if cur:
            init_dir, init_file = os.path.dirname(cur) or self.last_dir, os.path.basename(cur)
        elif in_p:
            sug = self.default_output_for(in_p)
            init_dir, init_file = os.path.dirname(sug), os.path.basename(sug)
        else:
            init_dir, init_file = self.last_dir, "output_nobg.png"

        path = self._choose_save_file(
            title="Save Image As",
            initial_dir=init_dir,
            initial_file=init_file,
            default_extension=".png",
            filetypes=[
                ("PNG files", "*.png"),
                ("WebP files", "*.webp"),
                ("JPEG files", "*.jpg *.jpeg"),
                ("All files", "*.*"),
            ],
        )
        if path:
            self.output_var.set(path)
            self.last_dir = os.path.dirname(os.path.abspath(path))
            self._custom_output = True
            self.output_hint_label.configure(text=self._output_hint_text())
            self._on_immediate_save()
            self._log(f"Output: {path}", "INFO")

    def get_job_spec(self) -> BgJobSpec | None:
        parent = self.winfo_toplevel()
        if self.queued_files:
            inputs, _, _ = dedupe_and_filter_files(self.queued_files, (), IMAGE_EXTS)
        else:
            in_p = clean_path(self.input_var.get())
            inputs, _, _ = dedupe_and_filter_files([in_p] if in_p else [], (), IMAGE_EXTS)

        if not inputs:
            show_error(parent, "Invalid Input", "Select or paste one or more valid, non-empty image files.")
            return None

        try:
            if len(inputs) > 1:
                out_p = sanitize_output_dir_path(self.output_var.get())
            else:
                out_p = sanitize_output_file_path(
                    self.output_var.get(), ".png", inputs, allowed_exts=IMAGE_EXTS
                )
        except ValueError as err:
            show_error(parent, "Invalid Output Path", str(err))
            return None

        try:
            if len(inputs) > 1:
                chosen_dir = out_p if out_p else (self.last_dir or self.default_dir)
                self.last_dir = validate_writable_dir(chosen_dir)
                out_p = None
            else:
                chosen_dir = os.path.dirname(out_p) if out_p else (self.last_dir or self.default_dir)
                self.last_dir = validate_writable_dir(chosen_dir)
        except ValueError as err:
            show_error(parent, "Invalid Output Folder", str(err))
            return None

        color = self.color_var.get()
        bg_color = None if color == "Transparent" else color
        return BgJobSpec(
            inputs=inputs,
            output_path=out_p,
            output_dir=self.last_dir,
            model=self.model_var.get(),
            alpha_matting=bool(self.matting_var.get()),
            bg_color=bg_color,
            force=bool(self.force_var.get()),
        )

    def cancel_timers(self) -> None:
        self._in_thumb_gen += 1
        self._out_thumb_gen += 1
