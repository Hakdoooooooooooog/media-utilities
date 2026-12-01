from collections.abc import Callable
import os
import tkinter as tk
from tkinter import filedialog
import customtkinter as ctk
from PIL import Image, ImageOps

from builders.bg_remove.remover import BG_MODELS, build_bg_output_path
from shared.ui_styles import FONT_SECTION, FONT_SMALL, MENU_STYLE, make_card

THUMB_SIZE = (96, 96)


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
        self._thumb_img: ctk.CTkImage | None = None

        self.input_var = tk.StringVar()
        self.output_var = tk.StringVar()
        self.model_var = tk.StringVar(value="u2netp")
        self.color_var = tk.StringVar(value="Transparent")
        self.matting_var = tk.BooleanVar(value=False)
        self.force_var = tk.BooleanVar(value=False)

        self._build()
        self._bind_traces()

    def _make_thumb(self, image_path: str) -> ctk.CTkImage | None:
        w, h = THUMB_SIZE
        try:
            with Image.open(image_path) as im:
                oriented = ImageOps.exif_transpose(im)
                rgba = oriented.convert("RGBA")
                scale = min((w * 2) / max(rgba.width, 1), (h * 2) / max(rgba.height, 1))
                rw = max(1, int(round(rgba.width * scale)))
                rh = max(1, int(round(rgba.height * scale)))
                resized = rgba.resize((rw, rh), Image.Resampling.LANCZOS)
                canvas = Image.new("RGBA", (w * 2, h * 2), (16, 18, 21, 255))
                canvas.paste(resized, ((w * 2 - rw) // 2, (h * 2 - rh) // 2), resized)
                oriented.close()
                rgba.close()
                resized.close()
                return ctk.CTkImage(light_image=canvas, dark_image=canvas, size=(w, h))
        except Exception:
            return None

    def _build(self):
        files_card = make_card(self, padx=18, pady=(0, 8))

        in_lbl = ctk.CTkLabel(
            files_card, text="Input Image", font=FONT_SECTION, text_color="#d0d7e2", anchor="w"
        )
        in_lbl.pack(fill="x", padx=14, pady=(10, 4))

        in_row = ctk.CTkFrame(files_card, fg_color="transparent")
        in_row.pack(fill="x", padx=14)
        in_entry = ctk.CTkEntry(
            in_row,
            textvariable=self.input_var,
            placeholder_text="Select a PNG, JPG, or WebP image...",
            height=32,
            fg_color="#121417",
            border_color="#323944",
        )
        in_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        browse_in = ctk.CTkButton(in_row, text="Browse", width=96, height=32, command=self._browse_input)
        browse_in.pack(side="right")
        self._add_tooltip([in_lbl, in_entry, browse_in], "Image file for background removal.")

        prev_row = ctk.CTkFrame(files_card, fg_color="transparent")
        prev_row.pack(fill="x", padx=14, pady=(6, 6))

        self.preview_lbl = ctk.CTkLabel(
            prev_row,
            text="No preview",
            width=THUMB_SIZE[0],
            height=THUMB_SIZE[1],
            fg_color="#101215",
            text_color="#7f8b9b",
            corner_radius=6,
        )
        self.preview_lbl.pack(side="left", padx=(0, 12))

        self.info_label = ctk.CTkLabel(
            prev_row,
            text="No image selected",
            font=FONT_SMALL,
            text_color="#7f8b9b",
            anchor="w",
            justify="left",
            wraplength=560,
        )
        self.info_label.pack(side="left", fill="x", expand=True)

        out_lbl = ctk.CTkLabel(
            files_card,
            text="Output Image (defaults to bg_removed/<name>_nobg.png)",
            font=FONT_SECTION,
            text_color="#d0d7e2",
            anchor="w",
        )
        out_lbl.pack(fill="x", padx=14, pady=(2, 4))

        out_row = ctk.CTkFrame(files_card, fg_color="transparent")
        out_row.pack(fill="x", padx=14, pady=(0, 12))
        self.output_entry = ctk.CTkEntry(
            out_row,
            textvariable=self.output_var,
            placeholder_text="bg_removed/<name>_nobg.png",
            height=32,
            fg_color="#121417",
            border_color="#323944",
        )
        self.output_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.output_entry.bind("<KeyRelease>", self._on_manual_output)
        browse_out = ctk.CTkButton(
            out_row,
            text="Save As",
            width=96,
            height=32,
            fg_color="#2a313c",
            hover_color="#363f4d",
            command=self._browse_output,
        )
        browse_out.pack(side="right")
        self._add_tooltip([out_lbl, self.output_entry, browse_out], "Output PNG path.")

        opts_card = make_card(self, padx=18, pady=(0, 8))
        grid = ctk.CTkFrame(opts_card, fg_color="transparent")
        grid.pack(fill="x", padx=10, pady=(10, 4))
        grid.columnconfigure((0, 1), weight=1)

        ctk.CTkLabel(grid, text="Model", font=FONT_SMALL).grid(row=0, column=0, padx=6, pady=(0, 3), sticky="w")
        ctk.CTkOptionMenu(
            grid, values=BG_MODELS, variable=self.model_var, command=lambda _v: self._on_change(), **MENU_STYLE
        ).grid(row=1, column=0, padx=6, pady=(0, 6), sticky="ew")

        ctk.CTkLabel(grid, text="Backdrop", font=FONT_SMALL).grid(row=0, column=1, padx=6, pady=(0, 3), sticky="w")
        ctk.CTkOptionMenu(
            grid,
            values=["Transparent", "White", "Black", "Green"],
            variable=self.color_var,
            command=lambda _v: self._on_change(),
            **MENU_STYLE,
        ).grid(row=1, column=1, padx=6, pady=(0, 6), sticky="ew")

        toggles = ctk.CTkFrame(opts_card, fg_color="transparent")
        toggles.pack(fill="x", padx=14, pady=(4, 12))
        ctk.CTkCheckBox(toggles, text="Alpha Matting", variable=self.matting_var, command=self._on_change).pack(
            side="left", padx=(0, 18)
        )
        ctk.CTkCheckBox(toggles, text="Force Overwrite", variable=self.force_var, command=self._on_change).pack(
            side="left"
        )

    def set_preview(self, image_path: str | None, note: str | None = None):
        if not image_path or not os.path.isfile(image_path):
            self._thumb_img = None
            self.preview_lbl.configure(image=None, text="No preview")
            self.info_label.configure(text=note or "No image selected", text_color="#7f8b9b")
            return

        self._thumb_img = self._make_thumb(image_path)
        if self._thumb_img is not None:
            self.preview_lbl.configure(image=self._thumb_img, text="")
        else:
            self.preview_lbl.configure(image=None, text="No preview")

        try:
            with Image.open(image_path) as im:
                w, h = im.size
            kb = os.path.getsize(image_path) / 1024
            base_info = f"{os.path.basename(image_path)}  •  {w}x{h}  •  {kb:.1f} KB"
            text = f"{note}\n{base_info}" if note else base_info
            color = "#81c995" if note else "#a8b4c4"
            self.info_label.configure(text=text, text_color=color)
        except Exception:
            self.info_label.configure(text=note or os.path.basename(image_path), text_color="#a8b4c4")

    def _bind_traces(self):
        for v in (self.model_var, self.color_var, self.matting_var, self.force_var, self.output_var):
            v.trace_add("write", lambda *_a: self._on_change())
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
            if in_path and not self._custom_output:
                self.output_var.set(self.default_output_for(in_path))
        finally:
            self._suppress = False

    def collect_dict(self) -> dict:
        out_val = self.output_var.get().strip()
        out_dir = os.path.dirname(os.path.abspath(out_val)) if out_val else self.last_dir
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
        self._custom_output = bool(self.output_var.get().strip())
        self._on_change()

    def _on_input_changed(self):
        if self._suppress:
            return
        raw = self.input_var.get().strip().strip('"')
        if raw and os.path.isfile(raw):
            if not self._custom_output:
                self.output_var.set(self.default_output_for(raw))
            self.set_preview(raw)
        elif not raw:
            self.set_preview(None)

    def _browse_input(self):
        path = filedialog.askopenfilename(
            title="Select Image",
            filetypes=[("Image files", "*.png *.jpg *.jpeg *.webp *.bmp *.tiff"), ("All files", "*.*")],
        )
        if path:
            self.input_var.set(path)
            if not self._custom_output:
                self.output_var.set(self.default_output_for(path))
            self.set_preview(path)
            self._log(f"Image: {os.path.basename(path)}", "INFO")

    def _browse_output(self):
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

    def get_job_params(self) -> tuple[str, str | None, str, bool, str | None, bool] | None:
        from tkinter import messagebox

        in_p = self.input_var.get().strip().strip('"')
        if not in_p or not os.path.isfile(in_p):
            messagebox.showerror("Invalid Input", "Select a valid image file.")
            return None
        out_p = self.output_var.get().strip() or None
        self.last_dir = os.path.dirname(os.path.abspath(out_p)) if out_p else self.default_dir
        color = self.color_var.get()
        bg_color = None if color == "Transparent" else color
        return (
            in_p,
            out_p,
            self.model_var.get(),
            bool(self.matting_var.get()),
            bg_color,
            bool(self.force_var.get()),
        )