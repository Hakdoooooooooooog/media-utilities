from datetime import datetime
import ctypes
import json
import os
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox
import customtkinter as ctk

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    _HAS_DND = True
except ImportError:
    DND_FILES = None
    TkinterDnD = None
    _HAS_DND = False

from builders.bg_remove.remover import remove_image_background
from builders.compress_video.compress import compress_to_target_size, find_binary
from builders.pdf_tools.pdf_ops import docx_to_pdf, images_to_pdf, merge_pdfs, pdf_to_docx, pdf_to_images, split_extract_pdf, split_pdf_to_individual_pdfs
from shared.config_store import BASE_DIR, FFMPEG_DIR, load_config_store, normalize_settings, save_config_store
from shared.job_footer import JobActionBar, JobFooter, JobStatusBar
from shared.panels.bg_panel import RemoveBgPanel
from shared.panels.compress_panel import CompressVideoPanel
from shared.panels.pdf_panel import PdfToolsPanel
from shared.profile_bar import ProfileBar
from shared.quick_io import (
    classify_paths,
    grab_clipboard_files,
    parse_drop_paths,
    reveal_in_file_manager,
)
from shared.tool_bootstrap import download_windows_ffmpeg
from shared.updater import APP_VERSION, ReleaseInfo, UpdateDialog, fetch_latest_release, is_newer_version
from shared.ui_helpers import _HoverTooltip, _LogStream
from shared.ui_styles import (
    APP_BG,
    BORDER_SUBTLE,
    DEFAULT_ACCENT,
    DEFAULT_ACCENT_HOVER,
    FONT_MICRO,
    FONT_SMALL_BOLD,
    FONT_SUBTITLE,
    FONT_TITLE,
    SURFACE_ALT,
    SURFACE_BG,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
)

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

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
            font=FONT_MICRO,
            fg_color=SURFACE_ALT,
            text_color=TEXT_SECONDARY,
            corner_radius=6,
            padx=8,
            pady=3,
        )
        self.gpu_badge.pack(side="left", padx=(0, 6))
        add_tooltip(self.gpu_badge, "Detected hardware encoder for active codec.")

        self.hevc_badge = ctk.CTkLabel(
            self,
            text="HEVC: Checking...",
            font=FONT_MICRO,
            fg_color=SURFACE_ALT,
            text_color=TEXT_SECONDARY,
            corner_radius=6,
            padx=8,
            pady=3,
        )
        self.hevc_badge.pack(side="left")
        add_tooltip(self.hevc_badge, "HEVC (H.265) encoder availability.")

    def set_gpu(self, label: str | None, active: bool):
        if not label:
            self.gpu_badge.configure(text="GPU: Off", text_color=TEXT_MUTED)
        elif active:
            self.gpu_badge.configure(text=f"GPU: {label}", text_color="#60a5fa")
        else:
            self.gpu_badge.configure(text=f"GPU: {label.split()[0]} (Off)", text_color=TEXT_SECONDARY)

    def set_hevc(self, supported: bool, active: bool):
        if not supported:
            self.hevc_badge.configure(text="HEVC: N/A", text_color=TEXT_MUTED)
        elif active:
            self.hevc_badge.configure(text="HEVC: On", text_color="#60a5fa")
        else:
            self.hevc_badge.configure(text="HEVC: Ready", text_color="#56d364")

    def set_unavailable(self):
        self.gpu_badge.configure(text="GPU: N/A", text_color="#f87171")
        self.hevc_badge.configure(text="HEVC: N/A", text_color="#f87171")


if _HAS_DND and TkinterDnD is not None:
    class _BaseCTk(ctk.CTk, TkinterDnD.DnDWrapper):  # type: ignore[misc]
        pass
else:
    class _BaseCTk(ctk.CTk):
        pass


def _asset_path(rel_path: str) -> str:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = os.path.join(meipass, rel_path)
        if os.path.isfile(cand):
            return cand
    return os.path.join(BASE_DIR, rel_path)


class MediaUtilitiesGUI(_BaseCTk):
    def __init__(self, initial_files: list[str] | None = None):
        super().__init__()
        if _HAS_DND and TkinterDnD is not None:
            try:
                self.TkdndVersion = TkinterDnD._require(self)
            except Exception:
                self.TkdndVersion = None
        else:
            self.TkdndVersion = None

        if os.name == "nt":
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MediaUtilities.Desktop.App")
            except Exception:
                pass
        self.title(f"Media Utilities v{APP_VERSION}")
        self._apply_app_icon()
        self._latest_release: ReleaseInfo | None = None
        self.geometry("760x475")
        self.minsize(680, 420)
        self.configure(fg_color=APP_BG)

        self._tooltips: list[_HoverTooltip] = []
        self._save_timer: str | None = None
        self._scroll_sync_timer: str | None = None
        self._loading = False
        self._running = False
        self._last_output_path: str | None = None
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
        self._bind_shortcuts_and_dnd()
        self._last_saved_settings = normalize_settings(self._config_data["last_settings"])
        self._last_written_json = json.dumps(self._config_data, sort_keys=True)
        self.apply_settings(self._config_data["last_settings"])
        self.flush_config(quiet=True)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        if not self.TkdndVersion:
            self.footer.append_log("Tip: install 'tkinterdnd2' to enable drag-and-drop.", "INFO")
        self.footer.append_log("Checking FFmpeg and encoders...", "INFO")
        self.after(120, self._detect_capabilities)
        self.after(1500, lambda: self._check_for_updates(silent=True))

        if initial_files:
            self.after(180, lambda: self._ingest_paths(initial_files, source_label="CLI"))

    def add_tooltip(self, widgets, text: str):
        targets = widgets if isinstance(widgets, list) else [widgets]
        for w in targets:
            self._tooltips.append(_HoverTooltip(w, text))

    def _apply_app_icon(self):
        ico_path = _asset_path(os.path.join("assets", "app_icon.ico"))
        png_path = _asset_path(os.path.join("assets", "app_icon.png"))
        if os.name == "nt" and os.path.isfile(ico_path):
            def _set_ico():
                try:
                    self.iconbitmap(ico_path)
                except Exception:
                    pass
            _set_ico()
            # CustomTkinter reapplies its default icon ~200ms after init on Windows
            self.after(220, _set_ico)
        elif os.path.isfile(png_path):
            try:
                self._app_icon_img = tk.PhotoImage(file=png_path)
                self.wm_iconphoto(True, self._app_icon_img)
            except Exception:
                pass

    def _build_ui(self):
        # 1. Slim 30px status bar pinned to very bottom (with Logs modal button)
        self.status_bar = JobStatusBar(self, add_tooltip=self.add_tooltip, app_version=APP_VERSION, on_check_update=self._on_version_clicked)
        self.status_bar.pack(side="bottom", fill="x")

        # 2. Compact 2-row header
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(side="top", fill="x", padx=20, pady=(14, 8))

        left = ctk.CTkFrame(hdr, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(left, text="Media Utilities", font=FONT_TITLE, text_color=TEXT_PRIMARY, anchor="w").pack(fill="x")
        self.subtitle_label = ctk.CTkLabel(
            left, text="", font=FONT_SUBTITLE, text_color=TEXT_MUTED, anchor="w"
        )
        self.subtitle_label.pack(fill="x")

        right = ctk.CTkFrame(hdr, fg_color="transparent")
        right.pack(side="right", anchor="e")

        self.mode_tabs = ctk.CTkSegmentedButton(
            right,
            values=TOOL_MODES,
            variable=self.tool_var,
            command=self._on_tool_changed,
            height=30,
            font=FONT_SMALL_BOLD,
            fg_color=SURFACE_BG,
            unselected_color=SURFACE_BG,
            unselected_hover_color=SURFACE_ALT,
            selected_color=DEFAULT_ACCENT,
            selected_hover_color=DEFAULT_ACCENT_HOVER,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
        )
        self.mode_tabs.pack(side="top", anchor="e")

        self.badges = _EncoderBadges(right, self.add_tooltip)
        self.badges.pack(side="top", anchor="e", pady=(5, 0))

        self.profile_bar = ProfileBar(
            self,
            config_data=self._config_data,
            get_settings=self.collect_settings,
            apply_settings=self.apply_settings,
            flush_config=self.flush_config,
            log=self.footer_log_proxy,
            add_tooltip=self.add_tooltip,
        )
        self.profile_bar.pack(side="top", fill="x", padx=20, pady=(0, 8))

        ctk.CTkFrame(self, height=1, fg_color=BORDER_SUBTLE).pack(side="top", fill="x", padx=20, pady=(0, 8))

        # 3. Auto-hiding scrollable workspace (scrollbar only appears when content overflows)
        self.stage = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_button_color="#262e3a",
            scrollbar_button_hover_color="#374254",
        )
        self.stage.pack(side="top", fill="both", expand=True, padx=14, pady=(0, 4))

        self.panel_slot = ctk.CTkFrame(self.stage, fg_color="transparent")
        self.panel_slot.pack(fill="x", expand=False)

        self.action_bar = JobActionBar(
            self.stage,
            on_run=self._start_active_tool,
            on_cancel=self._cancel_active_job,
            on_open_folder=self._open_output_folder,
            add_tooltip=self.add_tooltip,
        )
        self.action_bar.pack(fill="x", expand=False, pady=(10, 8))

        self.footer = JobFooter(self.action_bar, self.status_bar)

        self.compress_panel = CompressVideoPanel(
            self.panel_slot,
            DEFAULT_COMPRESS_DIR,
            self._on_setting_changed,
            self._save_if_dirty,
            self.footer.append_log,
            self.add_tooltip,
        )
        self.bg_panel = RemoveBgPanel(
            self.panel_slot,
            DEFAULT_BG_DIR,
            self._on_setting_changed,
            self._save_if_dirty,
            self.footer.append_log,
            self.add_tooltip,
        )
        self.pdf_panel = PdfToolsPanel(
            self.panel_slot,
            DEFAULT_PDF_DIR,
            self._on_setting_changed,
            self._save_if_dirty,
            self.footer.append_log,
            self.add_tooltip,
        )

        self._panels = {
            "Compress Video": self.compress_panel,
            "Remove BG": self.bg_panel,
            "PDF Tools": self.pdf_panel,
        }

        # Auto-hide scrollbar when all content fits cleanly in the viewport
        self.stage.bind("<Configure>", self._schedule_scrollbar_sync, add="+")
        try:
            self.stage._parent_canvas.bind("<Configure>", self._schedule_scrollbar_sync, add="+")
        except Exception:
            pass

        self.profile_bar.update_state()

    def _schedule_scrollbar_sync(self, _event=None):
        if self._scroll_sync_timer:
            try:
                self.after_cancel(self._scroll_sync_timer)
            except Exception:
                pass
        self._scroll_sync_timer = self.after(30, self._sync_scrollbar)

    def _sync_scrollbar(self):
        self._scroll_sync_timer = None
        try:
            canvas = self.stage._parent_canvas
            scrollbar = self.stage._scrollbar
            viewport_h = canvas.winfo_height()
            content_h = self.stage.winfo_reqheight()
            if viewport_h <= 1:
                return
            if content_h <= viewport_h + 2:
                scrollbar.grid_remove()
                canvas.yview_moveto(0.0)
            else:
                scrollbar.grid()
        except Exception:
            pass

    def footer_log_proxy(self, text: str, level: str = "INFO"):
        if hasattr(self, "footer"):
            self.footer.append_log(text, level)

    def _bind_shortcuts_and_dnd(self):
        self.bind_all("<Control-Return>", self._on_hotkey_run)
        self.bind_all("<Escape>", self._on_hotkey_cancel)
        self.bind_all("<Control-v>", self._on_hotkey_paste)
        self.bind_all("<Control-V>", self._on_hotkey_paste)
        self.bind_all("<Control-l>", lambda _e: self.footer.open_logs())
        self.bind_all("<Control-L>", lambda _e: self.footer.open_logs())

        if self.TkdndVersion and DND_FILES is not None:
            try:
                self.drop_target_register(DND_FILES)
                self.dnd_bind("<<Drop>>", self._on_drop_files)
            except Exception as exc:
                self.footer.append_log(f"Drag-and-drop init skipped: {exc}", "WARN")

    def _on_hotkey_run(self, _event=None):
        if not self._running:
            self._start_active_tool()
        return "break"

    def _on_hotkey_cancel(self, _event=None):
        if self._running:
            self._cancel_active_job()
            return "break"
        return None

    def _on_hotkey_paste(self, _event=None):
        files, note = grab_clipboard_files()
        if not files:
            return None
        self._ingest_paths(files, source_label=note or "Clipboard")
        return "break"

    def _on_drop_files(self, event):
        paths = parse_drop_paths(self, getattr(event, "data", ""))
        if not paths:
            return
        self._ingest_paths(paths, source_label="Dropped")

    def _ingest_paths(self, paths: list[str], source_label: str = "Loaded"):
        videos, images, pdfs, docxs = classify_paths(paths)
        active = self.tool_var.get()

        if docxs:
            if active != "PDF Tools":
                self._on_tool_changed("PDF Tools")
            self.pdf_panel.load_files(docxs, log_selection=False)
            self.footer.append_log(f"{source_label}: {len(docxs)} Word file(s) -> DOCX to PDF.", "INFO")
            return

        if videos:
            if active != "Compress Video":
                self._on_tool_changed("Compress Video")
            self.compress_panel.load_files(videos, log_selection=False)
            self.footer.append_log(f"{source_label}: {len(videos)} video(s) -> Compress Video.", "INFO")
            return

        if pdfs:
            if active != "PDF Tools":
                self._on_tool_changed("PDF Tools")
            self.pdf_panel.load_files(pdfs, log_selection=False)
            self.footer.append_log(f"{source_label}: {len(pdfs)} PDF(s) -> PDF Tools.", "INFO")
            return

        if images:
            if active == "PDF Tools" and self.pdf_panel.mode_var.get() == "Images to PDF":
                self.pdf_panel.load_files(images, log_selection=False)
                self.footer.append_log(f"{source_label}: {len(images)} image(s) -> Images to PDF.", "INFO")
            else:
                if active != "Remove BG":
                    self._on_tool_changed("Remove BG")
                self.bg_panel.load_files(images, log_selection=False)
                self.footer.append_log(f"{source_label}: {len(images)} image(s) -> Remove BG.", "INFO")
            return

        self.footer.append_log(f"{source_label}: no supported video, image, or PDF files found.", "WARN")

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
        self.mode_tabs.set(self.tool_var.get())
        self._switch_tool_ui(self.tool_var.get())
        self.profile_bar.set_silent_value(self._config_data["active_profile"])

    def _switch_tool_ui(self, tool: str):
        self.mode_tabs.set(tool)

        for panel in self._panels.values():
            panel.pack_forget()

        active_panel = self._panels.get(tool, self.compress_panel)
        active_panel.pack(fill="x", expand=False)
        self._schedule_scrollbar_sync()

        if tool == "Compress Video":
            self.subtitle_label.configure(text="Target-size video encoder  •  Drop files or Ctrl+V")
            self.footer.run_btn.configure(text="Compress")
            self.badges.pack(side="top", anchor="e", pady=(5, 0))
        elif tool == "Remove BG":
            self.subtitle_label.configure(text="Offline background removal  •  Drop image or Ctrl+V")
            self.footer.run_btn.configure(text="Remove BG")
            self.badges.pack_forget()
        else:
            self.subtitle_label.configure(text="Merge, extract pages, or convert images to PDF")
            self.footer.run_btn.configure(text="Run PDF Tool")
            self.badges.pack_forget()

    def _on_tool_changed(self, tool: str):
        self._switch_tool_ui(tool)
        self._on_setting_changed()

    def _save_if_dirty(self, quiet: bool = False) -> None:
        if self._loading:
            return
        current = normalize_settings(self.collect_settings())
        if current == self._last_saved_settings:
            return
        self._config_data["last_settings"] = current
        self._last_saved_settings = current
        self.flush_config(quiet=quiet)

    def _on_setting_changed(self):
        if self._loading:
            return
        self.profile_bar.update_state()
        current = normalize_settings(self.collect_settings())
        if current == self._last_saved_settings:
            if self._save_timer:
                try:
                    self.after_cancel(self._save_timer)
                except Exception:
                    pass
                self._save_timer = None
            return

        if self._save_timer:
            try:
                self.after_cancel(self._save_timer)
            except Exception:
                pass
            self._save_timer = None

        def _write():
            self._save_timer = None
            self._save_if_dirty(quiet=False)

        self.profile_bar.autosave_label.configure(text="Saving...", text_color="#60a5fa")
        self._save_timer = self.after(400, _write)

    def flush_config(self, quiet: bool = False, force: bool = False) -> None:
        try:
            serialized = json.dumps(self._config_data, sort_keys=True)
            if not force and serialized == self._last_written_json:
                return
            save_config_store(self._config_data)
            self._last_written_json = serialized
            self._last_saved_settings = normalize_settings(self._config_data.get("last_settings"))
            if not quiet:
                self.profile_bar.autosave_label.configure(
                    text=f"Saved {datetime.now().strftime('%H:%M:%S')}", text_color="#56d364"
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
            creationflags=_NO_WINDOW,
        )
        return res.returncode == 0

    def _detect_capabilities(self):
        def _probe():
            try:
                self.ffmpeg_bin = find_binary("ffmpeg")
                ffprobe = find_binary("ffprobe")
            except Exception as first_exc:
                if os.name == "nt":
                    try:
                        self.after(0, lambda: self.footer.set_running(True))
                        self.ffmpeg_bin, ffprobe = download_windows_ffmpeg(
                            dest_dir=FFMPEG_DIR,
                            progress_cb=self.footer.update_progress,
                            log_cb=self.footer.append_log,
                        )
                    except Exception as dl_exc:
                        self.footer.append_log(f"FFmpeg auto-download failed: {dl_exc}", "ERR")
                        self.footer.update_progress("FFmpeg missing", 0.0)
                        self.after(0, lambda: self.footer.set_theme_variant("error"))
                        self.after(
                            0, lambda: self.compress_panel.set_capabilities(None, False, {}, self.badges)
                        )
                        return
                    finally:
                        self.after(0, lambda: self.footer.set_running(False))
                else:
                    self.footer.append_log(f"FFmpeg not found: {first_exc}", "ERR")
                    self.after(
                        0, lambda: self.compress_panel.set_capabilities(None, False, {}, self.badges)
                    )
                    return

            self.ffprobe_bin = ffprobe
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
            self.footer.update_progress("Ready", 0.0)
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

        target = self._last_output_path if (self._last_output_path and os.path.isfile(self._last_output_path)) else out_val
        reveal_in_file_manager(target, fb)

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
        self._running = True
        self._last_output_path = None
        self.footer.set_running(True)
        self.footer.set_theme_variant("default")
        self.footer.update_progress("Starting...", 0.0)

        orig_popen = subprocess.Popen
        cancel_event = self._cancel_event
        active_procs = self._active_procs
        active_procs_lock = self._active_procs_lock

        class _TrackedPopen(orig_popen):
            def __init__(self, *args, **kwargs):
                if os.name == "nt" and "creationflags" not in kwargs:
                    kwargs["creationflags"] = _NO_WINDOW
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
                result = fn()
                if isinstance(result, str) and os.path.isfile(result):
                    self._last_output_path = result
                elif isinstance(result, list) and result and isinstance(result[0], str) and os.path.isfile(result[0]):
                    self._last_output_path = result[0]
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
                self._running = False
                self.after(0, lambda: self.footer.set_running(False))

        threading.Thread(target=_worker, daemon=True).start()

    def _start_active_tool(self):
        self._save_if_dirty(quiet=True)
        tool = self.tool_var.get()

        if tool == "Compress Video":
            params = self.compress_panel.get_job_params()
            if not params:
                return
            inputs, mb, out_p, max_h, threads = params
            out_fmt = self.compress_panel.selected_output_format()
            preset = self.compress_panel.preset_var.get()
            max_fps = self.compress_panel.selected_max_fps()
            audio_kbps, mute_audio = self.compress_panel.selected_audio_option()
            use_gpu = self.compress_panel.gpu_var.get()
            use_hevc = self.compress_panel.hevc_var.get()
            utilization = self.compress_panel.utilization_var.get()
            auto_scale = self.compress_panel.auto_scale_var.get()
            force = self.compress_panel.force_var.get()
            out_dir = self.compress_panel.last_dir

            self.footer.append_log(
                f"Compress ({len(inputs)} file(s)) | {out_fmt.upper()} | Target: {mb} MB | Preset: {preset}", "INFO"
            )

            def _run_compress():
                last_saved = None
                total = len(inputs)
                for idx, in_p in enumerate(inputs):
                    if self._cancel_event.is_set():
                        break
                    prefix = f"[{idx + 1}/{total}] " if total > 1 else ""

                    def _cb(lbl, frac, i=idx, pfx=prefix):
                        overall = (i + min(max(frac, 0.0), 1.0)) / total
                        self.footer.update_progress(f"{pfx}{lbl}", overall)

                    res = compress_to_target_size(
                        input_path=in_p,
                        target_mb=mb,
                        output_path=out_p if total == 1 else None,
                        output_dir=out_dir,
                        output_format=out_fmt,
                        preset=preset,
                        audio_kbps=audio_kbps,
                        mute_audio=mute_audio,
                        use_gpu=use_gpu,
                        use_hevc=use_hevc,
                        max_height=max_h,
                        max_fps=max_fps,
                        auto_scale=auto_scale,
                        threads=threads,
                        utilization=utilization,
                        force=force,
                        progress_callback=_cb,
                    )
                    if isinstance(res, str) and os.path.isfile(res):
                        last_saved = res
                    elif out_p and os.path.isfile(out_p):
                        last_saved = out_p
                return last_saved

            self._run_in_thread(_run_compress)

        elif tool == "Remove BG":
            params = self.bg_panel.get_job_params()
            if not params:
                return
            inputs, out_p, model, matting, bg_color, force = params
            out_dir = self.bg_panel.last_dir
            self.footer.append_log(f"Remove BG ({len(inputs)} file(s)) -> Model: {model}", "INFO")

            def _run_bg():
                last_saved = None
                total = len(inputs)
                for idx, in_p in enumerate(inputs):
                    if self._cancel_event.is_set():
                        break
                    prefix = f"[{idx + 1}/{total}] " if total > 1 else ""

                    def _cb(lbl, frac, i=idx, pfx=prefix):
                        overall = (i + min(max(frac, 0.0), 1.0)) / total
                        self.footer.update_progress(f"{pfx}{lbl}", overall)

                    saved = remove_image_background(
                        input_path=in_p,
                        output_path=out_p if total == 1 else None,
                        output_dir=out_dir,
                        model=model,
                        alpha_matting=matting,
                        bg_color=bg_color,
                        force=force,
                        progress_callback=_cb,
                    )
                    last_saved = saved
                    note = f"Saved ({idx + 1}/{total}):" if total > 1 else "Saved result:"
                    self.after(0, lambda p=saved, n=note: self.bg_panel.set_preview(p, n))
                return last_saved

            self._run_in_thread(_run_bg)

        else:
            params = self.pdf_panel.get_job_params()
            if not params:
                return
            mode, files, out_p, ranges, force, extract_fmt, dpi = params
            out_dir = self.pdf_panel.last_dir
            self.footer.append_log(f"PDF Tools -> {mode} ({len(files)} file(s))", "INFO")
            if mode == "Merge PDFs":
                self._run_in_thread(
                    lambda: merge_pdfs(files, out_p, out_dir, force, self.footer.update_progress)
                )
            elif mode == "Split / Extract Pages":
                if extract_fmt in ("PNG", "JPG"):
                    self._run_in_thread(
                        lambda: pdf_to_images(
                            files[0], ranges, out_p, out_dir, extract_fmt, dpi, force, self.footer.update_progress
                        )
                    )
                elif extract_fmt == "Split PDFs":
                    self._run_in_thread(
                        lambda: split_pdf_to_individual_pdfs(
                            files[0], ranges, out_p, out_dir, force, self.footer.update_progress
                        )
                    )
                else:
                    self._run_in_thread(
                        lambda: split_extract_pdf(
                            files[0], ranges, out_p, out_dir, force, self.footer.update_progress
                        )
                    )
            elif mode == "PDF to DOCX":
                self._run_in_thread(
                    lambda: pdf_to_docx(files[0], out_p, out_dir, force, self.footer.update_progress)
                )
            elif mode == "DOCX to PDF":
                self._run_in_thread(
                    lambda: docx_to_pdf(files[0], out_p, out_dir, force, self.footer.update_progress)
                )
            else:
                self._run_in_thread(
                    lambda: images_to_pdf(files, out_p, out_dir, force, self.footer.update_progress)
                )

    def _on_version_clicked(self):
        if self._latest_release is not None and is_newer_version(self._latest_release.version, APP_VERSION):
            UpdateDialog(self, self._latest_release, on_exit_for_update=self._on_close)
            return
        self._check_for_updates(silent=False)

    def _check_for_updates(self, silent: bool = True):
        if not silent:
            self.footer.append_log("Checking GitHub for updates...", "INFO")

        def _worker():
            try:
                rel = fetch_latest_release(timeout=10)
            except Exception as exc:
                if not silent:
                    self.footer.append_log(f"Update check failed: {exc}", "WARN")
                return

            if is_newer_version(rel.version, APP_VERSION):
                self._latest_release = rel
                self.footer.append_log(
                    f"Update available: {rel.tag_name} (current v{APP_VERSION}). Click '{rel.tag_name}' in status bar.",
                    "INFO",
                )
                self.after(0, lambda r=rel: self.status_bar.set_update_available(r.tag_name))
                if not silent:
                    self.after(0, lambda r=rel: UpdateDialog(self, r, on_exit_for_update=self._on_close))
            elif not silent:
                self.footer.append_log(f"You are on the latest version (v{APP_VERSION}).", "OK")
                self.after(
                    0,
                    lambda: messagebox.showinfo(
                        "Up to Date", f"Media Utilities v{APP_VERSION} is already the latest release."
                    ),
                )

        threading.Thread(target=_worker, daemon=True).start()

    def _on_close(self):
        self._cancel_active_job()
        self.compress_panel.cancel_timers()
        if self._save_timer:
            try:
                self.after_cancel(self._save_timer)
            except Exception:
                pass
        if self._scroll_sync_timer:
            try:
                self.after_cancel(self._scroll_sync_timer)
            except Exception:
                pass
        self._save_if_dirty(quiet=True)
        self.destroy()


if __name__ == "__main__":
    cli_files = [arg for arg in sys.argv[1:] if os.path.isfile(arg)]
    app = MediaUtilitiesGUI(initial_files=cli_files or None)
    app.mainloop()