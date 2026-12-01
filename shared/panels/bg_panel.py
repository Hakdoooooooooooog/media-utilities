from collections.abc import Callable
import os
import tkinter as tk
from tkinter import filedialog
import customtkinter as ctk
from PIL import Image, ImageDraw, ImageOps

from builders.bg_remove.remover import BG_MODELS, build_bg_output_path
from shared.quick_io import IMAGE_EXTS, copy_image_to_clipboard, grab_clipboard_files
from shared.validators import dedupe_and_filter_files, sanitize_output_dir_path, sanitize_output_file_path, validate_writable_dir
from shared.ui_styles import (
    BORDER_SUBTLE,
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

THUMB_SIZE = (88, 88)


def _make_checkerboard(width: int, height: int, tile: int = 12) -> Image.Image:
    bg = Image.new("RGBA", (width, height), (30, 35, 44, 255))
    draw = ImageDraw.Draw(bg)
    for y in range(0, height, tile):
        for x in range(0, width, tile):
            if ((x // tile) + (y // tile)) % 2 == 1:
                draw.rectangle([x, y, x + tile - 1, y + tile - 1], fill=(46, 53, 66, 255))
    return bg


class RemoveBgPanel(ctk.CTkFrame):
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
        self._in_thumb: ctk.CTkImage | None = None
        self._out_thumb: ctk.CTkImage | None = None
        self._last_result_path: str | None = None
        self.queued_files: list[str] = []

        self.input_var = tk.StringVar()
        self.output_var = tk.StringVar()
        self.model_var = tk.StringVar(value="u2netp")
        self.color_var = tk.StringVar(value="Transparent")
        self.matting_var = tk.BooleanVar(value=False)
        self.force_var = tk.BooleanVar(value=False)
        self.auto_copy_var = tk.BooleanVar(value=False)

        self._build()
        self._bind_traces()

    def _make_thumb(self, image_path: str, checkerboard: bool = False) -> ctk.CTkImage | None:
        w, h = THUMB_SIZE
        try:
            with Image.open(image_path) as im:
                oriented = ImageOps.exif_transpose(im)
                rgba = oriented.convert("RGBA")
                scale = min((w * 2) / max(rgba.width, 1), (h * 2) / max(rgba.height, 1))
                rw = max(1, int(round(rgba.width * scale)))
                rh = max(1, int(round(rgba.height * scale)))
                resized = rgba.resize((rw, rh), Image.Resampling.LANCZOS)
                canvas = _make_checkerboard(w * 2, h * 2) if checkerboard else Image.new("RGBA", (w * 2, h * 2), (13, 17, 23, 255))
                canvas.paste(resized, ((w * 2 - rw) // 2, (h * 2 - rh) // 2), resized)
                oriented.close()
                rgba.close()
                resized.close()
                return ctk.CTkImage(light_image=canvas, dark_image=canvas, size=(w, h))
        except Exception:
            return None

    def _build(self):
        # 1. Image Input & Side-by-Side Preview Card
        files_card = make_card(self, pady=(0, 10))

        in_hdr = ctk.CTkFrame(files_card, fg_color="transparent")
        in_hdr.pack(fill="x", padx=14, pady=(12, 4))
        in_lbl = ctk.CTkLabel(in_hdr, text="Source Image", font=FONT_SECTION, text_color=TEXT_PRIMARY, anchor="w")
        in_lbl.pack(side="left")
        ctk.CTkLabel(in_hdr, text="drop image(s) or Ctrl+V screenshot", font=FONT_MICRO, text_color=TEXT_MUTED).pack(
            side="left", padx=(8, 0)
        )

        self.clear_queue_btn = ctk.CTkButton(
            in_hdr, text="Clear Batch", width=80, command=self._clear_queue, **SMALL_BTN_STYLE
        )
        paste_btn = ctk.CTkButton(
            in_hdr, text="Paste", width=64, command=self.paste_from_clipboard, **SMALL_BTN_STYLE
        )
        paste_btn.pack(side="right")
        self._add_tooltip(paste_btn, "Load an image or file directly from the clipboard (Ctrl+V).")

        in_row = ctk.CTkFrame(files_card, fg_color="transparent")
        in_row.pack(fill="x", padx=14, pady=(0, 10))
        in_entry = ctk.CTkEntry(
            in_row, textvariable=self.input_var, placeholder_text="Select or drop PNG, JPG, or WebP...", **ENTRY_STYLE
        )
        in_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        browse_in = ctk.CTkButton(in_row, text="Browse", width=92, height=32, corner_radius=7, command=self._browse_input)
        browse_in.pack(side="right")
        self._add_tooltip([in_lbl, in_entry, browse_in], "Image file(s) for background removal.")

        # Side-by-side Input -> Output preview box
        prev_box = ctk.CTkFrame(files_card, fg_color=INPUT_BG, border_width=1, border_color=BORDER_SUBTLE, corner_radius=8)
        prev_box.pack(fill="x", padx=14, pady=(0, 10))

        prev_row = ctk.CTkFrame(prev_box, fg_color="transparent")
        prev_row.pack(fill="x", padx=10, pady=10)

        self.in_preview_lbl = ctk.CTkLabel(
            prev_row, text="Input", width=THUMB_SIZE[0], height=THUMB_SIZE[1],
            fg_color="#161b22", text_color=TEXT_MUTED, font=FONT_MICRO, corner_radius=6,
        )
        self.in_preview_lbl.pack(side="left")

        ctk.CTkLabel(prev_row, text="→", font=FONT_SECTION, text_color=TEXT_MUTED, width=26).pack(side="left")

        self.out_preview_lbl = ctk.CTkLabel(
            prev_row, text="Output", width=THUMB_SIZE[0], height=THUMB_SIZE[1],
            fg_color="#161b22", text_color=TEXT_MUTED, font=FONT_MICRO, corner_radius=6,
        )
        self.out_preview_lbl.pack(side="left", padx=(0, 14))

        info_col = ctk.CTkFrame(prev_row, fg_color="transparent")
        info_col.pack(side="left", fill="both", expand=True)

        self.info_label = ctk.CTkLabel(
            info_col, text="No image selected", font=FONT_SMALL, text_color=TEXT_MUTED,
            anchor="w", justify="left", wraplength=420,
        )
        self.info_label.pack(fill="x", anchor="w")

        self.copy_out_btn = ctk.CTkButton(
            info_col, text="Copy Result", width=110, state="disabled",
            command=self.copy_last_result, **SMALL_BTN_STYLE,
        )
        self.copy_out_btn.pack(anchor="w", pady=(8, 0))
        self._add_tooltip(self.copy_out_btn, "Copy the latest cutout image to your clipboard.")

        # Output row
        out_hdr = ctk.CTkFrame(files_card, fg_color="transparent")
        out_hdr.pack(fill="x", padx=14, pady=(0, 4))
        out_lbl = ctk.CTkLabel(out_hdr, text="Output", font=FONT_SECTION, text_color=TEXT_PRIMARY, anchor="w")
        out_lbl.pack(side="left")
        ctk.CTkLabel(
            out_hdr, text="defaults to bg_removed/<name>_nobg.png", font=FONT_MICRO, text_color=TEXT_MUTED
        ).pack(side="left", padx=(8, 0))

        out_row = ctk.CTkFrame(files_card, fg_color="transparent")
        out_row.pack(fill="x", padx=14, pady=(0, 14))
        self.output_entry = ctk.CTkEntry(
            out_row, textvariable=self.output_var, placeholder_text="Auto-generated output path...", **ENTRY_STYLE
        )
        self.output_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.output_entry.bind("<KeyRelease>", self._on_manual_output)
        browse_out = ctk.CTkButton(
            out_row, text="Save As", width=92, height=32, corner_radius=7,
            fg_color=SURFACE_ALT, hover_color="#28313e", border_width=1, border_color=BORDER_SUBTLE,
            command=self._browse_output,
        )
        browse_out.pack(side="right")

        # 2. Model & Cutout Options Card
        opts_card = make_card(self, pady=(0, 4))
        grid = ctk.CTkFrame(opts_card, fg_color="transparent")
        grid.pack(fill="x", padx=10, pady=(10, 6))
        grid.columnconfigure((0, 1), weight=1)

        ctk.CTkLabel(grid, text="Model", font=FONT_SMALL, text_color=TEXT_SECONDARY).grid(row=0, column=0, padx=6, pady=(0, 3), sticky="w")
        ctk.CTkOptionMenu(
            grid, values=BG_MODELS, variable=self.model_var, command=lambda _v: self._on_change(), **MENU_STYLE
        ).grid(row=1, column=0, padx=6, pady=(0, 4), sticky="ew")

        ctk.CTkLabel(grid, text="Backdrop", font=FONT_SMALL, text_color=TEXT_SECONDARY).grid(row=0, column=1, padx=6, pady=(0, 3), sticky="w")
        ctk.CTkOptionMenu(
            grid,
            values=["Transparent", "White", "Black", "Green"],
            variable=self.color_var,
            command=lambda _v: self._on_change(),
            **MENU_STYLE,
        ).grid(row=1, column=1, padx=6, pady=(0, 4), sticky="ew")

        toggles = ctk.CTkFrame(opts_card, fg_color="transparent")
        toggles.pack(fill="x", padx=16, pady=(4, 12))
        ctk.CTkCheckBox(toggles, text="Alpha Matting", variable=self.matting_var, command=self._on_change).pack(
            side="left", padx=(0, 18)
        )
        ctk.CTkCheckBox(toggles, text="Force Overwrite", variable=self.force_var, command=self._on_change).pack(
            side="left", padx=(0, 18)
        )
        ctk.CTkCheckBox(toggles, text="Auto-Copy Result", variable=self.auto_copy_var).pack(side="left")

    def paste_from_clipboard(self):
        files, note = grab_clipboard_files()
        if not files:
            self._log("Clipboard does not contain an image or image file.", "WARN")
            return
        self.load_files(files, log_selection=False)
        if note:
            self._log(note, "INFO")

    def copy_last_result(self):
        if not self._last_result_path:
            return
        ok, msg = copy_image_to_clipboard(self._last_result_path)
        self._log(msg, "OK" if ok else "WARN")

    def load_files(self, paths: list[str], log_selection: bool = True):
        valid, dupes, invalid = dedupe_and_filter_files(paths, (), IMAGE_EXTS)
        if dupes or invalid:
            self._log(f'Filtered image selection (skipped {dupes} duplicate(s), {invalid} unsupported/empty).', 'WARN')
        if not valid:
            return
        self._clear_output_preview()
        if len(valid) == 1:
            self._custom_output = False
            self.queued_files = []
            self.clear_queue_btn.pack_forget()
            self.input_var.set(valid[0])
            if not self._custom_output:
                self.output_var.set(self.default_output_for(valid[0]))
            self.set_input_preview(valid[0])
            if log_selection:
                self._log(f"Image: {os.path.basename(valid[0])}", "INFO")
        else:
            self.queued_files = valid
            self.clear_queue_btn.pack(side="right", padx=(0, 6))
            self._suppress = True
            try:
                self.input_var.set(f"{len(valid)} images queued ({os.path.basename(valid[0])}, ...)")
                if not self._custom_output:
                    self.output_var.set(os.path.abspath(self.last_dir or self.default_dir))
            finally:
                self._suppress = False
            self.set_input_preview(valid[0], note=f"Batch queue: {len(valid)} images")
            if log_selection:
                self._log(f"Queued {len(valid)} images for background removal.", "INFO")

    def _clear_queue(self):
        self.queued_files = []
        self.clear_queue_btn.pack_forget()
        self.input_var.set("")
        if not self._custom_output:
            self.output_var.set("")
        self.set_input_preview(None)
        self._clear_output_preview()

    def _clear_output_preview(self):
        self._out_thumb = None
        self._last_result_path = None
        self.out_preview_lbl.configure(image=None, text="Output")
        self.copy_out_btn.configure(state="disabled")

    def set_input_preview(self, image_path: str | None, note: str | None = None):
        if not image_path or not os.path.isfile(image_path):
            self._in_thumb = None
            self.in_preview_lbl.configure(image=None, text="Input")
            self.info_label.configure(text=note or "No image selected", text_color=TEXT_MUTED)
            return

        self._in_thumb = self._make_thumb(image_path, checkerboard=False)
        if self._in_thumb is not None:
            self.in_preview_lbl.configure(image=self._in_thumb, text="")
        else:
            self.in_preview_lbl.configure(image=None, text="Input")

        try:
            with Image.open(image_path) as im:
                w, h = im.size
            kb = os.path.getsize(image_path) / 1024
            base = f"{os.path.basename(image_path)}  •  {w}x{h}  •  {kb:.1f} KB"
            self.info_label.configure(text=f"{note}\n{base}" if note else base, text_color=TEXT_SECONDARY)
        except Exception:
            self.info_label.configure(text=note or os.path.basename(image_path), text_color=TEXT_SECONDARY)

    def set_preview(self, image_path: str | None, note: str | None = None):
        if not image_path or not os.path.isfile(image_path):
            self._clear_output_preview()
            return

        self._last_result_path = os.path.abspath(image_path)
        self.copy_out_btn.configure(state="normal")
        self._out_thumb = self._make_thumb(image_path, checkerboard=True)
        if self._out_thumb is not None:
            self.out_preview_lbl.configure(image=self._out_thumb, text="")
        else:
            self.out_preview_lbl.configure(image=None, text="Output")

        try:
            with Image.open(image_path) as im:
                w, h = im.size
            kb = os.path.getsize(image_path) / 1024
            base_info = f"{os.path.basename(image_path)}  •  {w}x{h}  •  {kb:.1f} KB"
            text = f"{note}\n{base_info}" if note else base_info
            self.info_label.configure(text=text, text_color="#56d364")
        except Exception:
            self.info_label.configure(text=note or os.path.basename(image_path), text_color="#56d364")

        if self.auto_copy_var.get():
            self.copy_last_result()

    def _bind_traces(self):
        for v in (self.model_var, self.color_var, self.matting_var, self.force_var):
            v.trace_add("write", lambda *_a: None if self._suppress else self._on_change())
        self.input_var.trace_add("write", lambda *_a: self._on_input_changed())

    def apply_norm(self, norm: dict):
        self._suppress = True
        try:
            self.model_var.set(norm["bg_model"] if norm["bg_model"] in BG_MODELS else "u2netp")
            self.matting_var.set(norm["bg_alpha_matting"])
            valid_c = ["Transparent", "White", "Black", "Green"]
            self.color_var.set(norm["bg_color"] if norm["bg_color"] in valid_c else "Transparent")
            self.force_var.set(norm["bg_force"])
            self.last_dir = norm["bg_output_dir"]
            in_path = self.input_var.get().strip()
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
            "bg_output_dir": out_dir,
        }

    def default_output_for(self, input_path: str) -> str:
        return build_bg_output_path(
            os.path.abspath(input_path), None, os.path.abspath(self.last_dir or self.default_dir)
        )

    def _on_manual_output(self, _e=None):
        val = self.output_var.get().strip()
        self._custom_output = bool(val)
        if val:
            candidate = os.path.abspath(val) if os.path.isdir(val) else os.path.dirname(os.path.abspath(val))
            if candidate and os.path.isdir(candidate) and os.path.normcase(candidate) != os.path.normcase(self.last_dir or ""):
                self.last_dir = candidate
                self._on_change()

    def _on_input_changed(self):
        if self._suppress:
            return
        self.queued_files = []
        self.clear_queue_btn.pack_forget()
        raw = self.input_var.get().strip().strip('"')
        if raw and os.path.isfile(raw):
            if not self._custom_output:
                self.output_var.set(self.default_output_for(raw))
            self.set_input_preview(raw)
        elif not raw:
            self.set_input_preview(None)
            self._clear_output_preview()

    def _browse_input(self):
        paths = filedialog.askopenfilenames(
            title="Select Image(s)",
            filetypes=[("Image files", "*.png *.jpg *.jpeg *.webp *.bmp *.tiff"), ("All files", "*.*")],
        )
        if paths:
            self.load_files(list(paths), log_selection=True)

    def _browse_output(self):
        if self.queued_files:
            folder = filedialog.askdirectory(title="Select Output Folder", initialdir=self.last_dir)
            if folder:
                self.output_var.set(folder)
                self.last_dir = os.path.abspath(folder)
                self._custom_output = True
                self._on_immediate_save()
                self._log(f"Batch output folder: {folder}", "INFO")
            return

        cur = self.output_var.get().strip()
        in_p = self.input_var.get().strip()
        if cur:
            init_dir, init_file = os.path.dirname(cur) or self.last_dir, os.path.basename(cur)
        elif in_p:
            sug = self.default_output_for(in_p)
            init_dir, init_file = os.path.dirname(sug), os.path.basename(sug)
        else:
            init_dir, init_file = self.last_dir, "output_nobg.png"

        os.makedirs(init_dir, exist_ok=True)
        path = filedialog.asksaveasfilename(
            title="Save Image As",
            initialdir=init_dir,
            initialfile=init_file,
            defaultextension=".png",
            filetypes=[("PNG files", "*.png"), ("WebP files", "*.webp"), ("All files", "*.*")],
        )
        if path:
            self.output_var.set(path)
            self.last_dir = os.path.dirname(os.path.abspath(path))
            self._custom_output = True
            self._on_immediate_save()
            self._log(f"Output: {path}", "INFO")

    def get_job_params(self) -> tuple[list[str], str | None, str, bool, str | None, bool] | None:
        from tkinter import messagebox

        if self.queued_files:
            inputs = [p for p in self.queued_files if os.path.isfile(p)]
        else:
            in_p = self.input_var.get().strip().strip('"')
            inputs = [in_p] if (in_p and os.path.isfile(in_p)) else []

        if not inputs:
            messagebox.showerror("Invalid Input", "Select or paste one or more valid image files.")
            return None

        try:
            if len(inputs) > 1:
                out_p = sanitize_output_dir_path(self.output_var.get())
            else:
                out_p = sanitize_output_file_path(self.output_var.get(), ".png", inputs)
        except ValueError as err:
            messagebox.showerror("Invalid Output Path", str(err))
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
            messagebox.showerror("Invalid Output Folder", str(err))
            return None

        color = self.color_var.get()
        bg_color = None if color == "Transparent" else color
        return (
            inputs,
            out_p,
            self.model_var.get(),
            bool(self.matting_var.get()),
            bg_color,
            bool(self.force_var.get()),
        )
