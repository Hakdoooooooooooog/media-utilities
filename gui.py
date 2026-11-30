from datetime import datetime
import os
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog
import customtkinter as ctk
from PIL import Image

from builders.bg_remove.remover import (
    BG_MODELS,
    build_bg_output_path,
    remove_image_background,
)
from builders.compress_video.compress import (
    NVENC_PRESET_MAP,
    compress_to_target_size,
    find_binary,
    probe_video,
    resolve_target_height,
)
from builders.pdf_tools.pdf_ops import (
    PDF_MODES,
    build_pdf_output_path,
    images_to_pdf,
    merge_pdfs,
    parse_page_ranges,
    split_extract_pdf,
)
from shared.config_store import (
    BASE_DIR,
    DEFAULT_SETTINGS,
    load_config_store,
    normalize_settings,
    save_config_store,
)
from shared.ui_helpers import (
    DEFAULT_ACCENT,
    DEFAULT_ACCENT_HOVER,
    DEFAULT_BORDER,
    DONE_COLOR,
    DONE_HOVER,
    DONE_TEXT,
    ERR_COLOR,
    ERR_TEXT,
    _HoverTooltip,
    _LogStream,
)

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

DEFAULT_COMPRESS_DIR = os.path.join(BASE_DIR, "compressed")
DEFAULT_BG_DIR = os.path.join(BASE_DIR, "bg_removed")
DEFAULT_PDF_DIR = os.path.join(BASE_DIR, "pdf_out")

PREVIEW_SIZE = (180, 112)


class MediaUtilitiesGUI(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Media Utilities")
        self.geometry("820x860")
        self.minsize(740, 740)
        self.configure(fg_color="#121417")

        self._worker_thread: threading.Thread | None = None
        self._cancel_requested = False
        self._custom_compress_output = False
        self._custom_bg_output = False
        self._custom_pdf_output = False
        self._accordion_open = False
        self._loading_config = False
        self._capabilities_ready = False
        self._save_timer_id: str | None = None
        self._probe_timer_id: str | None = None
        self._last_probed_path: str | None = None
        self._last_compress_dir = DEFAULT_COMPRESS_DIR
        self._last_bg_dir = DEFAULT_BG_DIR
        self._last_pdf_dir = DEFAULT_PDF_DIR
        self._pdf_files: list[str] = []
        self._tooltips: list[_HoverTooltip] = []

        # Strong references for CTkImage previews so Tk never drops them
        self._video_preview_img: ctk.CTkImage | None = None
        self._bg_preview_img: ctk.CTkImage | None = None
        self._pdf_preview_img: ctk.CTkImage | None = None

        self._config_data = load_config_store()
        self.profile_var = tk.StringVar(value=self._config_data["active_profile"])
        self.tool_var = tk.StringVar(value=self._config_data["last_settings"]["tool"])

        self._input_size_mb: float | None = None
        self._input_duration_s: float | None = None
        self._input_height: int | None = None
        self._input_has_audio: bool | None = None

        self.ffmpeg_bin: str | None = None
        self.ffprobe_bin: str | None = None
        self.has_libx265 = False
        self.gpu_encoders: dict[bool, tuple[str, str] | None] = {False: None, True: None}

        self._build_ui()
        self._apply_settings_dict(self._config_data["last_settings"], sync_caps=False)
        self._bind_setting_traces()
        self._switch_tool_ui(self.tool_var.get())
        self._sync_pdf_mode_ui()
        self._refresh_size_estimate()
        self._flush_config(quiet=True)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._append_log("Checking FFmpeg and encoders...", "INFO")
        self.after(120, self._detect_capabilities)

    def _make_fitted_ctk_image(
        self, src_img: Image.Image, target_size: tuple[int, int] = PREVIEW_SIZE
    ) -> ctk.CTkImage:
        box_w, box_h = target_size
        work = src_img.convert("RGBA")
        # Request 2x pixel resolution for crisp high-DPI scaling
        hi_w, hi_h = box_w * 2, box_h * 2
        ratio = min(hi_w / max(work.width, 1), hi_h / max(work.height, 1))
        fit_w = max(1, int(round(work.width * ratio)))
        fit_h = max(1, int(round(work.height * ratio)))
        resized = work.resize((fit_w, fit_h), Image.Resampling.LANCZOS)

        canvas = Image.new("RGBA", (hi_w, hi_h), (16, 18, 21, 255))
        paste_x = (hi_w - fit_w) // 2
        paste_y = (hi_h - fit_h) // 2
        canvas.paste(resized, (paste_x, paste_y), resized)
        work.close()
        resized.close()
        return ctk.CTkImage(light_image=canvas, dark_image=canvas, size=(box_w, box_h))

    def _add_tooltip(self, widgets: list[tk.Misc] | tk.Misc, text: str):
        targets = widgets if isinstance(widgets, list) else [widgets]
        for w in targets:
            self._tooltips.append(_HoverTooltip(w, text))

    def _on_close(self):
        for timer_id in (self._save_timer_id, self._probe_timer_id):
            if timer_id is not None:
                try:
                    self.after_cancel(timer_id)
                except Exception:
                    pass
        self._save_timer_id = None
        self._probe_timer_id = None
        self._persist_last_settings(immediate=True)
        self.destroy()

    def _flush_config(self, quiet: bool = False):
        try:
            save_config_store(self._config_data)
            if not quiet and hasattr(self, "autosave_label"):
                stamp = datetime.now().strftime("%H:%M:%S")
                self.autosave_label.configure(text=f"Saved {stamp}", text_color="#81c995")
        except Exception as exc:
            if not quiet:
                self._append_log(f"Save failed: {exc}", "WARN")

    def _collect_current_settings(self) -> dict:
        c_out = self.compress_output_var.get().strip()
        c_dir = os.path.dirname(os.path.abspath(c_out)) if c_out else self._last_compress_dir

        bg_out = self.bg_output_var.get().strip()
        bg_dir = os.path.dirname(os.path.abspath(bg_out)) if bg_out else self._last_bg_dir

        pdf_out = self.pdf_output_var.get().strip()
        pdf_dir = os.path.dirname(os.path.abspath(pdf_out)) if pdf_out else self._last_pdf_dir

        return {
            "tool": self.tool_var.get(),
            "target_mb": self.target_mb_var.get().strip() or DEFAULT_SETTINGS["target_mb"],
            "preset": self.preset_var.get(),
            "max_height": self.max_height_var.get(),
            "threads": self.threads_var.get(),
            "use_gpu": bool(self.gpu_var.get()),
            "use_hevc": bool(self.hevc_var.get()),
            "auto_scale": bool(self.auto_scale_var.get()),
            "force": bool(self.force_var.get()),
            "output_dir": c_dir,
            "bg_model": self.bg_model_var.get(),
            "bg_alpha_matting": bool(self.bg_matting_var.get()),
            "bg_color": self.bg_color_var.get(),
            "bg_force": bool(self.bg_force_var.get()),
            "bg_output_dir": bg_dir,
            "pdf_mode": self.pdf_mode_var.get(),
            "pdf_page_ranges": self.pdf_ranges_var.get().strip() or "1-3",
            "pdf_force": bool(self.pdf_force_var.get()),
            "pdf_output_dir": pdf_dir,
        }

    def _apply_settings_dict(self, cfg: dict, sync_caps: bool = True):
        self._loading_config = True
        try:
            norm = normalize_settings(cfg)
            self.tool_var.set(norm["tool"])
            self.target_mb_var.set(norm["target_mb"])
            self.preset_var.set(norm["preset"])

            valid_heights = ["Auto", "2160", "1080", "720", "480"]
            self.max_height_var.set(
                norm["max_height"] if norm["max_height"] in valid_heights else "Auto"
            )

            valid_threads = self._thread_options()
            self.threads_var.set(
                norm["threads"] if norm["threads"] in valid_threads else "Auto"
            )

            self.gpu_var.set(norm["use_gpu"])
            self.hevc_var.set(norm["use_hevc"])
            self.auto_scale_var.set(norm["auto_scale"])
            self.force_var.set(norm["force"])
            self._last_compress_dir = norm["output_dir"]

            self.bg_model_var.set(norm["bg_model"] if norm["bg_model"] in BG_MODELS else "u2netp")
            self.bg_matting_var.set(norm["bg_alpha_matting"])
            valid_colors = ["Transparent", "White", "Black", "Green"]
            self.bg_color_var.set(
                norm["bg_color"] if norm["bg_color"] in valid_colors else "Transparent"
            )
            self.bg_force_var.set(norm["bg_force"])
            self._last_bg_dir = norm["bg_output_dir"]

            self.pdf_mode_var.set(norm["pdf_mode"] if norm["pdf_mode"] in PDF_MODES else "Merge PDFs")
            self.pdf_ranges_var.set(norm["pdf_page_ranges"])
            self.pdf_force_var.set(norm["pdf_force"])
            self._last_pdf_dir = norm["pdf_output_dir"]

            c_in = self.compress_input_var.get().strip()
            if c_in and not self._custom_compress_output:
                self.compress_output_var.set(self._default_compress_output_for(c_in))

            bg_in = self.bg_input_var.get().strip()
            if bg_in and not self._custom_bg_output:
                self.bg_output_var.set(self._default_bg_output_for(bg_in))

            if self._pdf_files and not self._custom_pdf_output:
                self.pdf_output_var.set(self._default_pdf_output_for(self._pdf_files))
        finally:
            self._loading_config = False

        self._switch_tool_ui(self.tool_var.get())
        self._sync_pdf_mode_ui()
        if sync_caps and self._capabilities_ready:
            self._sync_codec_options()
        self._refresh_size_estimate()

    def _switch_tool_ui(self, tool_name: str):
        self.compress_container.pack_forget()
        self.bg_container.pack_forget()
        self.pdf_container.pack_forget()

        if tool_name == "Compress Video":
            self.compress_container.pack(fill="x", before=self.prog_card)
            self.subtitle_label.configure(text="Target-size MP4 encoder (CPU & GPU)")
            self.run_btn.configure(text="Compress")
            self.gpu_badge.pack(side="left", padx=(0, 6))
            self.hevc_badge.pack(side="left")
        elif tool_name == "Remove BG":
            self.bg_container.pack(fill="x", before=self.prog_card)
            self.subtitle_label.configure(text="Local background removal for images")
            self.run_btn.configure(text="Remove BG")
            self.gpu_badge.pack_forget()
            self.hevc_badge.pack_forget()
        else:
            self.pdf_container.pack(fill="x", before=self.prog_card)
            self.subtitle_label.configure(text="Merge, split/extract pages, or convert images to PDF")
            self.run_btn.configure(text="Run PDF Tool")
            self.gpu_badge.pack_forget()
            self.hevc_badge.pack_forget()
            self._refresh_pdf_preview()

    def _on_tool_changed(self, tool_name: str):
        self._switch_tool_ui(tool_name)
        self._on_setting_changed()

    def _thread_options(self) -> list[str]:
        cpu_count = os.cpu_count() or 4
        return ["Auto"] + [str(n) for n in (2, 4, 6, 8, 12, 16) if n <= cpu_count]

    def _on_profile_selected(self, profile_name: str):
        if self._loading_config:
            return
        cfg = self._config_data["profiles"].get(profile_name)
        if not cfg:
            return
        self._config_data["active_profile"] = profile_name
        self._apply_settings_dict(cfg, sync_caps=True)
        self._persist_last_settings(immediate=True)
        self._append_log(f"Loaded profile '{profile_name}'.", "INFO")

    def _save_current_profile(self):
        name = self.profile_var.get().strip() or "Default"
        current = self._collect_current_settings()
        self._config_data["profiles"][name] = current
        self._config_data["active_profile"] = name
        self._config_data["last_settings"] = current
        self._flush_config()
        self._refresh_profile_menu(name)
        self._append_log(f"Updated profile '{name}'.", "OK")

    def _save_as_new_profile(self):
        name = simpledialog.askstring("Save Profile As", "Profile name:", parent=self)
        if not name or not name.strip():
            return
        clean = name.strip()
        current = self._collect_current_settings()
        self._config_data["profiles"][clean] = current
        self._config_data["active_profile"] = clean
        self._config_data["last_settings"] = current
        self._flush_config()
        self._refresh_profile_menu(clean)
        self._append_log(f"Saved new profile '{clean}'.", "OK")

    def _delete_current_profile(self):
        name = self.profile_var.get().strip()
        if name == "Default":
            messagebox.showinfo("Default Profile", "'Default' cannot be deleted.")
            return
        if name not in self._config_data["profiles"]:
            return
        if not messagebox.askyesno("Delete Profile", f"Delete '{name}'?"):
            return
        del self._config_data["profiles"][name]
        self._config_data["active_profile"] = "Default"
        self._flush_config()
        self._refresh_profile_menu("Default")
        self._on_profile_selected("Default")
        self._append_log(f"Deleted profile '{name}'.", "WARN")

    def _refresh_profile_menu(self, selected: str | None = None):
        names = list(self._config_data["profiles"].keys())
        self.profile_menu.configure(values=names)
        if selected and selected in names:
            self.profile_var.set(selected)

    def _card(self, parent, **pack_kwargs) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(
            parent,
            fg_color="#1b1f24",
            border_width=1,
            border_color=DEFAULT_BORDER,
            corner_radius=10,
        )
        frame.pack(fill="x", **pack_kwargs)
        return frame

    def _build_ui(self):
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=18, pady=(14, 8))

        title_col = ctk.CTkFrame(header, fg_color="transparent")
        title_col.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            title_col,
            text="Media Utilities",
            font=ctk.CTkFont(size=20, weight="bold"),
            anchor="w",
        ).pack(fill="x")
        self.subtitle_label = ctk.CTkLabel(
            title_col,
            text="Target-size MP4 encoder (CPU & GPU)",
            font=ctk.CTkFont(size=12),
            text_color="#8e99a8",
            anchor="w",
        )
        self.subtitle_label.pack(fill="x")

        right_hdr = ctk.CTkFrame(header, fg_color="transparent")
        right_hdr.pack(side="right")

        self.tool_switch = ctk.CTkSegmentedButton(
            right_hdr,
            values=["Compress Video", "Remove BG", "PDF Tools"],
            variable=self.tool_var,
            command=self._on_tool_changed,
            height=28,
            fg_color="#242a32",
            selected_color=DEFAULT_ACCENT,
            selected_hover_color=DEFAULT_ACCENT_HOVER,
            unselected_color="#242a32",
            unselected_hover_color="#303844",
        )
        self.tool_switch.pack(side="left", padx=(0, 10))
        buttons_dict = getattr(self.tool_switch, "_buttons_dict", None)
        if isinstance(buttons_dict, dict) and buttons_dict:
            self._add_tooltip(
                list(buttons_dict.values()),
                "Switch between video compression, background removal, and PDF utilities.",
            )

        badges = ctk.CTkFrame(right_hdr, fg_color="transparent")
        badges.pack(side="left")
        self.gpu_badge = ctk.CTkLabel(
            badges,
            text="GPU: Checking...",
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#242a32",
            text_color="#b8c2cf",
            corner_radius=6,
            padx=10,
            pady=5,
        )
        self.gpu_badge.pack(side="left", padx=(0, 6))
        self._add_tooltip(self.gpu_badge, "Detected hardware encoder for the active codec.")

        self.hevc_badge = ctk.CTkLabel(
            badges,
            text="HEVC: Checking...",
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#242a32",
            text_color="#b8c2cf",
            corner_radius=6,
            padx=10,
            pady=5,
        )
        self.hevc_badge.pack(side="left")
        self._add_tooltip(self.hevc_badge, "HEVC (H.265) encoder availability.")

        # Shared profiles bar
        prof_card = self._card(self, padx=18, pady=(0, 8))
        prof_row = ctk.CTkFrame(prof_card, fg_color="transparent")
        prof_row.pack(fill="x", padx=14, pady=8)

        prof_lbl = ctk.CTkLabel(
            prof_row,
            text="Profile:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#d0d7e2",
        )
        prof_lbl.pack(side="left", padx=(0, 8))

        self.profile_menu = ctk.CTkOptionMenu(
            prof_row,
            values=list(self._config_data["profiles"].keys()),
            variable=self.profile_var,
            width=160,
            height=28,
            fg_color="#252c36",
            button_color="#323b48",
            button_hover_color="#3e4959",
            command=self._on_profile_selected,
        )
        self.profile_menu.pack(side="left", padx=(0, 8))

        small_btn = {
            "height": 28,
            "font": ctk.CTkFont(size=11),
            "fg_color": "#2a313c",
            "hover_color": "#363f4d",
        }
        save_btn = ctk.CTkButton(
            prof_row, text="Save", width=62, command=self._save_current_profile, **small_btn
        )
        save_btn.pack(side="left", padx=(0, 6))

        save_as_btn = ctk.CTkButton(
            prof_row, text="Save As", width=74, command=self._save_as_new_profile, **small_btn
        )
        save_as_btn.pack(side="left", padx=(0, 6))

        del_btn = ctk.CTkButton(
            prof_row,
            text="Delete",
            width=66,
            height=28,
            font=ctk.CTkFont(size=11),
            fg_color="#4a2329",
            hover_color="#662e37",
            command=self._delete_current_profile,
        )
        del_btn.pack(side="left")

        self.autosave_label = ctk.CTkLabel(
            prof_row,
            text="Auto-save on",
            font=ctk.CTkFont(size=11),
            text_color="#8e99a8",
        )
        self.autosave_label.pack(side="right")

        self._add_tooltip(
            [prof_lbl, self.profile_menu],
            "Switch saved profiles. Changes auto-save to config.json.",
        )
        self._add_tooltip(save_btn, "Overwrite the selected profile.")
        self._add_tooltip(save_as_btn, "Save current settings under a new profile name.")
        self._add_tooltip(del_btn, "Delete the selected profile (Default is kept).")
        self._add_tooltip(self.autosave_label, "Last time settings were written to config.json.")

        menu_style = {
            "fg_color": "#252c36",
            "button_color": "#323b48",
            "button_hover_color": "#3e4959",
            "height": 30,
        }

        # --- Compress Video Container ---
        self.compress_container = ctk.CTkFrame(self, fg_color="transparent")

        files_card = self._card(self.compress_container, padx=18, pady=(0, 8))

        in_lbl = ctk.CTkLabel(
            files_card,
            text="Input Video",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#d0d7e2",
            anchor="w",
        )
        in_lbl.pack(fill="x", padx=14, pady=(10, 4))

        in_row = ctk.CTkFrame(files_card, fg_color="transparent")
        in_row.pack(fill="x", padx=14)
        self.compress_input_var = tk.StringVar()
        in_entry = ctk.CTkEntry(
            in_row,
            textvariable=self.compress_input_var,
            placeholder_text="Select a video file...",
            height=32,
            fg_color="#121417",
            border_color="#323944",
        )
        in_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        browse_in_btn = ctk.CTkButton(
            in_row, text="Browse", width=96, height=32, command=self._browse_compress_input
        )
        browse_in_btn.pack(side="right")
        self._add_tooltip([in_lbl, in_entry, browse_in_btn], "Input video file to compress.")

        vid_body = ctk.CTkFrame(files_card, fg_color="transparent")
        vid_body.pack(fill="x", padx=14, pady=(6, 4))

        self.video_preview_lbl = ctk.CTkLabel(
            vid_body,
            text="No frame preview",
            width=PREVIEW_SIZE[0],
            height=PREVIEW_SIZE[1],
            fg_color="#101215",
            text_color="#7f8b9b",
            corner_radius=6,
        )
        self.video_preview_lbl.pack(side="left", padx=(0, 12))

        self.meta_label = ctk.CTkLabel(
            vid_body,
            text="No file selected",
            font=ctk.CTkFont(size=11),
            text_color="#7f8b9b",
            anchor="nw",
            justify="left",
            wraplength=480,
        )
        self.meta_label.pack(side="left", fill="both", expand=True, pady=(2, 0))

        out_lbl = ctk.CTkLabel(
            files_card,
            text="Output File (defaults to compressed/<name>_compressed.mp4)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#d0d7e2",
            anchor="w",
        )
        out_lbl.pack(fill="x", padx=14, pady=(4, 4))

        out_row = ctk.CTkFrame(files_card, fg_color="transparent")
        out_row.pack(fill="x", padx=14, pady=(0, 12))
        self.compress_output_var = tk.StringVar()
        self.compress_output_entry = ctk.CTkEntry(
            out_row,
            textvariable=self.compress_output_var,
            placeholder_text="compressed/<name>_compressed.mp4",
            height=32,
            fg_color="#121417",
            border_color="#323944",
        )
        self.compress_output_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.compress_output_entry.bind("<KeyRelease>", self._on_compress_output_manual_edit)
        browse_out_btn = ctk.CTkButton(
            out_row,
            text="Save As",
            width=96,
            height=32,
            fg_color="#2a313c",
            hover_color="#363f4d",
            command=self._browse_compress_output,
        )
        browse_out_btn.pack(side="right")
        self._add_tooltip([out_lbl, self.compress_output_entry, browse_out_btn], "Output MP4 path.")

        options_card = self._card(self.compress_container, padx=18, pady=(0, 8))

        top_bar = ctk.CTkFrame(options_card, fg_color="transparent")
        top_bar.pack(fill="x", padx=14, pady=(10, 10))

        target_box = ctk.CTkFrame(top_bar, fg_color="transparent")
        target_box.pack(side="left")
        target_lbl = ctk.CTkLabel(
            target_box,
            text="Target Size (MB)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#d0d7e2",
            anchor="w",
        )
        target_lbl.pack(anchor="w", pady=(0, 3))
        self.target_mb_var = tk.StringVar(value="85")
        target_entry = ctk.CTkEntry(
            target_box,
            textvariable=self.target_mb_var,
            width=120,
            height=32,
            fg_color="#121417",
            border_color="#323944",
        )
        target_entry.pack(anchor="w")
        self._add_tooltip(
            [target_lbl, target_entry],
            "Target file size in MB (5% container buffer applied).",
        )

        est_box = ctk.CTkFrame(top_bar, fg_color="transparent")
        est_box.pack(side="left", padx=(18, 0), anchor="s")
        est_lbl = ctk.CTkLabel(
            est_box,
            text="Estimated Output",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#8e99a8",
            anchor="w",
        )
        est_lbl.pack(anchor="w")
        self.estimate_label = ctk.CTkLabel(
            est_box,
            text="— MB",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#8ab4f8",
            anchor="w",
        )
        self.estimate_label.pack(anchor="w")
        self._add_tooltip(
            [est_lbl, self.estimate_label],
            "Calculated once an input video is selected.",
        )

        self.accordion_btn = ctk.CTkButton(
            top_bar,
            text="▸  More Options",
            width=160,
            height=32,
            anchor="w",
            fg_color="#252c36",
            hover_color="#323b48",
            command=self._toggle_accordion,
        )
        self.accordion_btn.pack(side="right", anchor="s")
        self._add_tooltip(
            self.accordion_btn,
            "Show or hide preset, resolution, threads, GPU, HEVC, and force options.",
        )

        self.accordion_body = ctk.CTkFrame(
            options_card,
            fg_color="#15191e",
            border_width=1,
            border_color="#262c34",
            corner_radius=8,
        )

        grid = ctk.CTkFrame(self.accordion_body, fg_color="transparent")
        grid.pack(fill="x", padx=10, pady=(10, 4))
        grid.columnconfigure((0, 1, 2), weight=1)

        preset_lbl = ctk.CTkLabel(grid, text="Preset", font=ctk.CTkFont(size=12))
        preset_lbl.grid(row=0, column=0, padx=6, pady=(0, 3), sticky="w")
        self.preset_var = tk.StringVar(value="medium")
        preset_menu = ctk.CTkOptionMenu(
            grid,
            values=list(NVENC_PRESET_MAP.keys()),
            variable=self.preset_var,
            command=lambda _v: self._on_setting_changed(),
            **menu_style,
        )
        preset_menu.grid(row=1, column=0, padx=6, pady=(0, 6), sticky="ew")
        self._add_tooltip(
            [preset_lbl, preset_menu],
            "Speed vs. compression trade-off (faster is quicker; slower is denser).",
        )

        height_lbl = ctk.CTkLabel(grid, text="Max Height", font=ctk.CTkFont(size=12))
        height_lbl.grid(row=0, column=1, padx=6, pady=(0, 3), sticky="w")
        self.max_height_var = tk.StringVar(value="Auto")
        height_menu = ctk.CTkOptionMenu(
            grid,
            values=["Auto", "2160", "1080", "720", "480"],
            variable=self.max_height_var,
            command=lambda _v: self._on_setting_changed(),
            **menu_style,
        )
        height_menu.grid(row=1, column=1, padx=6, pady=(0, 6), sticky="ew")
        self._add_tooltip([height_lbl, height_menu], "Maximum output height in pixels; never upscales.")

        cpu_count = os.cpu_count() or 4
        threads_lbl = ctk.CTkLabel(
            grid, text=f"CPU Threads (max {cpu_count})", font=ctk.CTkFont(size=12)
        )
        threads_lbl.grid(row=0, column=2, padx=6, pady=(0, 3), sticky="w")
        self.threads_var = tk.StringVar(value="Auto")
        threads_menu = ctk.CTkOptionMenu(
            grid,
            values=self._thread_options(),
            variable=self.threads_var,
            command=lambda _v: self._on_setting_changed(),
            **menu_style,
        )
        threads_menu.grid(row=1, column=2, padx=6, pady=(0, 6), sticky="ew")
        self._add_tooltip(
            [threads_lbl, threads_menu],
            "Max threads for CPU encoding to limit CPU load and heat.",
        )

        opts = ctk.CTkFrame(self.accordion_body, fg_color="transparent")
        opts.pack(fill="x", padx=14, pady=(4, 12))

        self.gpu_var = tk.BooleanVar(value=False)
        self.hevc_var = tk.BooleanVar(value=False)
        self.auto_scale_var = tk.BooleanVar(value=True)
        self.force_var = tk.BooleanVar(value=False)

        self.gpu_chk = ctk.CTkCheckBox(
            opts,
            text="Use GPU",
            variable=self.gpu_var,
            command=self._on_gpu_or_hevc_toggled,
        )
        self.gpu_chk.pack(side="left", padx=(0, 18))
        self._add_tooltip(self.gpu_chk, "Use hardware encoding (AMF / NVENC / QSV) when supported.")

        self.hevc_chk = ctk.CTkCheckBox(
            opts,
            text="HEVC / H.265",
            variable=self.hevc_var,
            command=self._on_gpu_or_hevc_toggled,
        )
        self.hevc_chk.pack(side="left", padx=(0, 18))
        self._add_tooltip(self.hevc_chk, "Use H.265/HEVC instead of H.264.")

        auto_scale_chk = ctk.CTkCheckBox(
            opts,
            text="Auto Downscale",
            variable=self.auto_scale_var,
            command=self._on_setting_changed,
        )
        auto_scale_chk.pack(side="left", padx=(0, 18))
        self._add_tooltip(auto_scale_chk, "Lower resolution when target bitrate is low for the source size.")

        force_chk = ctk.CTkCheckBox(
            opts,
            text="Force",
            variable=self.force_var,
            command=self._on_setting_changed,
        )
        force_chk.pack(side="left")
        self._add_tooltip(force_chk, "Encode even if the input is already smaller than Target Size (MB).")

        # --- Remove BG Container ---
        self.bg_container = ctk.CTkFrame(self, fg_color="transparent")

        bg_files_card = self._card(self.bg_container, padx=18, pady=(0, 8))

        bg_in_lbl = ctk.CTkLabel(
            bg_files_card,
            text="Input Image",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#d0d7e2",
            anchor="w",
        )
        bg_in_lbl.pack(fill="x", padx=14, pady=(10, 4))

        bg_in_row = ctk.CTkFrame(bg_files_card, fg_color="transparent")
        bg_in_row.pack(fill="x", padx=14)
        self.bg_input_var = tk.StringVar()
        bg_in_entry = ctk.CTkEntry(
            bg_in_row,
            textvariable=self.bg_input_var,
            placeholder_text="Select a PNG, JPG, or WebP image...",
            height=32,
            fg_color="#121417",
            border_color="#323944",
        )
        bg_in_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        bg_browse_in = ctk.CTkButton(
            bg_in_row, text="Browse", width=96, height=32, command=self._browse_bg_input
        )
        bg_browse_in.pack(side="right")
        self._add_tooltip([bg_in_lbl, bg_in_entry, bg_browse_in], "Image file for background removal.")

        bg_prev_row = ctk.CTkFrame(bg_files_card, fg_color="transparent")
        bg_prev_row.pack(fill="x", padx=14, pady=(6, 4))

        self.bg_preview_lbl = ctk.CTkLabel(
            bg_prev_row,
            text="No image preview",
            width=PREVIEW_SIZE[0],
            height=PREVIEW_SIZE[1],
            fg_color="#101215",
            text_color="#7f8b9b",
            corner_radius=6,
        )
        self.bg_preview_lbl.pack(side="left", padx=(0, 12))

        self.bg_info_label = ctk.CTkLabel(
            bg_prev_row,
            text="No image selected",
            font=ctk.CTkFont(size=11),
            text_color="#7f8b9b",
            anchor="nw",
            justify="left",
            wraplength=480,
        )
        self.bg_info_label.pack(side="left", fill="both", expand=True, pady=(2, 0))

        bg_out_lbl = ctk.CTkLabel(
            bg_files_card,
            text="Output Image (defaults to bg_removed/<name>_nobg.png)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#d0d7e2",
            anchor="w",
        )
        bg_out_lbl.pack(fill="x", padx=14, pady=(4, 4))

        bg_out_row = ctk.CTkFrame(bg_files_card, fg_color="transparent")
        bg_out_row.pack(fill="x", padx=14, pady=(0, 12))
        self.bg_output_var = tk.StringVar()
        self.bg_output_entry = ctk.CTkEntry(
            bg_out_row,
            textvariable=self.bg_output_var,
            placeholder_text="bg_removed/<name>_nobg.png",
            height=32,
            fg_color="#121417",
            border_color="#323944",
        )
        self.bg_output_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.bg_output_entry.bind("<KeyRelease>", self._on_bg_output_manual_edit)
        bg_browse_out = ctk.CTkButton(
            bg_out_row,
            text="Save As",
            width=96,
            height=32,
            fg_color="#2a313c",
            hover_color="#363f4d",
            command=self._browse_bg_output,
        )
        bg_browse_out.pack(side="right")
        self._add_tooltip([bg_out_lbl, self.bg_output_entry, bg_browse_out], "Output PNG path.")

        bg_opts_card = self._card(self.bg_container, padx=18, pady=(0, 8))
        bg_grid = ctk.CTkFrame(bg_opts_card, fg_color="transparent")
        bg_grid.pack(fill="x", padx=10, pady=(10, 4))
        bg_grid.columnconfigure((0, 1), weight=1)

        model_lbl = ctk.CTkLabel(bg_grid, text="Model", font=ctk.CTkFont(size=12))
        model_lbl.grid(row=0, column=0, padx=6, pady=(0, 3), sticky="w")
        self.bg_model_var = tk.StringVar(value="u2netp")
        model_menu = ctk.CTkOptionMenu(
            bg_grid,
            values=BG_MODELS,
            variable=self.bg_model_var,
            command=lambda _v: self._on_setting_changed(),
            **menu_style,
        )
        model_menu.grid(row=1, column=0, padx=6, pady=(0, 6), sticky="ew")
        self._add_tooltip(
            [model_lbl, model_menu],
            "u2netp is fast/lightweight; u2net and isnet-general-use are heavier and more detailed.",
        )

        bg_col_lbl = ctk.CTkLabel(bg_grid, text="Backdrop", font=ctk.CTkFont(size=12))
        bg_col_lbl.grid(row=0, column=1, padx=6, pady=(0, 3), sticky="w")
        self.bg_color_var = tk.StringVar(value="Transparent")
        bg_col_menu = ctk.CTkOptionMenu(
            bg_grid,
            values=["Transparent", "White", "Black", "Green"],
            variable=self.bg_color_var,
            command=lambda _v: self._on_setting_changed(),
            **menu_style,
        )
        bg_col_menu.grid(row=1, column=1, padx=6, pady=(0, 6), sticky="ew")
        self._add_tooltip([bg_col_lbl, bg_col_menu], "Keep transparent alpha or fill with a solid color.")

        bg_toggles = ctk.CTkFrame(bg_opts_card, fg_color="transparent")
        bg_toggles.pack(fill="x", padx=14, pady=(4, 12))

        self.bg_matting_var = tk.BooleanVar(value=False)
        self.bg_force_var = tk.BooleanVar(value=False)

        matting_chk = ctk.CTkCheckBox(
            bg_toggles,
            text="Alpha Matting",
            variable=self.bg_matting_var,
            command=self._on_setting_changed,
        )
        matting_chk.pack(side="left", padx=(0, 18))
        self._add_tooltip(matting_chk, "Refine fine edges like hair at the cost of slower processing.")

        bg_force_chk = ctk.CTkCheckBox(
            bg_toggles,
            text="Force Overwrite",
            variable=self.bg_force_var,
            command=self._on_setting_changed,
        )
        bg_force_chk.pack(side="left")
        self._add_tooltip(bg_force_chk, "Overwrite existing output file if present.")

        # --- PDF Tools Container ---
        self.pdf_container = ctk.CTkFrame(self, fg_color="transparent")

        pdf_opts_card = self._card(self.pdf_container, padx=18, pady=(0, 8))
        pdf_top = ctk.CTkFrame(pdf_opts_card, fg_color="transparent")
        pdf_top.pack(fill="x", padx=10, pady=(10, 8))
        pdf_top.columnconfigure((0, 1), weight=1)

        pdf_mode_lbl = ctk.CTkLabel(pdf_top, text="Operation", font=ctk.CTkFont(size=12))
        pdf_mode_lbl.grid(row=0, column=0, padx=6, pady=(0, 3), sticky="w")
        self.pdf_mode_var = tk.StringVar(value="Merge PDFs")
        pdf_mode_menu = ctk.CTkOptionMenu(
            pdf_top,
            values=PDF_MODES,
            variable=self.pdf_mode_var,
            command=self._on_pdf_mode_changed,
            **menu_style,
        )
        pdf_mode_menu.grid(row=1, column=0, padx=6, pady=(0, 4), sticky="ew")
        self._add_tooltip(
            [pdf_mode_lbl, pdf_mode_menu],
            "Merge multiple PDFs, extract page ranges from one PDF, or convert images to a PDF.",
        )

        self.pdf_range_box = ctk.CTkFrame(pdf_top, fg_color="transparent")
        self.pdf_range_box.grid(row=0, column=1, rowspan=2, padx=6, sticky="ew")
        range_lbl = ctk.CTkLabel(
            self.pdf_range_box,
            text="Pages to Extract (e.g., 1-3, 5)",
            font=ctk.CTkFont(size=12),
        )
        range_lbl.pack(anchor="w", pady=(0, 3))
        self.pdf_ranges_var = tk.StringVar(value="1-3")
        range_entry = ctk.CTkEntry(
            self.pdf_range_box,
            textvariable=self.pdf_ranges_var,
            placeholder_text="1-3, 5, 8-10",
            height=30,
            fg_color="#121417",
            border_color="#323944",
        )
        range_entry.pack(fill="x")
        self._add_tooltip(
            [range_lbl, range_entry],
            "1-based page numbers or hyphenated ranges separated by commas.",
        )

        pdf_files_card = self._card(self.pdf_container, padx=18, pady=(0, 8))

        pdf_list_hdr = ctk.CTkFrame(pdf_files_card, fg_color="transparent")
        pdf_list_hdr.pack(fill="x", padx=14, pady=(10, 4))
        self.pdf_input_lbl = ctk.CTkLabel(
            pdf_list_hdr,
            text="Input PDFs (in merge order)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#d0d7e2",
            anchor="w",
        )
        self.pdf_input_lbl.pack(side="left")

        pdf_btn_row = ctk.CTkFrame(pdf_list_hdr, fg_color="transparent")
        pdf_btn_row.pack(side="right")

        self.pdf_add_btn = ctk.CTkButton(
            pdf_btn_row,
            text="Add Files",
            width=82,
            height=26,
            font=ctk.CTkFont(size=11),
            command=self._browse_pdf_inputs,
        )
        self.pdf_add_btn.pack(side="left", padx=(0, 5))

        self.pdf_up_btn = ctk.CTkButton(
            pdf_btn_row,
            text="Up",
            width=46,
            height=26,
            font=ctk.CTkFont(size=11),
            fg_color="#2a313c",
            hover_color="#363f4d",
            command=lambda: self._move_pdf_item(-1),
        )
        self.pdf_up_btn.pack(side="left", padx=(0, 5))

        self.pdf_down_btn = ctk.CTkButton(
            pdf_btn_row,
            text="Down",
            width=54,
            height=26,
            font=ctk.CTkFont(size=11),
            fg_color="#2a313c",
            hover_color="#363f4d",
            command=lambda: self._move_pdf_item(1),
        )
        self.pdf_down_btn.pack(side="left", padx=(0, 5))

        pdf_clear_btn = ctk.CTkButton(
            pdf_btn_row,
            text="Clear",
            width=54,
            height=26,
            font=ctk.CTkFont(size=11),
            fg_color="#4a2329",
            hover_color="#662e37",
            command=self._clear_pdf_files,
        )
        pdf_clear_btn.pack(side="left")

        pdf_mid = ctk.CTkFrame(pdf_files_card, fg_color="transparent")
        pdf_mid.pack(fill="x", padx=14, pady=(2, 8))

        self.pdf_preview_lbl = ctk.CTkLabel(
            pdf_mid,
            text="No preview",
            width=PREVIEW_SIZE[0],
            height=PREVIEW_SIZE[1],
            fg_color="#101215",
            text_color="#7f8b9b",
            corner_radius=6,
        )
        self.pdf_preview_lbl.pack(side="left", padx=(0, 10))

        list_frame = ctk.CTkFrame(
            pdf_mid,
            fg_color="#121417",
            border_width=1,
            border_color="#323944",
            corner_radius=6,
        )
        list_frame.pack(side="left", fill="both", expand=True)

        self.pdf_listbox = tk.Listbox(
            list_frame,
            height=4,
            bg="#121417",
            fg="#cfd7e3",
            selectbackground="#1f6aa5",
            selectforeground="#ffffff",
            borderwidth=0,
            highlightthickness=0,
            font=("Consolas", 10),
        )
        self.pdf_listbox.pack(fill="both", expand=True, padx=6, pady=(6, 2))
        self.pdf_listbox.bind("<<ListboxSelect>>", lambda _e: self._refresh_pdf_preview())

        self.pdf_detail_label = ctk.CTkLabel(
            list_frame,
            text="Add files to inspect details or preview images.",
            font=ctk.CTkFont(size=10),
            text_color="#8e99a8",
            anchor="w",
            justify="left",
            wraplength=460,
        )
        self.pdf_detail_label.pack(fill="x", padx=8, pady=(0, 6))

        pdf_out_lbl = ctk.CTkLabel(
            pdf_files_card,
            text="Output PDF (defaults to pdf_out/<name>.pdf)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#d0d7e2",
            anchor="w",
        )
        pdf_out_lbl.pack(fill="x", padx=14, pady=(0, 4))

        pdf_out_row = ctk.CTkFrame(pdf_files_card, fg_color="transparent")
        pdf_out_row.pack(fill="x", padx=14, pady=(0, 8))
        self.pdf_output_var = tk.StringVar()
        self.pdf_output_entry = ctk.CTkEntry(
            pdf_out_row,
            textvariable=self.pdf_output_var,
            placeholder_text="pdf_out/<name>_merged.pdf",
            height=32,
            fg_color="#121417",
            border_color="#323944",
        )
        self.pdf_output_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.pdf_output_entry.bind("<KeyRelease>", self._on_pdf_output_manual_edit)
        pdf_browse_out = ctk.CTkButton(
            pdf_out_row,
            text="Save As",
            width=96,
            height=32,
            fg_color="#2a313c",
            hover_color="#363f4d",
            command=self._browse_pdf_output,
        )
        pdf_browse_out.pack(side="right")

        pdf_bottom_row = ctk.CTkFrame(pdf_files_card, fg_color="transparent")
        pdf_bottom_row.pack(fill="x", padx=14, pady=(0, 10))
        self.pdf_force_var = tk.BooleanVar(value=False)
        pdf_force_chk = ctk.CTkCheckBox(
            pdf_bottom_row,
            text="Force Overwrite",
            variable=self.pdf_force_var,
            command=self._on_setting_changed,
        )
        pdf_force_chk.pack(side="left")
        self._add_tooltip(pdf_force_chk, "Overwrite existing output PDF if present.")

        # --- Shared Controls & Progress Card ---
        self.prog_card = self._card(self, padx=18, pady=(0, 8))

        ctrl_row = ctk.CTkFrame(self.prog_card, fg_color="transparent")
        ctrl_row.pack(fill="x", padx=14, pady=(10, 6))

        self.run_btn = ctk.CTkButton(
            ctrl_row,
            text="Compress",
            height=34,
            font=ctk.CTkFont(weight="bold"),
            fg_color=DEFAULT_ACCENT,
            hover_color=DEFAULT_ACCENT_HOVER,
            command=self._start_active_tool,
        )
        self.run_btn.pack(side="left", padx=(0, 8))
        self._add_tooltip(self.run_btn, "Run the active tool.")

        self.cancel_btn = ctk.CTkButton(
            ctrl_row,
            text="Cancel",
            width=86,
            height=34,
            fg_color="#7c2330",
            hover_color="#5e1923",
            state="disabled",
            command=self._request_cancel,
        )
        self.cancel_btn.pack(side="left", padx=(0, 8))
        self._add_tooltip(self.cancel_btn, "Stop after the current step.")

        self.open_folder_btn = ctk.CTkButton(
            ctrl_row,
            text="Open Folder",
            width=120,
            height=34,
            fg_color="#2a313c",
            hover_color="#363f4d",
            command=self._open_output_folder,
        )
        self.open_folder_btn.pack(side="right")
        self._add_tooltip(self.open_folder_btn, "Open the output folder for the active tool.")

        status_row = ctk.CTkFrame(self.prog_card, fg_color="transparent")
        status_row.pack(fill="x", padx=14)
        self.status_label = ctk.CTkLabel(
            status_row, text="Ready", font=ctk.CTkFont(size=12), anchor="w"
        )
        self.status_label.pack(side="left", fill="x", expand=True)

        self.pct_label = ctk.CTkLabel(
            status_row,
            text="0%",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#8e99a8",
            anchor="e",
        )
        self.pct_label.pack(side="right")

        self.progress_bar = ctk.CTkProgressBar(
            self.prog_card, height=10, progress_color=DEFAULT_ACCENT
        )
        self.progress_bar.pack(fill="x", padx=14, pady=(6, 10))
        self.progress_bar.set(0)

        # --- Shared Fixed-Height Activity Log ---
        log_card = ctk.CTkFrame(
            self,
            fg_color="#1b1f24",
            border_width=1,
            border_color=DEFAULT_BORDER,
            corner_radius=10,
        )
        log_card.pack(fill="x", padx=18, pady=(0, 14))

        log_header = ctk.CTkFrame(log_card, fg_color="transparent")
        log_header.pack(fill="x", padx=14, pady=(10, 4))
        ctk.CTkLabel(
            log_header,
            text="Activity Log",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#d0d7e2",
            anchor="w",
        ).pack(side="left")

        clear_btn = ctk.CTkButton(
            log_header,
            text="Clear",
            width=64,
            height=24,
            font=ctk.CTkFont(size=11),
            fg_color="#2a313c",
            hover_color="#363f4d",
            command=self._clear_log,
        )
        clear_btn.pack(side="right")
        self._add_tooltip(clear_btn, "Clear log output.")

        self.log_box = ctk.CTkTextbox(
            log_card,
            height=190,
            fg_color="#101215",
            text_color="#cfd7e3",
            font=ctk.CTkFont(family="Consolas", size=11),
            corner_radius=8,
            wrap="word",
        )
        self.log_box.pack(fill="x", expand=False, padx=14, pady=(0, 14))
        self.log_box.configure(state="disabled")

    def _bind_setting_traces(self):
        for var in (
            self.target_mb_var,
            self.preset_var,
            self.max_height_var,
            self.threads_var,
            self.gpu_var,
            self.hevc_var,
            self.auto_scale_var,
            self.force_var,
            self.compress_output_var,
            self.bg_model_var,
            self.bg_color_var,
            self.bg_matting_var,
            self.bg_force_var,
            self.bg_output_var,
            self.pdf_mode_var,
            self.pdf_ranges_var,
            self.pdf_force_var,
            self.pdf_output_var,
        ):
            var.trace_add("write", lambda *_args: self._on_setting_changed())

        self.pdf_ranges_var.trace_add("write", lambda *_args: self._refresh_pdf_preview())
        self.compress_input_var.trace_add(
            "write", lambda *_args: self._on_compress_input_changed()
        )
        self.bg_input_var.trace_add("write", lambda *_args: self._on_bg_input_changed())

    # --- Video Frame Preview ---
    def _clear_video_preview(self, status_text: str = "No frame preview"):
        self._video_preview_img = None
        if hasattr(self, "video_preview_lbl"):
            self.video_preview_lbl.configure(image=None, text=status_text)

    def _grab_video_frame_async(self, video_path: str, duration_s: float | None):
        if not self.ffmpeg_bin or not os.path.isfile(video_path):
            self._clear_video_preview("No frame preview")
            return

        seek_s = max(0.5, (duration_s * 0.10)) if (duration_s and duration_s > 1.0) else 0.0

        def _worker():
            fd, tmp_png = tempfile.mkstemp(suffix=".png")
            os.close(fd)
            try:
                cmd = [self.ffmpeg_bin, "-hide_banner", "-loglevel", "error"]
                if seek_s > 0:
                    cmd.extend(["-ss", f"{seek_s:.2f}"])
                cmd.extend(
                    [
                        "-i",
                        os.path.abspath(video_path),
                        "-frames:v",
                        "1",
                        "-vf",
                        f"scale={PREVIEW_SIZE[0]*2}:{PREVIEW_SIZE[1]*2}:force_original_aspect_ratio=decrease",
                        "-y",
                        tmp_png,
                    ]
                )
                res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if res.returncode != 0 or not os.path.isfile(tmp_png) or os.path.getsize(tmp_png) == 0:
                    self.after(0, lambda: self._clear_video_preview("Frame unavailable"))
                    return

                with Image.open(tmp_png) as frame:
                    ctk_img = self._make_fitted_ctk_image(frame, PREVIEW_SIZE)

                def _apply():
                    self._video_preview_img = ctk_img
                    self.video_preview_lbl.configure(image=ctk_img, text="")

                self.after(0, _apply)
            except Exception:
                self.after(0, lambda: self._clear_video_preview("Frame unavailable"))
            finally:
                if os.path.exists(tmp_png):
                    try:
                        os.remove(tmp_png)
                    except OSError:
                        pass

        threading.Thread(target=_worker, daemon=True).start()

    # --- Background Removal Image Preview ---
    def _set_bg_preview(self, image_path: str | None, info_text: str | None = None):
        if info_text is not None and hasattr(self, "bg_info_label"):
            self.bg_info_label.configure(text=info_text, text_color="#a8b4c4")

        if not image_path or not os.path.isfile(image_path):
            self._bg_preview_img = None
            if hasattr(self, "bg_preview_lbl"):
                self.bg_preview_lbl.configure(image=None, text="No image preview")
            return

        try:
            with Image.open(image_path) as im:
                w, h = im.size
                kb = os.path.getsize(image_path) / 1024
                ctk_img = self._make_fitted_ctk_image(im, PREVIEW_SIZE)
            self._bg_preview_img = ctk_img
            self.bg_preview_lbl.configure(image=ctk_img, text="")
            if info_text is None and hasattr(self, "bg_info_label"):
                self.bg_info_label.configure(
                    text=f"{os.path.basename(image_path)}  •  {w}x{h}  •  {kb:.1f} KB",
                    text_color="#a8b4c4",
                )
        except Exception:
            self._bg_preview_img = None
            self.bg_preview_lbl.configure(image=None, text="Preview error")

    # --- PDF / Image List Preview ---
    def _refresh_pdf_preview(self):
        if not hasattr(self, "pdf_preview_lbl"):
            return

        if not self._pdf_files:
            self._pdf_preview_img = None
            self.pdf_preview_lbl.configure(image=None, text="No preview")
            self.pdf_detail_label.configure(
                text="Add files to inspect details or preview images.",
                text_color="#8e99a8",
            )
            return

        sel = self.pdf_listbox.curselection()
        idx = sel[0] if (sel and sel[0] < len(self._pdf_files)) else 0
        target = self._pdf_files[idx]
        ext = os.path.splitext(target)[1].lower()

        if ext != ".pdf" and os.path.isfile(target):
            try:
                with Image.open(target) as im:
                    w, h = im.size
                    ctk_img = self._make_fitted_ctk_image(im, PREVIEW_SIZE)
                self._pdf_preview_img = ctk_img
                self.pdf_preview_lbl.configure(image=ctk_img, text="")
                self.pdf_detail_label.configure(
                    text=f"Page {idx + 1} of {len(self._pdf_files)}: {os.path.basename(target)} ({w}x{h})",
                    text_color="#a8b4c4",
                )
                return
            except Exception:
                pass

        self._pdf_preview_img = None
        self.pdf_preview_lbl.configure(image=None, text="PDF Doc")
        if ext == ".pdf" and os.path.isfile(target):
            try:
                from pypdf import PdfReader

                reader = PdfReader(target)
                num_pages = len(reader.pages)
                first_txt = ""
                if num_pages > 0:
                    first_txt = " ".join((reader.pages[0].extract_text() or "").split())[:110]
                summary = f"{os.path.basename(target)} • {num_pages} page(s)"
                if self.pdf_mode_var.get() == "Split / Extract Pages":
                    try:
                        picked = parse_page_ranges(self.pdf_ranges_var.get(), num_pages)
                        summary += f" • Will extract {len(picked)} page(s)"
                    except ValueError as err:
                        summary += f" • {err}"
                if first_txt:
                    summary += f"\nP1: {first_txt}..."
                self.pdf_detail_label.configure(text=summary, text_color="#a8b4c4")
                return
            except Exception:
                pass

        self.pdf_detail_label.configure(
            text=f"{len(self._pdf_files)} item(s) queued", text_color="#a8b4c4"
        )

    def _sync_pdf_mode_ui(self):
        mode = self.pdf_mode_var.get()
        if mode == "Split / Extract Pages":
            self.pdf_range_box.grid()
            self.pdf_input_lbl.configure(text="Source PDF (1 file)")
            self.pdf_add_btn.configure(text="Select PDF")
            self.pdf_up_btn.configure(state="disabled")
            self.pdf_down_btn.configure(state="disabled")
        elif mode == "Images to PDF":
            self.pdf_range_box.grid_remove()
            self.pdf_input_lbl.configure(text="Input Images (in page order)")
            self.pdf_add_btn.configure(text="Add Images")
            self.pdf_up_btn.configure(state="normal")
            self.pdf_down_btn.configure(state="normal")
        else:
            self.pdf_range_box.grid_remove()
            self.pdf_input_lbl.configure(text="Input PDFs (in merge order)")
            self.pdf_add_btn.configure(text="Add PDFs")
            self.pdf_up_btn.configure(state="normal")
            self.pdf_down_btn.configure(state="normal")

        if self._pdf_files and not self._custom_pdf_output:
            self.pdf_output_var.set(self._default_pdf_output_for(self._pdf_files))
        self._refresh_pdf_preview()

    def _on_pdf_mode_changed(self, _mode: str):
        self._pdf_files.clear()
        self._refresh_pdf_listbox()
        self._sync_pdf_mode_ui()
        self._on_setting_changed()

    def _refresh_pdf_listbox(self):
        self.pdf_listbox.delete(0, "end")
        for idx, path in enumerate(self._pdf_files, start=1):
            self.pdf_listbox.insert("end", f"{idx}. {os.path.basename(path)}  ({path})")
        if self._pdf_files:
            self.pdf_listbox.selection_set(0)
        self._refresh_pdf_preview()

    def _browse_pdf_inputs(self):
        mode = self.pdf_mode_var.get()
        if mode == "Split / Extract Pages":
            path = filedialog.askopenfilename(
                title="Select PDF to Split / Extract",
                filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
            )
            if path:
                self._pdf_files = [path]
                self._refresh_pdf_listbox()
                if not self._custom_pdf_output:
                    self.pdf_output_var.set(self._default_pdf_output_for(self._pdf_files))
                self._append_log(f"Selected PDF: {os.path.basename(path)}", "INFO")
        elif mode == "Images to PDF":
            paths = filedialog.askopenfilenames(
                title="Select Images",
                filetypes=[
                    ("Image files", "*.png *.jpg *.jpeg *.webp *.bmp *.tiff"),
                    ("All files", "*.*"),
                ],
            )
            if paths:
                self._pdf_files.extend(paths)
                self._refresh_pdf_listbox()
                if not self._custom_pdf_output:
                    self.pdf_output_var.set(self._default_pdf_output_for(self._pdf_files))
                self._append_log(f"Added {len(paths)} image(s).", "INFO")
        else:
            paths = filedialog.askopenfilenames(
                title="Select PDFs to Merge",
                filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
            )
            if paths:
                self._pdf_files.extend(paths)
                self._refresh_pdf_listbox()
                if not self._custom_pdf_output:
                    self.pdf_output_var.set(self._default_pdf_output_for(self._pdf_files))
                self._append_log(f"Added {len(paths)} PDF(s).", "INFO")

    def _move_pdf_item(self, delta: int):
        sel = self.pdf_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        new_idx = idx + delta
        if new_idx < 0 or new_idx >= len(self._pdf_files):
            return
        self._pdf_files[idx], self._pdf_files[new_idx] = (
            self._pdf_files[new_idx],
            self._pdf_files[idx],
        )
        self._refresh_pdf_listbox()
        self.pdf_listbox.selection_clear(0, "end")
        self.pdf_listbox.selection_set(new_idx)
        self._refresh_pdf_preview()
        if not self._custom_pdf_output:
            self.pdf_output_var.set(self._default_pdf_output_for(self._pdf_files))

    def _clear_pdf_files(self):
        self._pdf_files.clear()
        self._refresh_pdf_listbox()
        if not self._custom_pdf_output:
            self.pdf_output_var.set("")

    def _default_pdf_output_for(self, input_paths: list[str]) -> str:
        default_dir = os.path.abspath(self._last_pdf_dir or DEFAULT_PDF_DIR)
        return build_pdf_output_path(self.pdf_mode_var.get(), input_paths, None, default_dir)

    def _on_pdf_output_manual_edit(self, _event=None):
        self._custom_pdf_output = bool(self.pdf_output_var.get().strip())
        self._persist_last_settings()

    def _browse_pdf_output(self):
        current_out = self.pdf_output_var.get().strip()
        if current_out:
            initial_dir = os.path.dirname(current_out) or self._last_pdf_dir
            initial_file = os.path.basename(current_out)
        elif self._pdf_files:
            suggested = self._default_pdf_output_for(self._pdf_files)
            initial_dir = os.path.dirname(suggested)
            initial_file = os.path.basename(suggested)
        else:
            initial_dir = self._last_pdf_dir
            initial_file = "output.pdf"

        os.makedirs(initial_dir, exist_ok=True)
        path = filedialog.asksaveasfilename(
            title="Save PDF As",
            initialdir=initial_dir,
            initialfile=initial_file,
            defaultextension=".pdf",
            filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
        )
        if path:
            self.pdf_output_var.set(path)
            self._last_pdf_dir = os.path.dirname(os.path.abspath(path))
            self._custom_pdf_output = True
            self._persist_last_settings(immediate=True)
            self._append_log(f"Output PDF: {path}", "INFO")

    def _on_compress_input_changed(self):
        if self._loading_config:
            return
        if self._probe_timer_id is not None:
            try:
                self.after_cancel(self._probe_timer_id)
            except Exception:
                pass
            self._probe_timer_id = None

        raw = self.compress_input_var.get().strip().strip('"')
        if not raw or not os.path.isfile(raw):
            self._input_size_mb = None
            self._input_duration_s = None
            self._input_height = None
            self._input_has_audio = None
            self._last_probed_path = None
            self._clear_video_preview("No frame preview")
            if not raw:
                self.meta_label.configure(text="No file selected", text_color="#7f8b9b")
            self._refresh_size_estimate()
            return

        if not self._custom_compress_output:
            self.compress_output_var.set(self._default_compress_output_for(raw))

        def _run_probe():
            self._probe_timer_id = None
            if os.path.normcase(raw) != os.path.normcase(self._last_probed_path or ""):
                self._update_input_metadata(raw, log_selection=False)
            else:
                self._refresh_size_estimate()

        self._probe_timer_id = self.after(200, _run_probe)

    def _on_bg_input_changed(self):
        if self._loading_config:
            return
        raw = self.bg_input_var.get().strip().strip('"')
        if raw and os.path.isfile(raw):
            if not self._custom_bg_output:
                self.bg_output_var.set(self._default_bg_output_for(raw))
            self._set_bg_preview(raw)
        elif not raw:
            self._set_bg_preview(None, "No image selected")

    def _persist_last_settings(self, immediate: bool = False):
        if self._loading_config:
            return
        if self._save_timer_id is not None:
            try:
                self.after_cancel(self._save_timer_id)
            except Exception:
                pass
            self._save_timer_id = None

        def _do_save():
            self._save_timer_id = None
            if self._loading_config:
                return
            self._config_data["last_settings"] = self._collect_current_settings()
            self._flush_config()

        if immediate:
            _do_save()
        else:
            if hasattr(self, "autosave_label"):
                self.autosave_label.configure(text="Saving...", text_color="#8ab4f8")
            self._save_timer_id = self.after(200, _do_save)

    def _on_setting_changed(self):
        if self._loading_config:
            return
        self._refresh_size_estimate()
        self._persist_last_settings()

    def _on_gpu_or_hevc_toggled(self):
        if self._loading_config:
            return
        self._sync_codec_options()
        self._on_setting_changed()

    def _apply_theme_variant(self, state: str):
        if state == "done":
            self.prog_card.configure(border_color=DONE_COLOR)
            self.progress_bar.configure(progress_color=DONE_COLOR)
            self.status_label.configure(
                text_color=DONE_TEXT, font=ctk.CTkFont(size=12, weight="bold")
            )
            self.pct_label.configure(text_color=DONE_TEXT)
            self.open_folder_btn.configure(fg_color=DONE_COLOR, hover_color=DONE_HOVER)
        elif state == "error":
            self.prog_card.configure(border_color=ERR_COLOR)
            self.progress_bar.configure(progress_color=ERR_COLOR)
            self.status_label.configure(
                text_color=ERR_TEXT, font=ctk.CTkFont(size=12, weight="bold")
            )
            self.pct_label.configure(text_color=ERR_TEXT)
            self.open_folder_btn.configure(fg_color="#2a313c", hover_color="#363f4d")
        else:
            self.prog_card.configure(border_color=DEFAULT_BORDER)
            self.progress_bar.configure(progress_color=DEFAULT_ACCENT)
            self.status_label.configure(text_color="#e6edf3", font=ctk.CTkFont(size=12))
            self.pct_label.configure(text_color="#8e99a8")
            self.open_folder_btn.configure(fg_color="#2a313c", hover_color="#363f4d")

    def _refresh_size_estimate(self):
        if self._input_duration_s is None or self._input_duration_s <= 0:
            self.estimate_label.configure(text="— MB", text_color="#8e99a8")
            return

        try:
            target_mb = float(self.target_mb_var.get().strip())
            if target_mb <= 0:
                raise ValueError
        except ValueError:
            self.estimate_label.configure(text="Invalid MB", text_color=ERR_TEXT)
            return

        if (
            self._input_size_mb is not None
            and not self.force_var.get()
            and self._input_size_mb <= target_mb
        ):
            self.estimate_label.configure(
                text=f"~{self._input_size_mb:.2f} MB (skip; already <= {target_mb:g} MB)",
                text_color="#8e99a8",
            )
            return

        total_kbps = (target_mb * 8192 * 0.95) / self._input_duration_s
        has_audio = True if self._input_has_audio is None else self._input_has_audio
        audio_kbps = 0 if not has_audio else (128 if total_kbps > 256 else 64)
        video_kbps = int(total_kbps - audio_kbps)

        if video_kbps < 50:
            self.estimate_label.configure(
                text=f"Too small ({video_kbps}k video)",
                text_color=ERR_TEXT,
            )
            return

        res_suffix = ""
        if self._input_height is not None:
            max_h = (
                None
                if self.max_height_var.get() == "Auto"
                else int(self.max_height_var.get())
            )
            eff_h = resolve_target_height(
                self._input_height,
                video_kbps,
                self.hevc_var.get(),
                max_h,
                self.auto_scale_var.get(),
            )
            res_suffix = (
                f" • {self._input_height}p->{eff_h}p"
                if eff_h < self._input_height
                else f" • {eff_h}p"
            )

        self.estimate_label.configure(
            text=f"~{target_mb:.1f} MB ({video_kbps}k v / {audio_kbps}k a{res_suffix})",
            text_color="#8ab4f8",
        )

    def _toggle_accordion(self):
        self._accordion_open = not self._accordion_open
        if self._accordion_open:
            self.accordion_btn.configure(text="▾  Hide Options")
            self.accordion_body.pack(fill="x", padx=14, pady=(0, 12))
        else:
            self.accordion_btn.configure(text="▸  More Options")
            self.accordion_body.pack_forget()

    def _test_encoder(self, codec: str) -> bool:
        if not self.ffmpeg_bin:
            return False
        res = subprocess.run(
            [
                self.ffmpeg_bin,
                "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1",
                "-frames:v", "1",
                "-c:v", codec,
                "-f", "null", "-",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return res.returncode == 0

    def _detect_capabilities(self):
        def _probe():
            try:
                self.ffmpeg_bin = find_binary("ffmpeg")
                self.ffprobe_bin = find_binary("ffprobe")
            except Exception as exc:
                self._append_log(f"FFmpeg not found: {exc}", "ERR")
                self.after(0, lambda: self.gpu_badge.configure(text="GPU: N/A", text_color="#f28b82"))
                self.after(0, lambda: self.hevc_badge.configure(text="HEVC: N/A", text_color="#f28b82"))
                self.after(0, lambda: self.gpu_chk.configure(state="disabled"))
                self.after(0, lambda: self.hevc_chk.configure(state="disabled"))
                return

            self.has_libx265 = self._test_encoder("libx265")
            for use_hevc in (False, True):
                prefix = "hevc" if use_hevc else "h264"
                found = None
                for vendor in ("nvenc", "amf", "qsv"):
                    codec = f"{prefix}_{vendor}"
                    if self._test_encoder(codec):
                        found = (vendor, codec)
                        break
                self.gpu_encoders[use_hevc] = found

            h264_gpu = self.gpu_encoders[False]
            hevc_gpu = self.gpu_encoders[True]
            gpu_summary = f"{h264_gpu[0].upper()} ({h264_gpu[1]})" if h264_gpu else "None"
            hevc_summary = (
                f"{hevc_gpu[1]}" if hevc_gpu else ("libx265" if self.has_libx265 else "None")
            )
            self._append_log(f"Encoders: GPU H.264={gpu_summary}, HEVC={hevc_summary}", "INFO")
            self._capabilities_ready = True
            self.after(0, self._apply_capability_restrictions)

            current_in = self.compress_input_var.get().strip().strip('"')
            if current_in and os.path.isfile(current_in):
                self.after(
                    0, lambda p=current_in: self._update_input_metadata(p, log_selection=False)
                )

        threading.Thread(target=_probe, daemon=True).start()

    def _apply_capability_restrictions(self):
        prev_loading = self._loading_config
        self._loading_config = True
        try:
            hevc_supported = self.has_libx265 or (self.gpu_encoders[True] is not None)
            if not hevc_supported:
                self.hevc_var.set(False)
                self.hevc_chk.configure(state="disabled")
                self.hevc_badge.configure(text="HEVC: Unsupported", text_color="#8e99a8")
            else:
                self.hevc_chk.configure(state="normal")
                self.hevc_badge.configure(text="HEVC: Supported", text_color="#81c995")
        finally:
            self._loading_config = prev_loading

        self._sync_codec_options()

    def _sync_codec_options(self):
        prev_loading = self._loading_config
        self._loading_config = True
        try:
            use_hevc = self.hevc_var.get()

            if use_hevc and not self.has_libx265 and self.gpu_encoders[True] is not None:
                self.gpu_var.set(True)

            available_gpu = self.gpu_encoders[use_hevc]
            if available_gpu is None:
                self.gpu_var.set(False)
                self.gpu_chk.configure(state="disabled")
                self.gpu_badge.configure(text="GPU: Unsupported", text_color="#8e99a8")
            else:
                self.gpu_chk.configure(state="normal")
                vendor, codec = available_gpu
                if self.gpu_var.get():
                    self.gpu_badge.configure(
                        text=f"GPU: {vendor.upper()} ({codec})", text_color="#8ab4f8"
                    )
                else:
                    self.gpu_badge.configure(
                        text=f"GPU: {vendor.upper()} (Off)", text_color="#b8c2cf"
                    )
        finally:
            self._loading_config = prev_loading
        self._refresh_size_estimate()

    def _default_compress_output_for(self, input_path: str) -> str:
        stem = os.path.splitext(os.path.basename(input_path))[0]
        default_dir = os.path.abspath(self._last_compress_dir or DEFAULT_COMPRESS_DIR)
        return os.path.join(default_dir, f"{stem}_compressed.mp4")

    def _default_bg_output_for(self, input_path: str) -> str:
        default_dir = os.path.abspath(self._last_bg_dir or DEFAULT_BG_DIR)
        return build_bg_output_path(os.path.abspath(input_path), None, default_dir)

    def _on_compress_output_manual_edit(self, _event=None):
        self._custom_compress_output = bool(self.compress_output_var.get().strip())
        self._persist_last_settings()

    def _on_bg_output_manual_edit(self, _event=None):
        self._custom_bg_output = bool(self.bg_output_var.get().strip())
        self._persist_last_settings()

    def _update_input_metadata(self, path: str, log_selection: bool = True):
        if not os.path.isfile(path):
            return
        size_mb = os.path.getsize(path) / (1024 * 1024)
        self._input_size_mb = size_mb
        self._last_probed_path = path

        if self.ffprobe_bin:
            try:
                duration, has_audio, height = probe_video(os.path.abspath(path), self.ffprobe_bin)
                self._input_duration_s = duration
                self._input_has_audio = has_audio
                self._input_height = height
                audio_str = "Audio" if has_audio else "Silent"
                info = (
                    f"{os.path.basename(path)}\n"
                    f"{size_mb:.2f} MB  •  {duration:.1f}s  •  {height}p  •  {audio_str}"
                )
                self.meta_label.configure(text=info, text_color="#a8b4c4")
                if log_selection:
                    self._append_log(f"Input: {os.path.basename(path)} ({info})", "INFO")
                self._refresh_size_estimate()
                self._grab_video_frame_async(path, duration)
                return
            except Exception:
                pass

        self._input_duration_s = None
        self._input_has_audio = None
        self._input_height = None
        self.meta_label.configure(
            text=f"{os.path.basename(path)}\n{size_mb:.2f} MB", text_color="#a8b4c4"
        )
        self._refresh_size_estimate()
        self._grab_video_frame_async(path, None)

    def _browse_compress_input(self):
        path = filedialog.askopenfilename(
            title="Select Video",
            filetypes=[("Video files", "*.mp4 *.mkv *.mov *.avi *.webm"), ("All files", "*.*")],
        )
        if path:
            self.compress_input_var.set(path)
            if not self._custom_compress_output:
                self.compress_output_var.set(self._default_compress_output_for(path))
            self._update_input_metadata(path, log_selection=True)

    def _browse_compress_output(self):
        current_out = self.compress_output_var.get().strip()
        in_path = self.compress_input_var.get().strip()

        if current_out:
            initial_dir = os.path.dirname(current_out) or self._last_compress_dir
            initial_file = os.path.basename(current_out)
        elif in_path:
            suggested = self._default_compress_output_for(in_path)
            initial_dir = os.path.dirname(suggested)
            initial_file = os.path.basename(suggested)
        else:
            initial_dir = self._last_compress_dir
            initial_file = "output_compressed.mp4"

        os.makedirs(initial_dir, exist_ok=True)
        path = filedialog.asksaveasfilename(
            title="Save Output As",
            initialdir=initial_dir,
            initialfile=initial_file,
            defaultextension=".mp4",
            filetypes=[("MP4 files", "*.mp4"), ("All files", "*.*")],
        )
        if path:
            self.compress_output_var.set(path)
            self._last_compress_dir = os.path.dirname(os.path.abspath(path))
            self._custom_compress_output = True
            self._persist_last_settings(immediate=True)
            self._append_log(f"Output: {path}", "INFO")

    def _browse_bg_input(self):
        path = filedialog.askopenfilename(
            title="Select Image",
            filetypes=[
                ("Image files", "*.png *.jpg *.jpeg *.webp *.bmp *.tiff"),
                ("All files", "*.*"),
            ],
        )
        if path:
            self.bg_input_var.set(path)
            if not self._custom_bg_output:
                self.bg_output_var.set(self._default_bg_output_for(path))
            self._set_bg_preview(path)
            self._append_log(f"Image: {os.path.basename(path)}", "INFO")

    def _browse_bg_output(self):
        current_out = self.bg_output_var.get().strip()
        in_path = self.bg_input_var.get().strip()

        if current_out:
            initial_dir = os.path.dirname(current_out) or self._last_bg_dir
            initial_file = os.path.basename(current_out)
        elif in_path:
            suggested = self._default_bg_output_for(in_path)
            initial_dir = os.path.dirname(suggested)
            initial_file = os.path.basename(suggested)
        else:
            initial_dir = self._last_bg_dir
            initial_file = "output_nobg.png"

        os.makedirs(initial_dir, exist_ok=True)
        path = filedialog.asksaveasfilename(
            title="Save Image As",
            initialdir=initial_dir,
            initialfile=initial_file,
            defaultextension=".png",
            filetypes=[("PNG files", "*.png"), ("WebP files", "*.webp"), ("All files", "*.*")],
        )
        if path:
            self.bg_output_var.set(path)
            self._last_bg_dir = os.path.dirname(os.path.abspath(path))
            self._custom_bg_output = True
            self._persist_last_settings(immediate=True)
            self._append_log(f"Output: {path}", "INFO")

    def _open_output_folder(self):
        tool = self.tool_var.get()
        if tool == "Remove BG":
            out_val = self.bg_output_var.get().strip()
            fallback = self._last_bg_dir
        elif tool == "PDF Tools":
            out_val = self.pdf_output_var.get().strip()
            fallback = self._last_pdf_dir
        else:
            out_val = self.compress_output_var.get().strip()
            fallback = self._last_compress_dir

        folder = os.path.dirname(os.path.abspath(out_val)) if out_val else fallback
        os.makedirs(folder, exist_ok=True)
        if os.name == "nt":
            os.startfile(folder)  # type: ignore[attr-defined]

    def _clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def _append_log(self, text: str, level: str = "INFO"):
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] [{level:<4}] {text}\n"

        def _write():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", line)
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        self.after(0, _write)

    def _on_progress(self, label: str, fraction: float):
        clamped = min(max(fraction, 0.0), 1.0)
        pct = int(round(clamped * 100))

        def _update():
            self.progress_bar.configure(mode="determinate")
            self.progress_bar.set(clamped)
            self.status_label.configure(text=label)
            self.pct_label.configure(text=f"{pct}%")

        self.after(0, _update)

    def _request_cancel(self):
        self._cancel_requested = True
        self._append_log("Stopping after current step...", "WARN")

    def _start_active_tool(self):
        tool = self.tool_var.get()
        if tool == "Remove BG":
            self._start_bg_removal()
        elif tool == "PDF Tools":
            self._start_pdf_tool()
        else:
            self._start_compression()

    def _start_compression(self):
        input_path = self.compress_input_var.get().strip().strip('"')
        if not input_path or not os.path.isfile(input_path):
            messagebox.showerror("Invalid Input", "Select a valid input video file.")
            return

        try:
            target_mb = float(self.target_mb_var.get().strip())
            if target_mb <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Invalid Target Size", "Target MB must be greater than 0.")
            return

        output_path = self.compress_output_var.get().strip() or None
        self._last_compress_dir = (
            os.path.dirname(os.path.abspath(output_path))
            if output_path
            else DEFAULT_COMPRESS_DIR
        )
        self._persist_last_settings(immediate=True)

        max_height = None if self.max_height_var.get() == "Auto" else int(self.max_height_var.get())
        threads = None if self.threads_var.get() == "Auto" else int(self.threads_var.get())

        self._cancel_requested = False
        self.run_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self._apply_theme_variant("default")
        self._on_progress("Starting...", 0.0)
        self._append_log(f"Target: {target_mb} MB | Preset: {self.preset_var.get()}", "INFO")

        def _run():
            out_stream = _LogStream(self._append_log)
            err_stream = _LogStream(lambda msg, _lvl: self._append_log(msg, "WARN"))
            old_stdout, old_stderr = sys.stdout, sys.stderr
            sys.stdout, sys.stderr = out_stream, err_stream
            try:
                compress_to_target_size(
                    input_path=input_path,
                    target_mb=target_mb,
                    output_path=output_path,
                    output_dir=self._last_compress_dir,
                    preset=self.preset_var.get(),
                    use_gpu=self.gpu_var.get(),
                    use_hevc=self.hevc_var.get(),
                    max_height=max_height,
                    auto_scale=self.auto_scale_var.get(),
                    threads=threads,
                    force=self.force_var.get(),
                    progress_callback=self._on_progress,
                )
                out_stream.flush()
                err_stream.flush()
                self._on_progress("Completed", 1.0)
                self.after(0, lambda: self._apply_theme_variant("done"))
                self._append_log("Done.", "OK")
            except Exception as exc:
                out_stream.flush()
                err_stream.flush()
                self._on_progress("Failed", 0.0)
                self.after(0, lambda: self._apply_theme_variant("error"))
                self._append_log(str(exc), "ERR")
                self.after(0, lambda e=exc: messagebox.showerror("Error", str(e)))
            finally:
                sys.stdout, sys.stderr = old_stdout, old_stderr
                self.after(0, self._reset_buttons)

        self._worker_thread = threading.Thread(target=_run, daemon=True)
        self._worker_thread.start()

    def _start_bg_removal(self):
        input_path = self.bg_input_var.get().strip().strip('"')
        if not input_path or not os.path.isfile(input_path):
            messagebox.showerror("Invalid Input", "Select a valid image file.")
            return

        output_path = self.bg_output_var.get().strip() or None
        self._last_bg_dir = (
            os.path.dirname(os.path.abspath(output_path)) if output_path else DEFAULT_BG_DIR
        )
        self._persist_last_settings(immediate=True)

        model = self.bg_model_var.get()
        alpha_matting = bool(self.bg_matting_var.get())
        force = bool(self.bg_force_var.get())
        color_choice = self.bg_color_var.get()
        bg_color = None if color_choice == "Transparent" else color_choice

        self._cancel_requested = False
        self.run_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self._apply_theme_variant("default")
        self._on_progress("Starting...", 0.0)
        self._append_log(
            f"Remove BG -> Model: {model} (first run may download weights)",
            "INFO",
        )

        def _run():
            out_stream = _LogStream(self._append_log)
            err_stream = _LogStream(lambda msg, _lvl: self._append_log(msg, "WARN"))
            old_stdout, old_stderr = sys.stdout, sys.stderr
            sys.stdout, sys.stderr = out_stream, err_stream
            try:
                saved_path = remove_image_background(
                    input_path=input_path,
                    output_path=output_path,
                    output_dir=self._last_bg_dir,
                    model=model,
                    alpha_matting=alpha_matting,
                    bg_color=bg_color,
                    force=force,
                    progress_callback=self._on_progress,
                )
                out_stream.flush()
                err_stream.flush()
                self._on_progress("Completed", 1.0)
                self.after(0, lambda: self._apply_theme_variant("done"))
                self.after(
                    0,
                    lambda p=saved_path: self._set_bg_preview(
                        p, f"Output preview: {os.path.basename(p)}"
                    ),
                )
                self._append_log("Done.", "OK")
            except Exception as exc:
                out_stream.flush()
                err_stream.flush()
                self._on_progress("Failed", 0.0)
                self.after(0, lambda: self._apply_theme_variant("error"))
                self._append_log(str(exc), "ERR")
                self.after(0, lambda e=exc: messagebox.showerror("Error", str(e)))
            finally:
                sys.stdout, sys.stderr = old_stdout, old_stderr
                self.after(0, self._reset_buttons)

        self._worker_thread = threading.Thread(target=_run, daemon=True)
        self._worker_thread.start()

    def _start_pdf_tool(self):
        mode = self.pdf_mode_var.get()
        files = list(self._pdf_files)
        if not files:
            messagebox.showerror("No Files Selected", "Add one or more input files first.")
            return

        output_path = self.pdf_output_var.get().strip() or None
        self._last_pdf_dir = (
            os.path.dirname(os.path.abspath(output_path)) if output_path else DEFAULT_PDF_DIR
        )
        self._persist_last_settings(immediate=True)
        force = bool(self.pdf_force_var.get())
        page_ranges = self.pdf_ranges_var.get().strip()

        self._cancel_requested = False
        self.run_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self._apply_theme_variant("default")
        self._on_progress("Starting...", 0.0)
        self._append_log(f"PDF Tools -> {mode} ({len(files)} file(s))", "INFO")

        def _run():
            out_stream = _LogStream(self._append_log)
            err_stream = _LogStream(lambda msg, _lvl: self._append_log(msg, "WARN"))
            old_stdout, old_stderr = sys.stdout, sys.stderr
            sys.stdout, sys.stderr = out_stream, err_stream
            try:
                if mode == "Merge PDFs":
                    merge_pdfs(
                        input_paths=files,
                        output_path=output_path,
                        output_dir=self._last_pdf_dir,
                        force=force,
                        progress_callback=self._on_progress,
                    )
                elif mode == "Split / Extract Pages":
                    split_extract_pdf(
                        input_path=files[0],
                        page_ranges=page_ranges,
                        output_path=output_path,
                        output_dir=self._last_pdf_dir,
                        force=force,
                        progress_callback=self._on_progress,
                    )
                else:
                    images_to_pdf(
                        image_paths=files,
                        output_path=output_path,
                        output_dir=self._last_pdf_dir,
                        force=force,
                        progress_callback=self._on_progress,
                    )
                out_stream.flush()
                err_stream.flush()
                self._on_progress("Completed", 1.0)
                self.after(0, lambda: self._apply_theme_variant("done"))
                self._append_log("Done.", "OK")
            except Exception as exc:
                out_stream.flush()
                err_stream.flush()
                self._on_progress("Failed", 0.0)
                self.after(0, lambda: self._apply_theme_variant("error"))
                self._append_log(str(exc), "ERR")
                self.after(0, lambda e=exc: messagebox.showerror("Error", str(e)))
            finally:
                sys.stdout, sys.stderr = old_stdout, old_stderr
                self.after(0, self._reset_buttons)

        self._worker_thread = threading.Thread(target=_run, daemon=True)
        self._worker_thread.start()

    def _reset_buttons(self):
        self.run_btn.configure(state="normal")
        self.cancel_btn.configure(state="disabled")


if __name__ == "__main__":
    app = MediaUtilitiesGUI()
    app.mainloop()