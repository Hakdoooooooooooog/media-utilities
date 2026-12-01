from collections.abc import Callable
import os
import tkinter as tk
from tkinter import filedialog
import customtkinter as ctk

from builders.compress_video.compress import (
    NVENC_PRESET_MAP,
    OUTPUT_FORMATS,
    UTILIZATION_MODES,
    choose_auto_audio_kbps,
    probe_video,
    resolve_target_height,
)
from shared.config_store import DEFAULT_SETTINGS, VALID_AUDIO_BITRATES, VALID_MAX_FPS
from shared.quick_io import VIDEO_EXTS
from shared.validators import (
    dedupe_and_filter_files,
    sanitize_filename,
    sanitize_output_dir_path,
    sanitize_output_file_path,
    validate_positive_float,
    validate_writable_dir,
)
from shared.ui_styles import (
    BORDER_SUBTLE,
    ENTRY_STYLE,
    ERR_TEXT,
    FONT_MICRO,
    FONT_SECTION,
    FONT_SMALL,
    FONT_SMALL_BOLD,
    INPUT_BG,
    MENU_STYLE,
    SMALL_BTN_STYLE,
    SURFACE_ALT,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    make_card,
)

QUICK_MB_PRESETS = ("8", "25", "50", "100")
FORMAT_LABELS = [f.upper() for f in OUTPUT_FORMATS]
MAX_HEIGHT_OPTIONS = ["Auto", "2160", "1080", "720", "480", "360"]

def _compute_smart_presets(size_mb: float | None) -> list[int]:
    """Returns 4 friendly target-MB presets scaled to the input video's file size."""
    if size_mb is None or size_mb <= 0:
        return [8, 25, 50, 100]
    if size_mb <= 15:
        return [2, 4, 6, 10]
    if size_mb <= 35:
        return [5, 8, 15, 25]
    if size_mb <= 75:
        return [8, 15, 25, 50]
    if size_mb <= 160:
        return [8, 25, 50, 100]
    if size_mb <= 400:
        return [25, 50, 100, 200]
    if size_mb <= 900:
        return [50, 100, 250, 500]
    if size_mb <= 2000:
        return [100, 250, 500, 1000]
    # Very large (> 2 GB) files: snap 15%, 30%, 50%, 70% to clean 100 MB steps
    steps = []
    for ratio in (0.15, 0.30, 0.50, 0.70):
        val = max(100, int(round((size_mb * ratio) / 100.0) * 100))
        if val not in steps:
            steps.append(val)
    while len(steps) < 4:
        steps.append(steps[-1] + 250)
    return steps[:4]


class CompressVideoPanel(ctk.CTkFrame):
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
        self._accordion_open = False
        self._suppress = False
        self._probe_timer: str | None = None
        self._last_probed: str | None = None
        self._capabilities_ready = False
        self.queued_files: list[str] = []

        self._size_mb: float | None = None
        self._duration_s: float | None = None
        self._height: int | None = None
        self._has_audio: bool | None = None

        self.ffprobe_bin: str | None = None
        self.has_libx265 = False
        self.gpu_encoders: dict[bool, tuple[str, str] | None] = {False: None, True: None}
        self._badges = None
        self._pre_webm_codec: tuple[bool, bool] | None = None

        self._init_vars()
        self._build()
        self._bind_traces()
        self.refresh_estimate()

    def _init_vars(self):
        self.input_var = tk.StringVar()
        self.output_var = tk.StringVar()
        self.target_mb_var = tk.StringVar(value=DEFAULT_SETTINGS["target_mb"])
        self.output_format_var = tk.StringVar(value=DEFAULT_SETTINGS["output_format"])
        self.preset_var = tk.StringVar(value=DEFAULT_SETTINGS["preset"])
        self.max_height_var = tk.StringVar(value=DEFAULT_SETTINGS["max_height"])
        self.max_fps_var = tk.StringVar(value=DEFAULT_SETTINGS["max_fps"])
        self.audio_bitrate_var = tk.StringVar(value=DEFAULT_SETTINGS["audio_bitrate"])
        self.threads_var = tk.StringVar(value=DEFAULT_SETTINGS["threads"])
        self.utilization_var = tk.StringVar(value=DEFAULT_SETTINGS["utilization"])
        self.gpu_var = tk.BooleanVar(value=DEFAULT_SETTINGS["use_gpu"])
        self.hevc_var = tk.BooleanVar(value=DEFAULT_SETTINGS["use_hevc"])
        self.auto_scale_var = tk.BooleanVar(value=DEFAULT_SETTINGS["auto_scale"])
        self.force_var = tk.BooleanVar(value=DEFAULT_SETTINGS["force"])

    def _thread_options(self) -> list[str]:
        cpus = os.cpu_count() or 4
        return ["Auto"] + [str(n) for n in (2, 4, 6, 8, 12, 16) if n <= cpus]

    def selected_output_format(self) -> str:
        fmt = self.output_format_var.get().strip().lower()
        return fmt if fmt in OUTPUT_FORMATS else "mp4"

    def selected_max_fps(self) -> int | None:
        raw = self.max_fps_var.get().strip()
        if raw == "Original":
            return None
        if raw.startswith("Auto"):
            return 60
        try:
            return int(raw)
        except ValueError:
            return 60

    def selected_audio_option(self) -> tuple[int | None, bool]:
        """Returns (audio_kbps_or_None, mute_audio)."""
        raw = self.audio_bitrate_var.get().strip()
        if raw == "Mute":
            return 0, True
        if raw == "Auto":
            return None, False
        digits = raw.lower().rstrip("k")
        try:
            return int(digits), False
        except ValueError:
            return None, False

    def _build(self):
        # 1. Source & Output card
        files_card = make_card(self, pady=(0, 10))

        in_hdr = ctk.CTkFrame(files_card, fg_color="transparent")
        in_hdr.pack(fill="x", padx=14, pady=(12, 4))
        in_lbl = ctk.CTkLabel(in_hdr, text="Source Video", font=FONT_SECTION, text_color=TEXT_PRIMARY, anchor="w")
        in_lbl.pack(side="left")
        self.meta_label = ctk.CTkLabel(in_hdr, text="Drop video(s) anywhere or browse", font=FONT_MICRO, text_color=TEXT_MUTED)
        self.meta_label.pack(side="left", padx=(10, 0))

        self.clear_queue_btn = ctk.CTkButton(
            in_hdr, text="Clear Batch", width=80, command=self._clear_queue, **SMALL_BTN_STYLE
        )

        in_row = ctk.CTkFrame(files_card, fg_color="transparent")
        in_row.pack(fill="x", padx=14, pady=(0, 10))
        in_entry = ctk.CTkEntry(
            in_row, textvariable=self.input_var,
            placeholder_text="Select or drop one or more video files (MP4 / MKV / MOV / WEBM / AVI)...",
            **ENTRY_STYLE,
        )
        in_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        browse_in = ctk.CTkButton(in_row, text="Browse", width=92, height=32, corner_radius=7, command=self._browse_input)
        browse_in.pack(side="right")
        self._add_tooltip([in_lbl, in_entry, browse_in], "Select one or multiple video files to compress.")

        out_hdr = ctk.CTkFrame(files_card, fg_color="transparent")
        out_hdr.pack(fill="x", padx=14, pady=(0, 4))
        out_lbl = ctk.CTkLabel(out_hdr, text="Output", font=FONT_SECTION, text_color=TEXT_PRIMARY, anchor="w")
        out_lbl.pack(side="left")
        self.output_hint_label = ctk.CTkLabel(
            out_hdr,
            text=f"defaults to compressed/<name>_compressed.{self.selected_output_format()}",
            font=FONT_MICRO,
            text_color=TEXT_MUTED,
        )
        self.output_hint_label.pack(side="left", padx=(8, 0))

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
        self._add_tooltip([out_lbl, self.output_entry, browse_out], "Output video path (or folder when batching).")

        # 2. Target Size & Encoding Options card
        opts_card = make_card(self, pady=(0, 4))

        top = ctk.CTkFrame(opts_card, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 10))

        t_lbl = ctk.CTkLabel(top, text="Target Size (MB)", font=FONT_SECTION, text_color=TEXT_PRIMARY)
        t_lbl.pack(side="left", padx=(0, 10))

        t_entry = ctk.CTkEntry(top, textvariable=self.target_mb_var, width=74, **ENTRY_STYLE)
        t_entry.pack(side="left", padx=(0, 8))
        self._add_tooltip([t_lbl, t_entry], "Target file size in MB (5% container buffer applied).")

        self._preset_chips: list[ctk.CTkButton] = []
        for preset_mb in QUICK_MB_PRESETS:
            chip = ctk.CTkButton(
                top,
                text=f"{preset_mb} MB",
                width=60,
                height=30,
                font=FONT_MICRO,
                fg_color=SURFACE_ALT,
                hover_color="#28313e",
                border_width=1,
                border_color=BORDER_SUBTLE,
                corner_radius=7,
                command=lambda v=preset_mb: self._set_target_preset(v),
            )
            chip.pack(side="left", padx=(0, 5))
            self._add_tooltip(chip, f"Quick-set target size to {preset_mb} MB.")
            self._preset_chips.append(chip)

        self.accordion_btn = ctk.CTkButton(
            top,
            text="▸  Advanced",
            width=106,
            height=30,
            anchor="center",
            font=FONT_SMALL,
            fg_color=SURFACE_ALT,
            hover_color="#28313e",
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=7,
            command=self._toggle_accordion,
        )
        self.accordion_btn.pack(side="right")

        # Clean full-width estimate strip
        est_strip = ctk.CTkFrame(opts_card, fg_color=INPUT_BG, border_width=1, border_color=BORDER_SUBTLE, corner_radius=7)
        est_strip.pack(fill="x", padx=14, pady=(0, 12))
        ctk.CTkLabel(est_strip, text="Estimated Output:", font=FONT_SMALL_BOLD, text_color=TEXT_SECONDARY).pack(
            side="left", padx=(10, 6), pady=7
        )
        self.estimate_label = ctk.CTkLabel(
            est_strip, text="Select a video to preview bitrate & resolution", font=FONT_SMALL, text_color=TEXT_MUTED, anchor="w"
        )
        self.estimate_label.pack(side="left", fill="x", expand=True, padx=(0, 10), pady=7)

        self.warn_label = ctk.CTkLabel(
            opts_card,
            text="",
            font=FONT_MICRO,
            text_color="#f59e0b",
            anchor="w",
            justify="left",
            wraplength=680,
        )
        self._warn_visible = False

        # Collapsible Advanced section (2 clean rows x 3 columns + toggles)
        self.accordion_body = ctk.CTkFrame(
            opts_card, fg_color=INPUT_BG, border_width=1, border_color=BORDER_SUBTLE, corner_radius=8
        )
        grid = ctk.CTkFrame(self.accordion_body, fg_color="transparent")
        grid.pack(fill="x", padx=10, pady=(10, 4))
        grid.columnconfigure((0, 1, 2), weight=1)

        # Row 0-1: Output Format | Preset | Max Height
        fmt_lbl = ctk.CTkLabel(grid, text="Output Format", font=FONT_SMALL, text_color=TEXT_SECONDARY)
        fmt_lbl.grid(row=0, column=0, padx=6, pady=(0, 3), sticky="w")
        fmt_menu = ctk.CTkOptionMenu(
            grid, values=FORMAT_LABELS, variable=self.output_format_var,
            command=lambda _v: self._on_format_changed(), **MENU_STYLE
        )
        fmt_menu.grid(row=1, column=0, padx=6, pady=(0, 8), sticky="ew")
        self._add_tooltip(
            [fmt_lbl, fmt_menu],
            "MP4 (universal), MKV (archival), MOV (Apple/editing), or WEBM (VP9 + Opus for web).",
        )

        ctk.CTkLabel(grid, text="Preset", font=FONT_SMALL, text_color=TEXT_SECONDARY).grid(
            row=0, column=1, padx=6, pady=(0, 3), sticky="w"
        )
        ctk.CTkOptionMenu(
            grid, values=list(NVENC_PRESET_MAP.keys()), variable=self.preset_var,
            command=lambda _v: self._on_change(), **MENU_STYLE
        ).grid(row=1, column=1, padx=6, pady=(0, 8), sticky="ew")

        ctk.CTkLabel(grid, text="Max Height", font=FONT_SMALL, text_color=TEXT_SECONDARY).grid(
            row=0, column=2, padx=6, pady=(0, 3), sticky="w"
        )
        ctk.CTkOptionMenu(
            grid, values=MAX_HEIGHT_OPTIONS, variable=self.max_height_var,
            command=lambda _v: self._on_change(), **MENU_STYLE
        ).grid(row=1, column=2, padx=6, pady=(0, 8), sticky="ew")

        # Row 2-3: Max FPS | Audio Bitrate | CPU Threads
        fps_lbl = ctk.CTkLabel(grid, text="Max FPS", font=FONT_SMALL, text_color=TEXT_SECONDARY)
        fps_lbl.grid(row=2, column=0, padx=6, pady=(0, 3), sticky="w")
        fps_menu = ctk.CTkOptionMenu(
            grid, values=list(VALID_MAX_FPS), variable=self.max_fps_var,
            command=lambda _v: self._on_change(), **MENU_STYLE
        )
        fps_menu.grid(row=3, column=0, padx=6, pady=(0, 6), sticky="ew")
        self._add_tooltip(
            [fps_lbl, fps_menu],
            "Cap frame rate (e.g. 30 fps saves significant bitrate on 60 fps clips; never upsamples).",
        )

        aud_lbl = ctk.CTkLabel(grid, text="Audio Bitrate", font=FONT_SMALL, text_color=TEXT_SECONDARY)
        aud_lbl.grid(row=2, column=1, padx=6, pady=(0, 3), sticky="w")
        aud_menu = ctk.CTkOptionMenu(
            grid, values=list(VALID_AUDIO_BITRATES), variable=self.audio_bitrate_var,
            command=lambda _v: self._on_change(), **MENU_STYLE
        )
        aud_menu.grid(row=3, column=1, padx=6, pady=(0, 6), sticky="ew")
        self._add_tooltip(
            [aud_lbl, aud_menu],
            "Stereo 48 kHz AAC (or Opus for WEBM). Choose Mute to strip audio and give 100% bitrate to video.",
        )

        cpus = os.cpu_count() or 4
        ctk.CTkLabel(grid, text=f"CPU Threads (max {cpus})", font=FONT_SMALL, text_color=TEXT_SECONDARY).grid(
            row=2, column=2, padx=6, pady=(0, 3), sticky="w"
        )
        ctk.CTkOptionMenu(
            grid, values=self._thread_options(), variable=self.threads_var,
            command=lambda _v: self._on_change(), **MENU_STYLE
        ).grid(row=3, column=2, padx=6, pady=(0, 6), sticky="ew")

        util_row = ctk.CTkFrame(self.accordion_body, fg_color="transparent")
        util_row.pack(fill="x", padx=16, pady=(2, 6))
        util_lbl = ctk.CTkLabel(util_row, text="CPU Utilization", font=FONT_SMALL, text_color=TEXT_SECONDARY)
        util_lbl.pack(side="left", padx=(0, 10))
        util_seg = ctk.CTkSegmentedButton(
            util_row,
            values=list(UTILIZATION_MODES),
            variable=self.utilization_var,
            command=lambda _v: self._on_change(),
            height=28,
            font=FONT_MICRO,
        )
        util_seg.pack(side="left")
        self._add_tooltip(
            [util_lbl, util_seg],
            "Balanced: keeps 2 threads free + Below Normal priority so PC stays snappy. Max Speed: all cores + Normal priority. Eco / Cool: half cores + Below Normal priority.",
        )

        toggles = ctk.CTkFrame(self.accordion_body, fg_color="transparent")
        toggles.pack(fill="x", padx=14, pady=(4, 12))

        self.gpu_chk = ctk.CTkCheckBox(toggles, text="Use GPU", variable=self.gpu_var, command=self._on_codec_toggle)
        self.gpu_chk.pack(side="left", padx=(0, 18))

        self.hevc_chk = ctk.CTkCheckBox(toggles, text="HEVC / H.265", variable=self.hevc_var, command=self._on_codec_toggle)
        self.hevc_chk.pack(side="left", padx=(0, 18))

        ctk.CTkCheckBox(toggles, text="Auto Downscale", variable=self.auto_scale_var, command=self._on_change).pack(
            side="left", padx=(0, 18)
        )
        ctk.CTkCheckBox(toggles, text="Force", variable=self.force_var, command=self._on_change).pack(side="left")

    def _set_target_preset(self, value: str):
        self.target_mb_var.set(value)
        self.refresh_estimate()

    def _update_preset_chips(self, size_mb: float | None):
        if not hasattr(self, "_preset_chips"):
            return
        vals = _compute_smart_presets(size_mb)
        for chip, mb_val in zip(self._preset_chips, vals):
            s_val = str(mb_val)
            chip.configure(
                text=f"{s_val} MB",
                command=lambda v=s_val: self._set_target_preset(v),
            )

    def _set_warning(self, message: str):
        if not hasattr(self, "warn_label"):
            return
        if message:
            self.warn_label.configure(text=message)
            if not self._warn_visible:
                if self._accordion_open:
                    self.warn_label.pack(before=self.accordion_body, fill="x", padx=16, pady=(0, 10))
                else:
                    self.warn_label.pack(fill="x", padx=16, pady=(0, 10))
                self._warn_visible = True
        elif self._warn_visible:
            self.warn_label.pack_forget()
            self._warn_visible = False

    def _bind_traces(self):
        for v in (
            self.target_mb_var, self.output_format_var, self.preset_var, self.max_height_var,
            self.max_fps_var, self.audio_bitrate_var, self.threads_var, self.utilization_var,
            self.gpu_var, self.hevc_var, self.auto_scale_var, self.force_var,
        ):
            v.trace_add("write", lambda *_a: None if self._suppress else self._on_change())
        for v in (
            self.target_mb_var, self.output_format_var, self.max_height_var,
            self.max_fps_var, self.audio_bitrate_var, self.auto_scale_var, self.force_var,
        ):
            v.trace_add("write", lambda *_a: self.refresh_estimate())
        self.input_var.trace_add("write", lambda *_a: self._on_input_changed())

    def _on_format_changed(self):
        fmt = self.selected_output_format()
        self.output_hint_label.configure(text=f"defaults to compressed/<name>_compressed.{fmt}")
        cur_out = self.output_var.get().strip()
        if cur_out and not self.queued_files and not os.path.isdir(cur_out):
            root, ext = os.path.splitext(cur_out)
            if ext.lower().lstrip(".") in OUTPUT_FORMATS:
                self._suppress = True
                try:
                    self.output_var.set(f"{root}.{fmt}")
                finally:
                    self._suppress = False
        if self._capabilities_ready:
            self.sync_codec_options()
        self.refresh_estimate()
        self._on_change()

    def load_files(self, paths: list[str], log_selection: bool = True):
        valid, dupes, invalid = dedupe_and_filter_files(paths, (), VIDEO_EXTS)
        if dupes or invalid:
            self._log(f"Filtered video selection (skipped {dupes} duplicate(s), {invalid} unsupported/empty).", "WARN")
        if not valid:
            return
        if len(valid) == 1:
            self._custom_output = False
            self.queued_files = []
            self.clear_queue_btn.pack_forget()
            self.input_var.set(valid[0])
            if not self._custom_output:
                self.output_var.set(self.default_output_for(valid[0]))
            self.probe_current(log_selection=log_selection)
        else:
            self.queued_files = valid
            self.clear_queue_btn.pack(side="right")
            total_mb = sum(os.path.getsize(p) for p in valid) / (1024 * 1024)
            self._suppress = True
            try:
                self.input_var.set(f"{len(valid)} videos queued ({os.path.basename(valid[0])}, ...)")
                if not self._custom_output:
                    self.output_var.set(os.path.abspath(self.last_dir or self.default_dir))
            finally:
                self._suppress = False
            self._size_mb = self._duration_s = self._height = self._has_audio = None
            avg_mb = total_mb / max(len(valid), 1)
            self._update_preset_chips(avg_mb)
            self.meta_label.configure(
                text=f"Batch: {len(valid)} videos • {total_mb:.1f} MB total", text_color="#60a5fa"
            )
            self.estimate_label.configure(
                text=f"{len(valid)} files -> ~{self.target_mb_var.get().strip()} MB each ({self.selected_output_format().upper()})",
                text_color="#60a5fa",
            )
            if log_selection:
                self._log(f"Queued {len(valid)} videos for batch compression.", "INFO")

    def _clear_queue(self):
        self.queued_files = []
        self._update_preset_chips(None)
        self.clear_queue_btn.pack_forget()
        self.input_var.set("")
        if not self._custom_output:
            self.output_var.set("")

    def apply_norm(self, norm: dict):
        self._suppress = True
        try:
            self.target_mb_var.set(norm["target_mb"])
            fmt_val = norm.get("output_format", "MP4")
            self.output_format_var.set(fmt_val if fmt_val in FORMAT_LABELS else "MP4")
            self.output_hint_label.configure(
                text=f"defaults to compressed/<name>_compressed.{self.selected_output_format()}"
            )
            self.preset_var.set(norm["preset"])
            self.max_height_var.set(norm["max_height"] if norm["max_height"] in MAX_HEIGHT_OPTIONS else "Auto")
            fps_val = norm.get("max_fps", "Auto (cap 60)")
            self.max_fps_var.set(fps_val if fps_val in VALID_MAX_FPS else "Auto (cap 60)")
            aud_val = norm.get("audio_bitrate", "Auto")
            self.audio_bitrate_var.set(aud_val if aud_val in VALID_AUDIO_BITRATES else "Auto")
            valid_t = self._thread_options()
            self.threads_var.set(norm["threads"] if norm["threads"] in valid_t else "Auto")
            util_v = norm.get("utilization", "Balanced")
            self.utilization_var.set(util_v if util_v in UTILIZATION_MODES else "Balanced")
            self.gpu_var.set(norm["use_gpu"])
            self.hevc_var.set(norm["use_hevc"])
            self.auto_scale_var.set(norm["auto_scale"])
            self.force_var.set(norm["force"])
            self.last_dir = norm["output_dir"]
            in_path = self.input_var.get().strip()
            if in_path and not self.queued_files and not self._custom_output:
                self.output_var.set(self.default_output_for(in_path))
        finally:
            self._suppress = False
        if self._capabilities_ready:
            self.sync_codec_options()
        self.refresh_estimate()

    def collect_dict(self) -> dict:
        out_dir = os.path.abspath(self.last_dir or self.default_dir)
        return {
            "target_mb": self.target_mb_var.get().strip() or DEFAULT_SETTINGS["target_mb"],
            "output_format": self.output_format_var.get(),
            "preset": self.preset_var.get(),
            "max_height": self.max_height_var.get(),
            "max_fps": self.max_fps_var.get(),
            "audio_bitrate": self.audio_bitrate_var.get(),
            "threads": self.threads_var.get(),
            "utilization": self.utilization_var.get(),
            "use_gpu": bool(self.gpu_var.get()),
            "use_hevc": bool(self.hevc_var.get()),
            "auto_scale": bool(self.auto_scale_var.get()),
            "force": bool(self.force_var.get()),
            "output_dir": out_dir,
        }

    def set_capabilities(self, ffprobe_bin: str | None, has_libx265: bool, gpu_encoders: dict, badges):
        self.ffprobe_bin = ffprobe_bin
        self.has_libx265 = has_libx265
        self.gpu_encoders = gpu_encoders
        self._badges = badges
        self._capabilities_ready = True

        if not ffprobe_bin:
            self.gpu_chk.configure(state="disabled")
            self.hevc_chk.configure(state="disabled")
            badges.set_unavailable()
            return

        self._suppress = True
        try:
            hevc_ok = self.has_libx265 or (self.gpu_encoders[True] is not None)
            if not hevc_ok:
                self.hevc_var.set(False)
                self.hevc_chk.configure(state="disabled")
                badges.set_hevc(False, False)
            else:
                self.hevc_chk.configure(state="normal")
                badges.set_hevc(True, False)
        finally:
            self._suppress = False

        self.sync_codec_options(badges)
        cur = self.input_var.get().strip().strip('"')
        if cur and not self.queued_files and os.path.isfile(cur):
            self.probe_current(log_selection=False)

    def sync_codec_options(self, badges=None):
        active_badges = badges or self._badges
        self._suppress = True
        try:
            is_webm = self.selected_output_format() == "webm"
            if is_webm:
                if self._pre_webm_codec is None and (self.gpu_var.get() or self.hevc_var.get()):
                    self._pre_webm_codec = (bool(self.gpu_var.get()), bool(self.hevc_var.get()))
                self.gpu_var.set(False)
                self.hevc_var.set(False)
                self.gpu_chk.configure(state="disabled")
                self.hevc_chk.configure(state="disabled")
                if active_badges:
                    avail_any = self.gpu_encoders.get(False) or self.gpu_encoders.get(True)
                    if avail_any is not None:
                        vendor, codec = avail_any
                        active_badges.set_gpu(f"{vendor.upper()} ({codec})", False)
                    else:
                        active_badges.set_gpu(None, False)
            else:
                if self._pre_webm_codec is not None:
                    prev_gpu, prev_hevc = self._pre_webm_codec
                    self._pre_webm_codec = None
                    self.gpu_var.set(prev_gpu)
                    self.hevc_var.set(prev_hevc)
                hevc_ok = self.has_libx265 or (self.gpu_encoders[True] is not None)
                self.hevc_chk.configure(state="normal" if hevc_ok else "disabled")
                if not hevc_ok:
                    self.hevc_var.set(False)
                use_hevc = self.hevc_var.get()
                if use_hevc and not self.has_libx265 and self.gpu_encoders[True] is not None:
                    self.gpu_var.set(True)
                avail = self.gpu_encoders.get(use_hevc)
                if avail is None:
                    self.gpu_var.set(False)
                    self.gpu_chk.configure(state="disabled")
                    if active_badges:
                        active_badges.set_gpu(None, False)
                else:
                    self.gpu_chk.configure(state="normal")
                    vendor, codec = avail
                    if active_badges:
                        active_badges.set_gpu(f"{vendor.upper()} ({codec})", bool(self.gpu_var.get()))
        finally:
            self._suppress = False
        self.refresh_estimate()

    def _on_codec_toggle(self):
        if self._suppress:
            return
        self.sync_codec_options()
        self._on_change()

    def _toggle_accordion(self):
        self._accordion_open = not self._accordion_open
        if self._accordion_open:
            self.accordion_btn.configure(text="▾  Advanced")
            self.accordion_body.pack(fill="x", padx=14, pady=(0, 12))
        else:
            self.accordion_btn.configure(text="▸  Advanced")
            self.accordion_body.pack_forget()

    def default_output_for(self, input_path: str) -> str:
        stem = sanitize_filename(os.path.splitext(os.path.basename(input_path))[0], fallback="video")
        ext = self.selected_output_format()
        return os.path.join(os.path.abspath(self.last_dir or self.default_dir), f"{stem}_compressed.{ext}")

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
        if self._probe_timer:
            try:
                self.after_cancel(self._probe_timer)
            except Exception:
                pass
            self._probe_timer = None

        raw = self.input_var.get().strip().strip('"')
        if not raw or not os.path.isfile(raw):
            self._size_mb = self._duration_s = self._height = self._has_audio = None
            self._last_probed = None
            if not raw:
                self._update_preset_chips(None)
                self.meta_label.configure(text="Drop video(s) anywhere or browse", text_color=TEXT_MUTED)
            self.refresh_estimate()
            return

        if not self._custom_output:
            self.output_var.set(self.default_output_for(raw))

        def _tick():
            self._probe_timer = None
            if os.path.normcase(raw) != os.path.normcase(self._last_probed or ""):
                self.probe_current(log_selection=False)
            else:
                self.refresh_estimate()

        self._probe_timer = self.after(200, _tick)

    def probe_current(self, log_selection: bool = False):
        path = self.input_var.get().strip().strip('"')
        if not os.path.isfile(path):
            return
        size_mb = os.path.getsize(path) / (1024 * 1024)
        self._size_mb = size_mb
        self._update_preset_chips(size_mb)
        self._last_probed = path

        if self.ffprobe_bin:
            try:
                dur, audio, h = probe_video(os.path.abspath(path), self.ffprobe_bin)
                self._duration_s, self._has_audio, self._height = dur, audio, h
                info = f"{size_mb:.2f} MB  •  {dur:.1f}s  •  {h}p  •  {'Audio' if audio else 'Silent'}"
                self.meta_label.configure(text=info, text_color="#93c5fd")
                if log_selection:
                    self._log(f"Input: {os.path.basename(path)} ({info})", "INFO")
                self.refresh_estimate()
                return
            except Exception:
                pass

        self._duration_s = self._has_audio = self._height = None
        self.meta_label.configure(text=f"{size_mb:.2f} MB", text_color="#93c5fd")
        self.refresh_estimate()

    def _browse_input(self):
        paths = filedialog.askopenfilenames(
            title="Select Video(s)",
            filetypes=[
                ("Video files", "*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.flv *.wmv *.ts *.m2ts *.mts *.mpg *.mpeg *.3gp *.ogv"),
                ("All files", "*.*"),
            ],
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

        fmt = self.selected_output_format()
        cur = self.output_var.get().strip()
        in_p = self.input_var.get().strip()
        if cur:
            init_dir = os.path.dirname(cur) or self.last_dir
            init_file = os.path.basename(cur)
        elif in_p:
            sug = self.default_output_for(in_p)
            init_dir, init_file = os.path.dirname(sug), os.path.basename(sug)
        else:
            init_dir, init_file = self.last_dir, f"output_compressed.{fmt}"

        os.makedirs(init_dir, exist_ok=True)
        ft_map = {
            "mp4": ("MP4 video", "*.mp4"),
            "mkv": ("MKV video", "*.mkv"),
            "mov": ("MOV video", "*.mov"),
            "webm": ("WebM video", "*.webm"),
        }
        ordered_fts = [ft_map[fmt]] + [v for k, v in ft_map.items() if k != fmt] + [("All files", "*.*")]
        path = filedialog.asksaveasfilename(
            title="Save Output As",
            initialdir=init_dir,
            initialfile=init_file,
            defaultextension=f".{fmt}",
            filetypes=ordered_fts,
        )
        if path:
            chosen_ext = os.path.splitext(path)[1].lower().lstrip(".")
            if chosen_ext in OUTPUT_FORMATS and chosen_ext != fmt:
                self._suppress = True
                try:
                    self.output_format_var.set(chosen_ext.upper())
                    self.output_hint_label.configure(text=f"defaults to compressed/<name>_compressed.{chosen_ext}")
                finally:
                    self._suppress = False
                if self._capabilities_ready:
                    self.sync_codec_options()
            self.output_var.set(path)
            self.last_dir = os.path.dirname(os.path.abspath(path))
            self._custom_output = True
            self._on_immediate_save()
            self._log(f"Output: {path}", "INFO")

    def refresh_estimate(self):
        if not hasattr(self, "estimate_label"):
            return
        fmt_u = self.selected_output_format().upper()
        if self.queued_files:
            self.estimate_label.configure(
                text=f"{len(self.queued_files)} files -> ~{self.target_mb_var.get().strip()} MB each ({fmt_u})",
                text_color="#60a5fa",
            )
            self._set_warning("")
            return
        if not self._duration_s or self._duration_s <= 0:
            self.estimate_label.configure(
                text="Select a video to preview bitrate & resolution", text_color=TEXT_MUTED
            )
            self._set_warning("")
            return
        try:
            target_mb = float(self.target_mb_var.get().strip())
            if target_mb <= 0:
                raise ValueError
        except ValueError:
            self.estimate_label.configure(text="Invalid MB value", text_color=ERR_TEXT)
            self._set_warning("")
            return

        if self._size_mb is not None and not self.force_var.get() and self._size_mb <= target_mb:
            self.estimate_label.configure(
                text=f"~{self._size_mb:.2f} MB (will skip; already <= {target_mb:g} MB)", text_color=TEXT_SECONDARY
            )
            self._set_warning("")
            return

        total_kbps = (target_mb * 8192 * 0.95) / self._duration_s
        has_a = True if self._has_audio is None else self._has_audio
        chosen_a, muted = self.selected_audio_option()
        if not has_a or muted:
            a_kbps = 0
            a_lbl = "muted" if muted else "no audio"
        else:
            a_kbps = chosen_a if chosen_a is not None else choose_auto_audio_kbps(total_kbps)
            a_lbl = f"{a_kbps}k audio"

        v_kbps = int(total_kbps - a_kbps)
        if v_kbps < 50:
            self.estimate_label.configure(text=f"Target too small ({v_kbps}k video bitrate)", text_color=ERR_TEXT)
            self._set_warning("")
            return

        res_s = ""
        if self._height is not None:
            max_h = None if self.max_height_var.get() == "Auto" else int(self.max_height_var.get())
            eff_he = self.hevc_var.get() or (fmt_u == "WEBM")
            eff_h = resolve_target_height(self._height, v_kbps, eff_he, max_h, self.auto_scale_var.get())
            res_s = f"  •  {self._height}p → {eff_h}p" if eff_h < self._height else f"  •  {eff_h}p"

        fps_cap = self.selected_max_fps()
        fps_s = f"  •  ≤{fps_cap}fps" if fps_cap is not None and fps_cap < 60 else ""

        self.estimate_label.configure(
            text=f"{fmt_u}  •  ~{target_mb:.1f} MB  •  {v_kbps}k video / {a_lbl}{res_s}{fps_s}",
            text_color="#60a5fa",
        )

        warns: list[str] = []
        if self._size_mb and self._size_mb > 0:
            pct_of_src = (target_mb / self._size_mb) * 100.0
            if pct_of_src <= 25.0 or v_kbps < 900:
                warns.append(
                    f"⚠ Small target ({pct_of_src:.0f}% of source) — heavier compression takes longer and may soften detail."
                )
        if fmt_u == "WEBM" and self._duration_s >= 180:
            warns.append("VP9 runs on CPU and takes longer on long videos; MP4/MKV with GPU is faster.")
        self._set_warning("  ".join(warns))

    def cancel_timers(self):
        if self._probe_timer:
            try:
                self.after_cancel(self._probe_timer)
            except Exception:
                pass
            self._probe_timer = None

    def get_job_params(self) -> tuple[list[str], float, str | None, int | None, int | None] | None:
        from tkinter import messagebox

        if self.queued_files:
            inputs = [p for p in self.queued_files if os.path.isfile(p)]
        else:
            in_p = self.input_var.get().strip().strip('"')
            inputs = [in_p] if (in_p and os.path.isfile(in_p)) else []

        if not inputs:
            messagebox.showerror("Invalid Input", "Select one or more valid input video files.")
            return None
        fmt = self.selected_output_format()
        try:
            mb = validate_positive_float(self.target_mb_var.get(), "Target Size (MB)", min_val=0.1, max_val=50_000.0)
            if len(inputs) > 1:
                out_p = sanitize_output_dir_path(self.output_var.get())
            else:
                out_p = sanitize_output_file_path(self.output_var.get(), f".{fmt}", inputs)
        except ValueError as err:
            messagebox.showerror("Invalid Settings", str(err))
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

        max_h = None if self.max_height_var.get() == "Auto" else int(self.max_height_var.get())
        threads = None if self.threads_var.get() == "Auto" else int(self.threads_var.get())
        return inputs, mb, out_p, max_h, threads