from collections.abc import Callable
import os
import subprocess
import tkinter as tk
from tkinter import filedialog
import customtkinter as ctk

from builders.compress_video.compress import NVENC_PRESET_MAP, probe_video, resolve_target_height
from shared.config_store import DEFAULT_SETTINGS
from shared.ui_styles import ERR_TEXT, MENU_STYLE, make_card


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

        self._size_mb: float | None = None
        self._duration_s: float | None = None
        self._height: int | None = None
        self._has_audio: bool | None = None

        self.ffprobe_bin: str | None = None
        self.has_libx265 = False
        self.gpu_encoders: dict[bool, tuple[str, str] | None] = {False: None, True: None}

        self._init_vars()
        self._build()
        self._bind_traces()
        self.refresh_estimate()

    def _init_vars(self):
        self.input_var = tk.StringVar()
        self.output_var = tk.StringVar()
        self.target_mb_var = tk.StringVar(value=DEFAULT_SETTINGS["target_mb"])
        self.preset_var = tk.StringVar(value=DEFAULT_SETTINGS["preset"])
        self.max_height_var = tk.StringVar(value=DEFAULT_SETTINGS["max_height"])
        self.threads_var = tk.StringVar(value=DEFAULT_SETTINGS["threads"])
        self.gpu_var = tk.BooleanVar(value=DEFAULT_SETTINGS["use_gpu"])
        self.hevc_var = tk.BooleanVar(value=DEFAULT_SETTINGS["use_hevc"])
        self.auto_scale_var = tk.BooleanVar(value=DEFAULT_SETTINGS["auto_scale"])
        self.force_var = tk.BooleanVar(value=DEFAULT_SETTINGS["force"])

    def _thread_options(self) -> list[str]:
        cpus = os.cpu_count() or 4
        return ["Auto"] + [str(n) for n in (2, 4, 6, 8, 12, 16) if n <= cpus]

    def _build(self):
        files_card = make_card(self, padx=18, pady=(0, 8))

        in_lbl = ctk.CTkLabel(
            files_card, text="Input Video", font=ctk.CTkFont(size=12, weight="bold"), text_color="#d0d7e2", anchor="w"
        )
        in_lbl.pack(fill="x", padx=14, pady=(10, 4))

        in_row = ctk.CTkFrame(files_card, fg_color="transparent")
        in_row.pack(fill="x", padx=14)
        in_entry = ctk.CTkEntry(
            in_row, textvariable=self.input_var, placeholder_text="Select a video file...", height=32,
            fg_color="#121417", border_color="#323944"
        )
        in_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        browse_in = ctk.CTkButton(in_row, text="Browse", width=96, height=32, command=self._browse_input)
        browse_in.pack(side="right")
        self._add_tooltip([in_lbl, in_entry, browse_in], "Input video file to compress.")

        self.meta_label = ctk.CTkLabel(
            files_card, text="No file selected", font=ctk.CTkFont(size=11), text_color="#7f8b9b", anchor="w"
        )
        self.meta_label.pack(fill="x", padx=14, pady=(3, 6))

        out_lbl = ctk.CTkLabel(
            files_card, text="Output File (defaults to compressed/<name>_compressed.mp4)",
            font=ctk.CTkFont(size=12, weight="bold"), text_color="#d0d7e2", anchor="w"
        )
        out_lbl.pack(fill="x", padx=14, pady=(0, 4))

        out_row = ctk.CTkFrame(files_card, fg_color="transparent")
        out_row.pack(fill="x", padx=14, pady=(0, 12))
        self.output_entry = ctk.CTkEntry(
            out_row, textvariable=self.output_var, placeholder_text="compressed/<name>_compressed.mp4",
            height=32, fg_color="#121417", border_color="#323944"
        )
        self.output_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.output_entry.bind("<KeyRelease>", self._on_manual_output)
        browse_out = ctk.CTkButton(
            out_row, text="Save As", width=96, height=32, fg_color="#2a313c", hover_color="#363f4d",
            command=self._browse_output
        )
        browse_out.pack(side="right")
        self._add_tooltip([out_lbl, self.output_entry, browse_out], "Output MP4 path.")

        opts_card = make_card(self, padx=18, pady=(0, 8))
        top = ctk.CTkFrame(opts_card, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(10, 10))

        t_box = ctk.CTkFrame(top, fg_color="transparent")
        t_box.pack(side="left")
        t_lbl = ctk.CTkLabel(t_box, text="Target Size (MB)", font=ctk.CTkFont(size=12, weight="bold"), text_color="#d0d7e2")
        t_lbl.pack(anchor="w", pady=(0, 3))
        t_entry = ctk.CTkEntry(
            t_box, textvariable=self.target_mb_var, width=120, height=32, fg_color="#121417", border_color="#323944"
        )
        t_entry.pack(anchor="w")
        self._add_tooltip([t_lbl, t_entry], "Target file size in MB (5% container buffer applied).")

        e_box = ctk.CTkFrame(top, fg_color="transparent")
        e_box.pack(side="left", padx=(18, 0), anchor="s")
        e_lbl = ctk.CTkLabel(e_box, text="Estimated Output", font=ctk.CTkFont(size=11, weight="bold"), text_color="#8e99a8")
        e_lbl.pack(anchor="w")
        self.estimate_label = ctk.CTkLabel(e_box, text="— MB", font=ctk.CTkFont(size=12, weight="bold"), text_color="#8ab4f8")
        self.estimate_label.pack(anchor="w")

        self.accordion_btn = ctk.CTkButton(
            top, text="▸  More Options", width=160, height=32, anchor="w",
            fg_color="#252c36", hover_color="#323b48", command=self._toggle_accordion
        )
        self.accordion_btn.pack(side="right", anchor="s")

        self.accordion_body = ctk.CTkFrame(
            opts_card, fg_color="#15191e", border_width=1, border_color="#262c34", corner_radius=8
        )
        grid = ctk.CTkFrame(self.accordion_body, fg_color="transparent")
        grid.pack(fill="x", padx=10, pady=(10, 4))
        grid.columnconfigure((0, 1, 2), weight=1)

        ctk.CTkLabel(grid, text="Preset", font=ctk.CTkFont(size=12)).grid(row=0, column=0, padx=6, pady=(0, 3), sticky="w")
        ctk.CTkOptionMenu(
            grid, values=list(NVENC_PRESET_MAP.keys()), variable=self.preset_var,
            command=lambda _v: self._on_change(), **MENU_STYLE
        ).grid(row=1, column=0, padx=6, pady=(0, 6), sticky="ew")

        ctk.CTkLabel(grid, text="Max Height", font=ctk.CTkFont(size=12)).grid(row=0, column=1, padx=6, pady=(0, 3), sticky="w")
        ctk.CTkOptionMenu(
            grid, values=["Auto", "2160", "1080", "720", "480"], variable=self.max_height_var,
            command=lambda _v: self._on_change(), **MENU_STYLE
        ).grid(row=1, column=1, padx=6, pady=(0, 6), sticky="ew")

        cpus = os.cpu_count() or 4
        ctk.CTkLabel(grid, text=f"CPU Threads (max {cpus})", font=ctk.CTkFont(size=12)).grid(
            row=0, column=2, padx=6, pady=(0, 3), sticky="w"
        )
        ctk.CTkOptionMenu(
            grid, values=self._thread_options(), variable=self.threads_var,
            command=lambda _v: self._on_change(), **MENU_STYLE
        ).grid(row=1, column=2, padx=6, pady=(0, 6), sticky="ew")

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

    def _bind_traces(self):
        for v in (
            self.target_mb_var, self.preset_var, self.max_height_var, self.threads_var,
            self.gpu_var, self.hevc_var, self.auto_scale_var, self.force_var, self.output_var,
        ):
            v.trace_add("write", lambda *_a: self._on_change())
        self.input_var.trace_add("write", lambda *_a: self._on_input_changed())

    def apply_norm(self, norm: dict):
        self._suppress = True
        try:
            self.target_mb_var.set(norm["target_mb"])
            self.preset_var.set(norm["preset"])
            valid_h = ["Auto", "2160", "1080", "720", "480"]
            self.max_height_var.set(norm["max_height"] if norm["max_height"] in valid_h else "Auto")
            valid_t = self._thread_options()
            self.threads_var.set(norm["threads"] if norm["threads"] in valid_t else "Auto")
            self.gpu_var.set(norm["use_gpu"])
            self.hevc_var.set(norm["use_hevc"])
            self.auto_scale_var.set(norm["auto_scale"])
            self.force_var.set(norm["force"])
            self.last_dir = norm["output_dir"]
            in_path = self.input_var.get().strip()
            if in_path and not self._custom_output:
                self.output_var.set(self.default_output_for(in_path))
        finally:
            self._suppress = False
        if self._capabilities_ready:
            self.sync_codec_options()
        self.refresh_estimate()

    def collect_dict(self) -> dict:
        out_val = self.output_var.get().strip()
        out_dir = os.path.dirname(os.path.abspath(out_val)) if out_val else self.last_dir
        return {
            "target_mb": self.target_mb_var.get().strip() or DEFAULT_SETTINGS["target_mb"],
            "preset": self.preset_var.get(),
            "max_height": self.max_height_var.get(),
            "threads": self.threads_var.get(),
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
        if cur and os.path.isfile(cur):
            self.probe_current(log_selection=False)

    def sync_codec_options(self, badges=None):
        self._suppress = True
        try:
            use_hevc = self.hevc_var.get()
            if use_hevc and not self.has_libx265 and self.gpu_encoders[True] is not None:
                self.gpu_var.set(True)
            avail = self.gpu_encoders.get(use_hevc)
            if avail is None:
                self.gpu_var.set(False)
                self.gpu_chk.configure(state="disabled")
                if badges:
                    badges.set_gpu(None, False)
            else:
                self.gpu_chk.configure(state="normal")
                vendor, codec = avail
                if badges:
                    badges.set_gpu(f"{vendor.upper()} ({codec})", bool(self.gpu_var.get()))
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
            self.accordion_btn.configure(text="▾  Hide Options")
            self.accordion_body.pack(fill="x", padx=14, pady=(0, 12))
        else:
            self.accordion_btn.configure(text="▸  More Options")
            self.accordion_body.pack_forget()

    def default_output_for(self, input_path: str) -> str:
        stem = os.path.splitext(os.path.basename(input_path))[0]
        return os.path.join(os.path.abspath(self.last_dir or self.default_dir), f"{stem}_compressed.mp4")

    def _on_manual_output(self, _e=None):
        self._custom_output = bool(self.output_var.get().strip())
        self._on_change()

    def _on_input_changed(self):
        if self._suppress:
            return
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
                self.meta_label.configure(text="No file selected", text_color="#7f8b9b")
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
        self._last_probed = path

        if self.ffprobe_bin:
            try:
                dur, audio, h = probe_video(os.path.abspath(path), self.ffprobe_bin)
                self._duration_s, self._has_audio, self._height = dur, audio, h
                info = f"{size_mb:.2f} MB  •  {dur:.1f}s  •  {h}p  •  {'Audio' if audio else 'Silent'}"
                self.meta_label.configure(text=info, text_color="#a8b4c4")
                if log_selection:
                    self._log(f"Input: {os.path.basename(path)} ({info})", "INFO")
                self.refresh_estimate()
                return
            except Exception:
                pass

        self._duration_s = self._has_audio = self._height = None
        self.meta_label.configure(text=f"{size_mb:.2f} MB", text_color="#a8b4c4")
        self.refresh_estimate()

    def _browse_input(self):
        path = filedialog.askopenfilename(
            title="Select Video",
            filetypes=[("Video files", "*.mp4 *.mkv *.mov *.avi *.webm"), ("All files", "*.*")],
        )
        if path:
            self.input_var.set(path)
            if not self._custom_output:
                self.output_var.set(self.default_output_for(path))
            self.probe_current(log_selection=True)

    def _browse_output(self):
        cur = self.output_var.get().strip()
        in_p = self.input_var.get().strip()
        if cur:
            init_dir = os.path.dirname(cur) or self.last_dir
            init_file = os.path.basename(cur)
        elif in_p:
            sug = self.default_output_for(in_p)
            init_dir, init_file = os.path.dirname(sug), os.path.basename(sug)
        else:
            init_dir, init_file = self.last_dir, "output_compressed.mp4"

        os.makedirs(init_dir, exist_ok=True)
        path = filedialog.asksaveasfilename(
            title="Save Output As", initialdir=init_dir, initialfile=init_file,
            defaultextension=".mp4", filetypes=[("MP4 files", "*.mp4"), ("All files", "*.*")],
        )
        if path:
            self.output_var.set(path)
            self.last_dir = os.path.dirname(os.path.abspath(path))
            self._custom_output = True
            self._on_immediate_save()
            self._log(f"Output: {path}", "INFO")

    def refresh_estimate(self):
        if not hasattr(self, "estimate_label"):
            return
        if not self._duration_s or self._duration_s <= 0:
            self.estimate_label.configure(text="— MB", text_color="#8e99a8")
            return
        try:
            target_mb = float(self.target_mb_var.get().strip())
            if target_mb <= 0:
                raise ValueError
        except ValueError:
            self.estimate_label.configure(text="Invalid MB", text_color=ERR_TEXT)
            return

        if self._size_mb is not None and not self.force_var.get() and self._size_mb <= target_mb:
            self.estimate_label.configure(
                text=f"~{self._size_mb:.2f} MB (skip; already <= {target_mb:g} MB)", text_color="#8e99a8"
            )
            return

        total_kbps = (target_mb * 8192 * 0.95) / self._duration_s
        has_a = True if self._has_audio is None else self._has_audio
        a_kbps = 0 if not has_a else (128 if total_kbps > 256 else 64)
        v_kbps = int(total_kbps - a_kbps)
        if v_kbps < 50:
            self.estimate_label.configure(text=f"Too small ({v_kbps}k video)", text_color=ERR_TEXT)
            return

        res_s = ""
        if self._height is not None:
            max_h = None if self.max_height_var.get() == "Auto" else int(self.max_height_var.get())
            eff_h = resolve_target_height(self._height, v_kbps, self.hevc_var.get(), max_h, self.auto_scale_var.get())
            res_s = f" • {self._height}p->{eff_h}p" if eff_h < self._height else f" • {eff_h}p"

        self.estimate_label.configure(
            text=f"~{target_mb:.1f} MB ({v_kbps}k v / {a_kbps}k a{res_s})", text_color="#8ab4f8"
        )

    def cancel_timers(self):
        if self._probe_timer:
            try:
                self.after_cancel(self._probe_timer)
            except Exception:
                pass
            self._probe_timer = None

    def get_job_params(self) -> tuple[str, float, str | None, int | None, int | None] | None:
        from tkinter import messagebox

        in_p = self.input_var.get().strip().strip('"')
        if not in_p or not os.path.isfile(in_p):
            messagebox.showerror("Invalid Input", "Select a valid input video file.")
            return None
        try:
            mb = float(self.target_mb_var.get().strip())
            if mb <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Invalid Target Size", "Target MB must be greater than 0.")
            return None

        out_p = self.output_var.get().strip() or None
        self.last_dir = os.path.dirname(os.path.abspath(out_p)) if out_p else self.default_dir
        max_h = None if self.max_height_var.get() == "Auto" else int(self.max_height_var.get())
        threads = None if self.threads_var.get() == "Auto" else int(self.threads_var.get())
        return in_p, mb, out_p, max_h, threads