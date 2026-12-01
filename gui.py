from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import tkinter as tk
from datetime import datetime

import customtkinter as ctk

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    _HAS_DND = True
except ImportError:
    DND_FILES = None
    TkinterDnD = None
    _HAS_DND = False

import contextlib

from builders.bg_remove.remover import remove_image_background
from builders.compress_video.compress import (
    compress_to_target_size,
    detect_gpu_encoder,
    find_binary,
    test_encoder,
)
from builders.pdf_tools.pdf_ops import (
    docx_to_pdf,
    images_to_pdf,
    merge_pdfs,
    pdf_to_docx,
    pdf_to_images,
    split_extract_pdf,
    split_pdf_to_individual_pdfs,
)
from shared.config_store import (
    load_config_store_with_status,
    normalize_settings,
    save_config_store,
)
from shared.constants import ToolMode
from shared.dialogs import show_error
from shared.job_footer import JobActionBar, JobFooter, JobStatusBar
from shared.job_runner import JobCancelledError, JobRunner
from shared.logging_setup import LOG_LEVEL_OK, UiLogRecord, configure_logging, get_logger
from shared.panels.bg_panel import BgJobSpec, RemoveBgPanel
from shared.panels.compress_panel import CompressJobSpec, CompressVideoPanel
from shared.panels.pdf_panel import PdfJobSpec, PdfToolsPanel
from shared.paths import APP_PATHS
from shared.profile_bar import ProfileBar
from shared.quick_io import (
    classify_paths,
    cleanup_clipboard_temp_files,
    grab_clipboard_files,
    parse_drop_paths,
    reveal_in_file_manager,
)
from shared.tool_bootstrap import download_windows_ffmpeg
from shared.ui_helpers import _HoverTooltip
from shared.ui_styles import (
    APP_BG,
    BORDER_SUBTLE,
    DEFAULT_ACCENT,
    DEFAULT_ACCENT_HOVER,
    DONE_TEXT,
    DROP_HIGHLIGHT,
    ERR_TEXT,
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
from shared.updater import (
    UpdateDialog,
    fetch_latest_release,
    fetch_release_history,
    get_app_version,
    is_newer_version,
)
from shared.updater_core import ReleaseInfo
from shared.validators import clean_path

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

logger = get_logger(__name__)

TOOL_MODES: list[str] = [m.value for m in ToolMode]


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

    def update_state(
        self, gpu_label: str | None, gpu_active: bool, hevc_supported: bool, hevc_active: bool
    ) -> None:
        if not gpu_label:
            self.gpu_badge.configure(text="GPU: Off", text_color=TEXT_MUTED)
        elif gpu_active:
            self.gpu_badge.configure(text=f"GPU: {gpu_label}", text_color="#60a5fa")
        else:
            self.gpu_badge.configure(text=f"GPU: {gpu_label.split()[0]} (Off)", text_color=TEXT_SECONDARY)

        if not hevc_supported:
            self.hevc_badge.configure(text="HEVC: N/A", text_color=TEXT_MUTED)
        elif hevc_active:
            self.hevc_badge.configure(text="HEVC: On", text_color="#60a5fa")
        else:
            self.hevc_badge.configure(text="HEVC: Ready", text_color=DONE_TEXT)

    def set_unavailable(self) -> None:
        self.gpu_badge.configure(text="GPU: N/A", text_color=ERR_TEXT)
        self.hevc_badge.configure(text="HEVC: N/A", text_color=ERR_TEXT)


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
    return os.path.join(APP_PATHS.install_dir, rel_path)


class MediaUtilitiesGUI(_BaseCTk):
    def __init__(self, initial_files: list[str] | None = None):
        super().__init__()
        _, self._ui_log_queue, self._log_file_path = configure_logging(APP_PATHS.logs_dir)

        if _HAS_DND and TkinterDnD is not None:
            try:
                self.TkdndVersion = TkinterDnD._require(self)
            except Exception as exc:
                logger.warning("TkDnD init failed: %s", exc)
                self.TkdndVersion = None
        else:
            self.TkdndVersion = None

        if os.name == "nt":
            with contextlib.suppress(Exception):
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MediaUtilities.Desktop.App")

        app_ver = get_app_version()
        self.title(f"Media Utilities v{app_ver}")
        self._apply_app_icon()
        self._latest_release: ReleaseInfo | None = None
        self._release_history: list[ReleaseInfo] = []
        self.geometry("960x540")
        self.minsize(800, 450)
        self.configure(fg_color=APP_BG)

        self._save_timer: str | None = None
        self._scroll_sync_timer: str | None = None
        self._queue_poll_timer: str | None = None
        self._loading = False
        self._closing = False
        self._last_output_paths: dict[str, str | None] = {m: None for m in TOOL_MODES}

        self._progress_lock = threading.Lock()
        self._pending_progress: tuple[str, float] | None = None
        self.job_runner = JobRunner()

        self._config_data, config_notice = load_config_store_with_status()
        self.tool_var = tk.StringVar(value=self._config_data["last_settings"]["tool"])

        self.ffmpeg_bin: str | None = None
        self.ffprobe_bin: str | None = None
        self.has_libx265 = False
        self.gpu_encoders: dict[bool, tuple[str, str] | None] = {False: None, True: None}

        self._build_ui(app_ver)
        self._bind_shortcuts_and_dnd()
        self._last_saved_settings = normalize_settings(self._config_data["last_settings"])
        self._last_written_json = json.dumps(self._config_data, sort_keys=True)
        self.apply_settings(self._config_data["last_settings"])
        self.flush_config(quiet=True)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._schedule_queue_poll()

        cleanup_clipboard_temp_files(max_age_hours=24.0)
        if config_notice:
            self._emit_log(config_notice, "WARN")
        if not self.TkdndVersion:
            self._emit_log("Tip: install 'tkinterdnd2' to enable drag-and-drop.", "INFO")
        storage_mode = "Portable" if APP_PATHS.is_portable else "User AppData"
        self._emit_log(f"Storage mode: {storage_mode} ({APP_PATHS.data_dir})", "INFO")
        self._emit_log("Checking FFmpeg and encoders...", "INFO")

        self.after(120, self._detect_capabilities)
        self.after(1500, lambda: self._check_for_updates(silent=True))

        if initial_files:
            self.after(180, lambda: self._ingest_paths(initial_files, source_label="CLI"))

    def add_tooltip(self, widgets, text: str) -> None:
        targets = widgets if isinstance(widgets, list) else [widgets]
        for w in targets:
            _HoverTooltip(w, text)

    def _apply_app_icon(self) -> None:
        ico_path = _asset_path(os.path.join("assets", "app_icon.ico"))
        png_path = _asset_path(os.path.join("assets", "app_icon.png"))
        if os.name == "nt" and os.path.isfile(ico_path):
            def _set_ico() -> None:
                try:
                    if self.winfo_exists():
                        self.iconbitmap(ico_path)
                except tk.TclError:
                    pass

            _set_ico()
            self.after(220, _set_ico)
        elif os.path.isfile(png_path):
            try:
                self._app_icon_img = tk.PhotoImage(file=png_path)
                self.wm_iconphoto(True, self._app_icon_img)
            except tk.TclError:
                pass

    def _emit_log(self, text: str, level: str = "INFO") -> None:
        lvl = level.upper()
        if lvl == "ERR":
            logger.error("%s", text)
        elif lvl == "WARN":
            logger.warning("%s", text)
        elif lvl == "OK":
            logger.log(LOG_LEVEL_OK, "%s", text)
        else:
            logger.info("%s", text)

    def _enqueue_progress(self, label: str, fraction: float) -> None:
        with self._progress_lock:
            self._pending_progress = (label, min(max(fraction, 0.0), 1.0))

    def _schedule_queue_poll(self) -> None:
        if self._closing:
            return
        self._queue_poll_timer = self.after(60, self._drain_ui_queues)

    def _drain_ui_queues(self) -> None:
        self._queue_poll_timer = None
        if self._closing or not self.winfo_exists():
            return

        drained = 0
        while drained < 100:
            try:
                rec: UiLogRecord = self._ui_log_queue.get_nowait()
            except Exception:
                break
            self.status_bar.append_log_now(rec.message, rec.level, rec.timestamp)
            drained += 1

        with self._progress_lock:
            prog = self._pending_progress
            self._pending_progress = None
        if prog is not None:
            self.status_bar.update_progress_now(prog[0], prog[1])

        self._schedule_queue_poll()

    def _build_ui(self, app_ver: str) -> None:
        # 1. Pinned bottom status bar
        self.status_bar = JobStatusBar(
            self,
            add_tooltip=self.add_tooltip,
            app_version=app_ver,
            on_check_update=self._on_version_clicked,
        )
        self.status_bar.pack(side="bottom", fill="x")

        # 2. Pinned action bar directly above status bar (never scrolls out of view)
        action_wrap = ctk.CTkFrame(self, fg_color=APP_BG)
        action_wrap.pack(side="bottom", fill="x", padx=20, pady=(4, 8))
        self.action_bar = JobActionBar(
            action_wrap,
            on_run=self._start_active_tool,
            on_cancel=self._cancel_active_job,
            on_open_folder=self._open_output_folder,
            add_tooltip=self.add_tooltip,
        )
        self.action_bar.pack(fill="x")

        self.footer = JobFooter(
            self.action_bar,
            self.status_bar,
            progress_sink=self._enqueue_progress,
            log_sink=self._emit_log,
        )

        # 3. Header
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(side="top", fill="x", padx=20, pady=(14, 8))

        left = ctk.CTkFrame(hdr, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(left, text="Media Utilities", font=FONT_TITLE, text_color=TEXT_PRIMARY, anchor="w").pack(
            fill="x"
        )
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
            log=self._emit_log,
            add_tooltip=self.add_tooltip,
        )
        self.profile_bar.pack(side="top", fill="x", padx=20, pady=(0, 8))

        ctk.CTkFrame(self, height=1, fg_color=BORDER_SUBTLE).pack(side="top", fill="x", padx=20, pady=(0, 6))

        # 4. Drop-highlightable scrollable workspace
        self.workspace_border = ctk.CTkFrame(
            self, fg_color="transparent", border_width=2, border_color=APP_BG, corner_radius=10
        )
        self.workspace_border.pack(side="top", fill="both", expand=True, padx=12, pady=(0, 4))

        self.stage = ctk.CTkScrollableFrame(
            self.workspace_border,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_button_color="#262e3a",
            scrollbar_button_hover_color="#374254",
        )
        self.stage.pack(fill="both", expand=True, padx=4, pady=4)

        self.panel_slot = ctk.CTkFrame(self.stage, fg_color="transparent")
        self.panel_slot.pack(fill="x", expand=False)

        self.compress_panel = CompressVideoPanel(
            self.panel_slot,
            APP_PATHS.default_compress_dir,
            self._on_setting_changed,
            self._save_if_dirty,
            self._emit_log,
            self.add_tooltip,
        )
        self.bg_panel = RemoveBgPanel(
            self.panel_slot,
            APP_PATHS.default_bg_dir,
            self._on_setting_changed,
            self._save_if_dirty,
            self._emit_log,
            self.add_tooltip,
        )
        self.pdf_panel = PdfToolsPanel(
            self.panel_slot,
            APP_PATHS.default_pdf_dir,
            self._on_setting_changed,
            self._save_if_dirty,
            self._emit_log,
            self.add_tooltip,
        )

        self._panels = {
            ToolMode.COMPRESS_VIDEO.value: self.compress_panel,
            ToolMode.REMOVE_BG.value: self.bg_panel,
            ToolMode.PDF_TOOLS.value: self.pdf_panel,
        }

        self.stage.bind("<Configure>", self._schedule_scrollbar_sync, add="+")
        with contextlib.suppress(Exception):
            self.stage._parent_canvas.bind("<Configure>", self._schedule_scrollbar_sync, add="+")

        self.profile_bar.update_state()

    def _schedule_scrollbar_sync(self, _event=None) -> None:
        if self._scroll_sync_timer:
            with contextlib.suppress(tk.TclError, ValueError):
                self.after_cancel(self._scroll_sync_timer)
        self._scroll_sync_timer = self.after(30, self._sync_scrollbar)

    def _sync_scrollbar(self) -> None:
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

    def _bind_shortcuts_and_dnd(self) -> None:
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
                self.dnd_bind("<<DropEnter>>", lambda _e: self._set_drop_highlight(True))
                self.dnd_bind("<<DropLeave>>", lambda _e: self._set_drop_highlight(False))
            except Exception as exc:
                self._emit_log(f"Drag-and-drop init skipped: {exc}", "WARN")

    def _set_drop_highlight(self, active: bool) -> None:
        if self._closing or not self.winfo_exists():
            return
        color = DROP_HIGHLIGHT if (active and not self.job_runner.is_running) else APP_BG
        self.workspace_border.configure(border_color=color)

    def _on_hotkey_run(self, _event=None) -> str:
        if not self.job_runner.is_running:
            self._start_active_tool()
        return "break"

    def _on_hotkey_cancel(self, event=None) -> str | None:
        if event is not None and event.widget is not None:
            try:
                if event.widget.winfo_toplevel() is not self:
                    return None
            except tk.TclError:
                return None
        if self.job_runner.is_running:
            self._cancel_active_job()
            return "break"
        return None

    def _on_hotkey_paste(self, _event=None) -> str | None:
        if self.job_runner.is_running:
            return "break"

        focused = self.focus_get()
        if isinstance(focused, (tk.Entry, tk.Text)):
            try:
                clip_txt = self.clipboard_get()
                if clip_txt and not os.path.isfile(clean_path(clip_txt)):
                    return None
            except tk.TclError:
                pass

        files, note = grab_clipboard_files()
        if not files:
            return None
        self._ingest_paths(files, source_label=note or "Clipboard")
        return "break"

    def _on_drop_files(self, event) -> None:
        self._set_drop_highlight(False)
        if self.job_runner.is_running:
            self._emit_log("Cannot drop files while a job is running.", "WARN")
            return
        paths = parse_drop_paths(self, getattr(event, "data", ""))
        if paths:
            self._ingest_paths(paths, source_label="Dropped")

    def _ingest_paths(self, paths: list[str], source_label: str = "Loaded") -> None:
        videos, images, pdfs, docxs = classify_paths(paths)
        active = self.tool_var.get()

        present_groups = [
            (name, len(lst))
            for name, lst in (("Word", docxs), ("video", videos), ("PDF", pdfs), ("image", images))
            if lst
        ]

        if docxs:
            if len(present_groups) > 1:
                self._emit_log(
                    f"{source_label}: mixed file types dropped — loading {len(docxs)} Word file(s) and skipping other types.",
                    "WARN",
                )
            if active != ToolMode.PDF_TOOLS.value:
                self._on_tool_changed(ToolMode.PDF_TOOLS.value)
            self.pdf_panel.load_files(docxs, log_selection=False)
            self._emit_log(f"{source_label}: {len(docxs)} Word file(s) -> DOCX to PDF.", "INFO")
            return

        if videos:
            if len(present_groups) > 1:
                self._emit_log(
                    f"{source_label}: mixed file types dropped — loading {len(videos)} video(s) and skipping other types.",
                    "WARN",
                )
            if active != ToolMode.COMPRESS_VIDEO.value:
                self._on_tool_changed(ToolMode.COMPRESS_VIDEO.value)
            self.compress_panel.load_files(videos, log_selection=False)
            self._emit_log(f"{source_label}: {len(videos)} video(s) -> Compress Video.", "INFO")
            return

        if pdfs:
            if len(present_groups) > 1:
                self._emit_log(
                    f"{source_label}: mixed file types dropped — loading {len(pdfs)} PDF(s) and skipping images.",
                    "WARN",
                )
            if active != ToolMode.PDF_TOOLS.value:
                self._on_tool_changed(ToolMode.PDF_TOOLS.value)
            self.pdf_panel.load_files(pdfs, log_selection=False)
            self._emit_log(f"{source_label}: {len(pdfs)} PDF(s) -> PDF Tools.", "INFO")
            return

        if images:
            if active == ToolMode.PDF_TOOLS.value and self.pdf_panel.mode_var.get() == "Images to PDF":
                self.pdf_panel.load_files(images, log_selection=False)
                self._emit_log(f"{source_label}: {len(images)} image(s) -> Images to PDF.", "INFO")
            else:
                if active != ToolMode.REMOVE_BG.value:
                    self._on_tool_changed(ToolMode.REMOVE_BG.value)
                self.bg_panel.load_files(images, log_selection=False)
                self._emit_log(f"{source_label}: {len(images)} image(s) -> Remove BG.", "INFO")
            return

        self._emit_log(f"{source_label}: no supported video, image, or PDF files found.", "WARN")

    def collect_settings(self) -> dict:
        data = {"tool": self.tool_var.get()}
        for attr in ("compress_panel", "bg_panel", "pdf_panel"):
            panel = getattr(self, attr, None)
            if panel is not None:
                data.update(panel.collect_dict())
        return data

    def apply_settings(self, cfg: dict) -> None:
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

    def _switch_tool_ui(self, tool: str) -> None:
        self.mode_tabs.set(tool)

        for panel in self._panels.values():
            panel.pack_forget()

        active_panel = self._panels.get(tool, self.compress_panel)
        active_panel.pack(fill="x", expand=False)
        self._schedule_scrollbar_sync()

        if tool == ToolMode.COMPRESS_VIDEO.value:
            self.subtitle_label.configure(text="Target-size video encoder  •  Drop files or Ctrl+V")
            self.footer.run_btn.configure(text="Compress")
            self.badges.pack(side="top", anchor="e", pady=(5, 0))
        elif tool == ToolMode.REMOVE_BG.value:
            self.subtitle_label.configure(text="Offline background removal  •  Drop image or Ctrl+V")
            self.footer.run_btn.configure(text="Remove BG")
            self.badges.pack_forget()
        else:
            self.subtitle_label.configure(text="Merge, extract pages, or convert images to PDF")
            self.footer.run_btn.configure(text="Run PDF Tool")
            self.badges.pack_forget()

    def _on_tool_changed(self, tool: str) -> None:
        if self.job_runner.is_running:
            self.mode_tabs.set(self.tool_var.get())
            return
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

    def _on_setting_changed(self) -> None:
        if self._loading:
            return
        self.profile_bar.update_state()
        current = normalize_settings(self.collect_settings())
        if current == self._last_saved_settings:
            if self._save_timer:
                with contextlib.suppress(tk.TclError, ValueError):
                    self.after_cancel(self._save_timer)
                self._save_timer = None
            return

        if self._save_timer:
            with contextlib.suppress(tk.TclError, ValueError):
                self.after_cancel(self._save_timer)
            self._save_timer = None

        def _write() -> None:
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
                    text=f"Saved {datetime.now().strftime('%H:%M:%S')}", text_color=DONE_TEXT
                )
        except Exception as exc:
            logger.warning("Config save failed: %s", exc)
            if not quiet:
                self._emit_log(f"Save failed: {exc}", "WARN")

    def _set_job_lock_state(self, running: bool) -> None:
        self.footer.set_running(running)
        self.mode_tabs.configure(state="disabled" if running else "normal")
        self.profile_bar.set_enabled(not running)
        for panel in self._panels.values():
            panel.set_controls_enabled(not running)

    def _detect_capabilities(self) -> None:
        def _probe() -> None:
            try:
                self.ffmpeg_bin = find_binary("ffmpeg")
                ffprobe = find_binary("ffprobe")
            except Exception as first_exc:
                if os.name == "nt":
                    try:
                        self.after(0, lambda: self.footer.set_running(True))
                        self.ffmpeg_bin, ffprobe = download_windows_ffmpeg(
                            dest_dir=APP_PATHS.ffmpeg_dir,
                            progress_cb=self._enqueue_progress,
                            log_cb=self._emit_log,
                        )
                    except Exception as dl_exc:
                        logger.exception("FFmpeg auto-download failed: %s", dl_exc)
                        self._emit_log(f"FFmpeg auto-download failed: {dl_exc}", "ERR")
                        self._enqueue_progress("FFmpeg missing", 0.0)
                        self.after(0, lambda: self.footer.set_theme_variant("error"))
                        self.after(
                            0,
                            lambda: self.compress_panel.set_capabilities(
                                None, False, {}, self.badges.update_state
                            ),
                        )
                        self.after(0, self.badges.set_unavailable)
                        return
                    finally:
                        self.after(0, lambda: self.footer.set_running(False))
                else:
                    self._emit_log(f"FFmpeg not found: {first_exc}", "ERR")
                    self.after(
                        0,
                        lambda: self.compress_panel.set_capabilities(
                            None, False, {}, self.badges.update_state
                        ),
                    )
                    self.after(0, self.badges.set_unavailable)
                    return

            self.ffprobe_bin = ffprobe
            self.has_libx265 = test_encoder(self.ffmpeg_bin, "libx265")
            for use_hevc in (False, True):
                self.gpu_encoders[use_hevc] = detect_gpu_encoder(self.ffmpeg_bin, use_hevc)

            self._emit_log(
                f"Encoders: GPU H.264={self.gpu_encoders[False]}, HEVC={self.gpu_encoders[True]}",
                "INFO",
            )
            self._enqueue_progress("Ready", 0.0)
            self.after(
                0,
                lambda: self.compress_panel.set_capabilities(
                    ffprobe, self.has_libx265, self.gpu_encoders, self.badges.update_state
                ),
            )

        threading.Thread(target=_probe, daemon=True).start()

    def _open_output_folder(self) -> None:
        tool = self.tool_var.get()
        panel = self._panels.get(tool, self.compress_panel)
        out_val, fb = panel.get_output_target()
        last_path = self._last_output_paths.get(tool)
        target = last_path if (last_path and os.path.isfile(last_path)) else out_val
        ok, msg = reveal_in_file_manager(target, fb)
        if not ok:
            self._emit_log(msg, "WARN")

    def _cancel_active_job(self) -> None:
        if not self.job_runner.is_running:
            return
        self.footer.set_cancelling()
        self._emit_log("Cancelling active job...", "WARN")
        self.job_runner.cancel()

    def _start_job(self, tool_name: str, work_fn) -> None:
        self._last_output_paths[tool_name] = None
        self._set_job_lock_state(True)
        self.footer.set_theme_variant("default")
        self._enqueue_progress("Starting...", 0.0)

        def _on_done(result) -> None:
            if isinstance(result, str) and os.path.isfile(result):
                self._last_output_paths[tool_name] = result
            elif isinstance(result, list) and result and isinstance(result[0], str) and os.path.isfile(result[0]):
                self._last_output_paths[tool_name] = result[0]
            self._enqueue_progress("Completed", 1.0)
            self._emit_log("Done.", "OK")
            if not self._closing:
                self.after(0, lambda: self.footer.set_theme_variant("done"))

        def _on_cancelled() -> None:
            self._enqueue_progress("Cancelled", 0.0)
            self._emit_log("Job cancelled.", "WARN")
            if not self._closing:
                self.after(0, lambda: self.footer.set_theme_variant("error"))

        def _on_error(exc: Exception) -> None:
            self._enqueue_progress("Failed", 0.0)
            self._emit_log(str(exc), "ERR")
            if not self._closing:
                self.after(0, lambda: self.footer.set_theme_variant("error"))
                self.after(0, lambda msg=str(exc): show_error(self, "Error", msg))

        def _on_finally() -> None:
            if not self._closing:
                self.after(0, lambda: self._set_job_lock_state(False))

        if not self.job_runner.start(
            work_fn,
            on_done=_on_done,
            on_cancelled=_on_cancelled,
            on_error=_on_error,
            on_finally=_on_finally,
        ):
            self._set_job_lock_state(False)

    def _start_active_tool(self) -> None:
        if self.job_runner.is_running:
            return
        self._save_if_dirty(quiet=True)
        tool = self.tool_var.get()

        if tool == ToolMode.COMPRESS_VIDEO.value:
            spec = self.compress_panel.get_job_spec()
            if spec is None:
                return
            self._emit_log(
                f"Compress ({len(spec.inputs)} file(s)) | {spec.output_format.upper()} | "
                f"Target: {spec.target_mb:g} MB | Preset: {spec.preset}",
                "INFO",
            )
            self._start_job(tool, lambda ce, pr, s=spec: self._run_compress_job(s, ce, pr))

        elif tool == ToolMode.REMOVE_BG.value:
            spec_bg = self.bg_panel.get_job_spec()
            if spec_bg is None:
                return
            self._emit_log(f"Remove BG ({len(spec_bg.inputs)} file(s)) -> Model: {spec_bg.model}", "INFO")
            self._start_job(tool, lambda ce, _pr, s=spec_bg: self._run_bg_job(s, ce))

        else:
            spec_pdf = self.pdf_panel.get_job_spec()
            if spec_pdf is None:
                return
            self._emit_log(f"PDF Tools -> {spec_pdf.mode} ({len(spec_pdf.files)} file(s))", "INFO")
            self._start_job(tool, lambda ce, pr, s=spec_pdf: self._run_pdf_job(s, ce, pr))

    def _run_compress_job(self, spec: CompressJobSpec, cancel_event: threading.Event, process_registry) -> str | None:
        last_saved: str | None = None
        total = len(spec.inputs)
        sizes = [max(1, os.path.getsize(p)) for p in spec.inputs]
        total_bytes = sum(sizes)
        done_bytes = 0

        for idx, (in_p, fsize) in enumerate(zip(spec.inputs, sizes, strict=False)):
            if cancel_event.is_set():
                raise JobCancelledError("Compression cancelled.")
            prefix = f"[{idx + 1}/{total}] " if total > 1 else ""

            def _cb(lbl: str, frac: float, base_b: int = done_bytes, cur_b: int = fsize, pfx: str = prefix) -> None:
                overall = (base_b + cur_b * min(max(frac, 0.0), 1.0)) / total_bytes
                self._enqueue_progress(f"{pfx}{lbl}", overall)

            res = compress_to_target_size(
                input_path=in_p,
                target_mb=spec.target_mb,
                output_path=spec.output_path if total == 1 else None,
                output_dir=spec.output_dir,
                output_format=spec.output_format,
                preset=spec.preset,
                audio_kbps=spec.audio_kbps,
                mute_audio=spec.mute_audio,
                use_gpu=spec.use_gpu,
                use_hevc=spec.use_hevc,
                max_height=spec.max_height,
                max_fps=spec.max_fps,
                auto_scale=spec.auto_scale,
                threads=spec.threads,
                utilization=spec.utilization,
                force=spec.force,
                progress_callback=_cb,
                cancel_event=cancel_event,
                process_registry=process_registry,
                cached_gpu_info=spec.cached_gpu_info,
            )
            done_bytes += fsize
            if isinstance(res, str) and os.path.isfile(res):
                last_saved = res
            elif spec.output_path and os.path.isfile(spec.output_path):
                last_saved = spec.output_path
        return last_saved

    def _run_bg_job(self, spec: BgJobSpec, cancel_event: threading.Event) -> str | None:
        last_saved: str | None = None
        total = len(spec.inputs)
        for idx, in_p in enumerate(spec.inputs):
            if cancel_event.is_set():
                raise JobCancelledError("Background removal cancelled.")
            prefix = f"[{idx + 1}/{total}] " if total > 1 else ""

            def _cb(lbl: str, frac: float, i: int = idx, pfx: str = prefix) -> None:
                overall = (i + min(max(frac, 0.0), 1.0)) / total
                self._enqueue_progress(f"{pfx}{lbl}", overall)

            saved = remove_image_background(
                input_path=in_p,
                output_path=spec.output_path if total == 1 else None,
                output_dir=spec.output_dir,
                model=spec.model,
                alpha_matting=spec.alpha_matting,
                bg_color=spec.bg_color,
                force=spec.force,
                progress_callback=_cb,
                cancel_event=cancel_event,
            )
            last_saved = saved
            note = f"Saved ({idx + 1}/{total}):" if total > 1 else "Saved result:"
            if not self._closing:
                self.after(0, lambda p=saved, n=note: self.bg_panel.set_preview(p, n))
        return last_saved

    def _run_pdf_job(self, spec: PdfJobSpec, cancel_event: threading.Event, process_registry) -> str:
        mode = spec.mode
        if mode == "Merge PDFs":
            return merge_pdfs(
                spec.files, spec.output_path, spec.output_dir, spec.force, self._enqueue_progress, cancel_event
            )
        if mode == "Split / Extract Pages":
            if spec.extract_format in ("PNG", "JPG"):
                return pdf_to_images(
                    spec.files[0],
                    spec.page_ranges,
                    spec.output_path,
                    spec.output_dir,
                    spec.extract_format,
                    spec.dpi,
                    spec.force,
                    self._enqueue_progress,
                    cancel_event,
                )
            if spec.extract_format == "Split PDFs":
                return split_pdf_to_individual_pdfs(
                    spec.files[0],
                    spec.page_ranges,
                    spec.output_path,
                    spec.output_dir,
                    spec.force,
                    self._enqueue_progress,
                    cancel_event,
                )
            return split_extract_pdf(
                spec.files[0],
                spec.page_ranges,
                spec.output_path,
                spec.output_dir,
                spec.force,
                self._enqueue_progress,
                cancel_event,
            )
        if mode == "PDF to DOCX":
            return pdf_to_docx(
                spec.files[0], spec.output_path, spec.output_dir, spec.force, self._enqueue_progress, cancel_event
            )
        if mode == "DOCX to PDF":
            return docx_to_pdf(
                spec.files[0],
                spec.output_path,
                spec.output_dir,
                spec.force,
                self._enqueue_progress,
                cancel_event,
                process_registry,
            )
        return images_to_pdf(
            spec.files, spec.output_path, spec.output_dir, spec.force, self._enqueue_progress, cancel_event
        )

    def _on_version_clicked(self) -> None:
        if self._release_history:
            UpdateDialog(
                self,
                self._release_history[0],
                on_exit_for_update=self._on_close,
                releases=self._release_history,
            )
            return
        if self._latest_release is not None:
            UpdateDialog(self, self._latest_release, on_exit_for_update=self._on_close)
            return
        self._check_for_updates(silent=False)

    def _check_for_updates(self, silent: bool = True) -> None:
        if not silent:
            self._emit_log("Checking GitHub for updates...", "INFO")

        def _worker() -> None:
            app_ver = get_app_version()
            try:
                history = fetch_release_history(limit=15, timeout=10)
            except Exception as exc:
                try:
                    history = [fetch_latest_release(timeout=10)]
                except Exception:
                    if not silent:
                        self._emit_log(f"Update check failed: {exc}", "WARN")
                    return

            rel = history[0]
            self._release_history = history
            self._latest_release = rel

            if is_newer_version(rel.version, app_ver):
                self._emit_log(
                    f"Update available: {rel.tag_name} (current v{app_ver}). Click '{rel.tag_name}' in status bar.",
                    "INFO",
                )
                if not self._closing:
                    self.after(0, lambda r=rel: self.status_bar.set_update_available(r.tag_name))
                    if not silent:
                        self.after(
                            0,
                            lambda r=rel, h=list(history): UpdateDialog(
                                self, r, on_exit_for_update=self._on_close, releases=h
                            ),
                        )
            elif not silent:
                self._emit_log(f"You are on the latest version (v{app_ver}).", "OK")
                if not self._closing:
                    self.after(
                        0,
                        lambda r=rel, h=list(history): UpdateDialog(
                            self, r, on_exit_for_update=self._on_close, releases=h
                        ),
                    )

        threading.Thread(target=_worker, daemon=True).start()

    def _on_close(self) -> None:
        if self._closing:
            return
        self._closing = True

        for timer_attr in ("_save_timer", "_scroll_sync_timer", "_queue_poll_timer"):
            timer = getattr(self, timer_attr, None)
            if timer:
                with contextlib.suppress(tk.TclError, ValueError):
                    self.after_cancel(timer)
                setattr(self, timer_attr, None)

        for panel in self._panels.values():
            panel.shutdown()

        self.status_bar.close_modal()
        self.job_runner.shutdown(wait_timeout=2.0)
        cleanup_clipboard_temp_files(remove_session=True)
        self._save_if_dirty(quiet=True)
        self.destroy()


if __name__ == "__main__":
    cli_files = [clean_path(arg) for arg in sys.argv[1:] if clean_path(arg) and os.path.isfile(clean_path(arg))]
    app = MediaUtilitiesGUI(initial_files=cli_files or None)
    app.mainloop()
