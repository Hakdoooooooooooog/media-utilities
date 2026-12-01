from datetime import datetime
import os
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox
import customtkinter as ctk

from builders.bg_remove.remover import remove_image_background
from builders.compress_video.compress import compress_to_target_size, find_binary
from builders.pdf_tools.pdf_ops import images_to_pdf, merge_pdfs, split_extract_pdf
from shared.config_store import BASE_DIR, load_config_store, normalize_settings, save_config_store
from shared.dropdown_select import SelectDropdown
from shared.job_footer import JobFooter
from shared.panels.bg_panel import RemoveBgPanel
from shared.panels.compress_panel import CompressVideoPanel
from shared.panels.pdf_panel import PdfToolsPanel
from shared.profile_bar import ProfileBar
from shared.ui_helpers import _HoverTooltip, _LogStream
from shared.ui_styles import (
    FONT_SMALL_BOLD,
    FONT_SUBTITLE,
    FONT_TITLE,
)

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

DEFAULT_COMPRESS_DIR = os.path.join(BASE_DIR, "compressed")
DEFAULT_BG_DIR = os.path.join(BASE_DIR, "bg_removed")
DEFAULT_PDF_DIR = os.path.join(BASE_DIR, "pdf_out")

TOOL_MODES: list[str] = ["Compress Video", "Remove BG", "PDF Tools"]


class _EncoderBadges(ctk.CTkFrame):
    def __init__(self, parent, add_tooltip):
        super().__init__(parent, fg_color="transparent")
        self.gpu_badge = ctk.CTkLabel(
            self,
            text="GPU: Checking...",
            font=FONT_SMALL_BOLD,
            fg_color="#242a32",
            text_color="#b8c2cf",
            corner_radius=999,
            padx=10,
            pady=4,
        )
        self.gpu_badge.pack(side="left", padx=(0, 6))
        add_tooltip(self.gpu_badge, "Detected hardware encoder for active codec.")

        self.hevc_badge = ctk.CTkLabel(
            self,
            text="HEVC: Checking...",
            font=FONT_SMALL_BOLD,
            fg_color="#242a32",
            text_color="#b8c2cf",
            corner_radius=999,
            padx=10,
            pady=4,
        )
        self.hevc_badge.pack(side="left")
        add_tooltip(self.hevc_badge, "HEVC (H.265) encoder availability.")

    def set_gpu(self, label: str | None, active: bool):
        if not label:
            self.gpu_badge.configure(text="GPU: Unsupported", text_color="#8e99a8")
        elif active:
            self.gpu_badge.configure(text=f"GPU: {label}", text_color="#8ab4f8")
        else:
            self.gpu_badge.configure(text=f"GPU: {label.split()[0]} (Off)", text_color="#b8c2cf")

    def set_hevc(self, supported: bool, active: bool):
        if not supported:
            self.hevc_badge.configure(text="HEVC: Unsupported", text_color="#8e99a8")
        elif active:
            self.hevc_badge.configure(text="HEVC: On", text_color="#8ab4f8")
        else:
            self.hevc_badge.configure(text="HEVC: Supported", text_color="#81c995")

    def set_unavailable(self):
        self.gpu_badge.configure(text="GPU: N/A", text_color="#f28b82")
        self.hevc_badge.configure(text="HEVC: N/A", text_color="#f28b82")


class MediaUtilitiesGUI(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Media Utilities")
        self.geometry("860x900")
        self.minsize(780, 820)
        self.configure(fg_color="#121417")

        self._tooltips: list[_HoverTooltip] = []
        self._save_timer: str | None = None
        self._loading = False
        self._cancel_event = threading.Event()
        self._active_procs: set[subprocess.Popen] = set()
        self._active_procs_lock = threading.Lock()
        self._config_data = load_config_store()
        self.tool_var = tk.StringVar(value=self._config_data["last_settings"]["tool"])

        self.ffmpeg_bin: str | None = None
        self.ffprobe_bin: str | None = None
        self.has_libx265 = False
        self.gpu_encoders: dict[bool, tuple[str, str] | None] = {False: None, True: None}

        self._build_ui()
        self.apply_settings(self._config_data["last_settings"])
        self.flush_config(quiet=True)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.footer.append_log("Checking FFmpeg and encoders...", "INFO")
        self.after(120, self._detect_capabilities)

    def add_tooltip(self, widgets, text: str):
        targets = widgets if isinstance(widgets, list) else [widgets]
        for w in targets:
            self._tooltips.append(_HoverTooltip(w, text))

    def _build_ui(self):
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(side="top", fill="x", padx=18, pady=(14, 6))

        left = ctk.CTkFrame(hdr, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(left, text="Media Utilities", font=FONT_TITLE, anchor="w").pack(fill="x")
        self.subtitle_label = ctk.CTkLabel(
            left, text="", font=FONT_SUBTITLE, text_color="#8e99a8", anchor="w"
        )
        self.subtitle_label.pack(fill="x")

        right = ctk.CTkFrame(hdr, fg_color="transparent")
        right.pack(side="right")

        self.badges = _EncoderBadges(right, self.add_tooltip)
        self.badges.pack(side="right")

        selector_bar = ctk.CTkFrame(self, fg_color="transparent")
        selector_bar.pack(side="top", fill="x", padx=18, pady=(0, 8))

        self.mode_select = SelectDropdown(
            selector_bar,
            values=TOOL_MODES,
            variable=self.tool_var,
            on_select=self._on_tool_changed,
            width=200,
            label="MODE",
        )
        self.mode_select.pack(side="left")

        self.footer = JobFooter(
            self,
            on_run=self._start_active_tool,
            on_cancel=self._cancel_active_job,
            on_open_folder=self._open_output_folder,
            add_tooltip=self.add_tooltip,
        )
        self.footer.pack(side="bottom", fill="x", padx=18, pady=(0, 8))

        self.profile_bar = ProfileBar(
            self,
            config_data=self._config_data,
            get_settings=self.collect_settings,
            apply_settings=self.apply_settings,
            flush_config=self.flush_config,
            log=self.footer.append_log,
            add_tooltip=self.add_tooltip,
        )
        self.profile_bar.pack(side="top", fill="x", padx=18, pady=(0, 6))

        self.stage = ctk.CTkFrame(self, fg_color="transparent")
        self.stage.pack(side="top", fill="both", expand=True, padx=18)
        self.stage.grid_rowconfigure(0, weight=1)
        self.stage.grid_columnconfigure(0, weight=1)

        self.compress_panel = CompressVideoPanel(
            self.stage,
            DEFAULT_COMPRESS_DIR,
            self._on_setting_changed,
            lambda: self.flush_config(False),
            self.footer.append_log,
            self.add_tooltip,
        )
        self.bg_panel = RemoveBgPanel(
            self.stage,
            DEFAULT_BG_DIR,
            self._on_setting_changed,
            lambda: self.flush_config(False),
            self.footer.append_log,
            self.add_tooltip,
        )
        self.pdf_panel = PdfToolsPanel(
            self.stage,
            DEFAULT_PDF_DIR,
            self._on_setting_changed,
            lambda: self.flush_config(False),
            self.footer.append_log,
            self.add_tooltip,
        )

        for panel in (self.compress_panel, self.bg_panel, self.pdf_panel):
            panel.grid(row=0, column=0, sticky="nsew")

        self.profile_bar.update_state()

    def collect_settings(self) -> dict:
        data = {"tool": self.tool_var.get()}
        for attr in ("compress_panel", "bg_panel", "pdf_panel"):
            panel = getattr(self, attr, None)
            if panel is not None:
                data.update(panel.collect_dict())
        return data

    def apply_settings(self, cfg: dict):
        self._loading = True
        try:
            norm = normalize_settings(cfg)
            self.tool_var.set(norm["tool"])
            self.compress_panel.apply_norm(norm)
            self.bg_panel.apply_norm(norm)
            self.pdf_panel.apply_norm(norm)
        finally:
            self._loading = False
        self.mode_select.set(self.tool_var.get())
        self._switch_tool_ui(self.tool_var.get())
        self.profile_bar.set_silent_value(self._config_data["active_profile"])

    def _switch_tool_ui(self, tool: str):
        self.mode_select.set(tool)
        self.mode_select.close()

        if tool == "Compress Video":
            self.compress_panel.tkraise()
            self.subtitle_label.configure(text="Target-size MP4 encoder (CPU & GPU)")
            self.footer.run_btn.configure(text="Compress")
            self.badges.pack(side="right")
        elif tool == "Remove BG":
            self.bg_panel.tkraise()
            self.subtitle_label.configure(text="Local background removal for images")
            self.footer.run_btn.configure(text="Remove BG")
            self.badges.pack_forget()
        else:
            self.pdf_panel.tkraise()
            self.subtitle_label.configure(text="Merge, split/extract pages, or convert images to PDF")
            self.footer.run_btn.configure(text="Run PDF Tool")
            self.badges.pack_forget()

    def _on_tool_changed(self, tool: str):
        self._switch_tool_ui(tool)
        self._on_setting_changed()

    def _on_setting_changed(self):
        if self._loading:
            return
        self.profile_bar.update_state()
        if self._save_timer:
            try:
                self.after_cancel(self._save_timer)
            except Exception:
                pass
            self._save_timer = None

        def _write():
            self._save_timer = None
            if not self._loading:
                self._config_data["last_settings"] = self.collect_settings()
                self.flush_config(False)

        self.profile_bar.autosave_label.configure(text="Saving...", text_color="#8ab4f8")
        self._save_timer = self.after(200, _write)

    def flush_config(self, quiet: bool = False):
        try:
            save_config_store(self._config_data)
            if not quiet:
                self.profile_bar.autosave_label.configure(
                    text=f"Saved {datetime.now().strftime('%H:%M:%S')}", text_color="#81c995"
                )
        except Exception as exc:
            if not quiet:
                self.footer.append_log(f"Save failed: {exc}", "WARN")

    def _test_encoder(self, codec: str) -> bool:
        if not self.ffmpeg_bin:
            return False
        res = subprocess.run(
            [
                self.ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=256x256:d=0.1",
                "-frames:v",
                "1",
                "-c:v",
                codec,
                "-f",
                "null",
                "-",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return res.returncode == 0

    def _detect_capabilities(self):
        def _probe():
            try:
                self.ffmpeg_bin = find_binary("ffmpeg")
                ffprobe = find_binary("ffprobe")
            except Exception as exc:
                self.footer.append_log(f"FFmpeg not found: {exc}", "ERR")
                self.after(
                    0, lambda: self.compress_panel.set_capabilities(None, False, {}, self.badges)
                )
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

            self.footer.append_log(
                f"Encoders: GPU H.264={self.gpu_encoders[False]}, HEVC={self.gpu_encoders[True]}",
                "INFO",
            )
            self.after(
                0,
                lambda: self.compress_panel.set_capabilities(
                    ffprobe, self.has_libx265, self.gpu_encoders, self.badges
                ),
            )

        threading.Thread(target=_probe, daemon=True).start()

    def _open_output_folder(self):
        tool = self.tool_var.get()
        if tool == "Remove BG":
            out_val, fb = self.bg_panel.output_var.get().strip(), self.bg_panel.last_dir
        elif tool == "PDF Tools":
            out_val, fb = self.pdf_panel.output_var.get().strip(), self.pdf_panel.last_dir
        else:
            out_val, fb = self.compress_panel.output_var.get().strip(), self.compress_panel.last_dir
        folder = os.path.dirname(os.path.abspath(out_val)) if out_val else fb
        os.makedirs(folder, exist_ok=True)
        if os.name == "nt":
            os.startfile(folder)  # type: ignore[attr-defined]

    def _cancel_active_job(self):
        if self._cancel_event.is_set():
            return
        self._cancel_event.set()
        self.footer.append_log("Cancelling active job...", "WARN")
        with self._active_procs_lock:
            procs = list(self._active_procs)
        for proc in procs:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass

        def _force_kill_if_stuck():
            with self._active_procs_lock:
                still_alive = [p for p in self._active_procs if p.poll() is None]
            for p in still_alive:
                try:
                    p.kill()
                except Exception:
                    pass

        self.after(1500, _force_kill_if_stuck)

    def _run_in_thread(self, fn, temp_output_path: str | None = None):
        self._cancel_event.clear()
        self.footer.set_running(True)
        self.footer.set_theme_variant("default")
        self.footer.update_progress("Starting...", 0.0)

        orig_popen = subprocess.Popen
        cancel_event = self._cancel_event
        active_procs = self._active_procs
        active_procs_lock = self._active_procs_lock

        class _TrackedPopen(orig_popen):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                with active_procs_lock:
                    active_procs.add(self)
                if cancel_event.is_set() and self.poll() is None:
                    try:
                        self.terminate()
                    except Exception:
                        pass

            def wait(self, timeout=None):
                try:
                    return super().wait(timeout=timeout)
                finally:
                    with active_procs_lock:
                        active_procs.discard(self)

        def _worker():
            out_s = _LogStream(self.footer.append_log)
            err_s = _LogStream(lambda m, _l: self.footer.append_log(m, "WARN"))
            old_stdout, old_stderr = sys.stdout, sys.stderr
            sys.stdout, sys.stderr = out_s, err_s
            subprocess.Popen = _TrackedPopen  # type: ignore[misc]
            try:
                fn()
                out_s.flush()
                err_s.flush()
                if cancel_event.is_set():
                    if temp_output_path and os.path.exists(temp_output_path):
                        try:
                            os.remove(temp_output_path)
                        except OSError:
                            pass
                    self.footer.update_progress("Cancelled", 0.0)
                    self.after(0, lambda: self.footer.set_theme_variant("error"))
                    self.footer.append_log("Job cancelled.", "WARN")
                else:
                    self.footer.update_progress("Completed", 1.0)
                    self.after(0, lambda: self.footer.set_theme_variant("done"))
                    self.footer.append_log("Done.", "OK")
            except Exception as exc:
                out_s.flush()
                err_s.flush()
                if temp_output_path and os.path.exists(temp_output_path):
                    try:
                        os.remove(temp_output_path)
                    except OSError:
                        pass
                if cancel_event.is_set():
                    self.footer.update_progress("Cancelled", 0.0)
                    self.after(0, lambda: self.footer.set_theme_variant("error"))
                    self.footer.append_log("Job cancelled.", "WARN")
                else:
                    self.footer.update_progress("Failed", 0.0)
                    self.after(0, lambda: self.footer.set_theme_variant("error"))
                    self.footer.append_log(str(exc), "ERR")
                    self.after(0, lambda e=exc: messagebox.showerror("Error", str(e)))
            finally:
                subprocess.Popen = orig_popen  # type: ignore[misc]
                sys.stdout, sys.stderr = old_stdout, old_stderr
                with active_procs_lock:
                    active_procs.clear()
                self.after(0, lambda: self.footer.set_running(False))

        threading.Thread(target=_worker, daemon=True).start()

    def _start_active_tool(self):
        self._config_data["last_settings"] = self.collect_settings()
        self.flush_config(True)
        tool = self.tool_var.get()

        if tool == "Compress Video":
            params = self.compress_panel.get_job_params()
            if not params:
                return
            in_p, mb, out_p, max_h, threads = params
            self.footer.append_log(
                f"Target: {mb} MB | Preset: {self.compress_panel.preset_var.get()}", "INFO"
            )
            self._run_in_thread(
                lambda: compress_to_target_size(
                    input_path=in_p,
                    target_mb=mb,
                    output_path=out_p,
                    output_dir=self.compress_panel.last_dir,
                    preset=self.compress_panel.preset_var.get(),
                    use_gpu=self.compress_panel.gpu_var.get(),
                    use_hevc=self.compress_panel.hevc_var.get(),
                    max_height=max_h,
                    auto_scale=self.compress_panel.auto_scale_var.get(),
                    threads=threads,
                    force=self.compress_panel.force_var.get(),
                    progress_callback=self.footer.update_progress,
                )
            )
        elif tool == "Remove BG":
            params = self.bg_panel.get_job_params()
            if not params:
                return
            in_p, out_p, model, matting, bg_color, force = params
            self.footer.append_log(f"Remove BG -> Model: {model}", "INFO")

            def _run_bg():
                saved = remove_image_background(
                    input_path=in_p,
                    output_path=out_p,
                    output_dir=self.bg_panel.last_dir,
                    model=model,
                    alpha_matting=matting,
                    bg_color=bg_color,
                    force=force,
                    progress_callback=self.footer.update_progress,
                )
                self.after(0, lambda p=saved: self.bg_panel.set_preview(p, "Saved result:"))

            self._run_in_thread(_run_bg)
        else:
            params = self.pdf_panel.get_job_params()
            if not params:
                return
            mode, files, out_p, ranges, force = params
            self.footer.append_log(f"PDF Tools -> {mode} ({len(files)} file(s))", "INFO")
            if mode == "Merge PDFs":
                self._run_in_thread(
                    lambda: merge_pdfs(
                        files, out_p, self.pdf_panel.last_dir, force, self.footer.update_progress
                    )
                )
            elif mode == "Split / Extract Pages":
                self._run_in_thread(
                    lambda: split_extract_pdf(
                        files[0],
                        ranges,
                        out_p,
                        self.pdf_panel.last_dir,
                        force,
                        self.footer.update_progress,
                    )
                )
            else:
                self._run_in_thread(
                    lambda: images_to_pdf(
                        files, out_p, self.pdf_panel.last_dir, force, self.footer.update_progress
                    )
                )

    def _on_close(self):
        self._cancel_active_job()
        self.compress_panel.cancel_timers()
        if self._save_timer:
            try:
                self.after_cancel(self._save_timer)
            except Exception:
                pass
        self._config_data["last_settings"] = self.collect_settings()
        self.flush_config(True)
        self.destroy()


if __name__ == "__main__":
    app = MediaUtilitiesGUI()
    app.mainloop()