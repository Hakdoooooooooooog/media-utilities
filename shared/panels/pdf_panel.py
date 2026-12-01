from collections.abc import Callable
import os
import threading
import tkinter as tk
from tkinter import filedialog
import customtkinter as ctk
from PIL import Image, ImageOps

from builders.pdf_tools.pdf_ops import (
    EXTRACT_DPI_OPTIONS,
    EXTRACT_FORMATS,
    PDF_MODES,
    build_pdf_output_path,
    format_page_ranges,
    get_pdf_page_count,
    parse_page_ranges,
)
from shared.pdf_preview_modal import ImageSequencePreviewModal, PdfPagePreviewModal
from shared.quick_io import DOCX_EXTS, IMAGE_EXTS, PDF_EXTS
from shared.validators import dedupe_and_filter_files, sanitize_output_file_path, validate_writable_dir
from shared.ui_styles import (
    BORDER_SUBTLE,
    DEFAULT_ACCENT,
    ENTRY_STYLE,
    ERR_TEXT,
    FONT_MICRO,
    FONT_SECTION,
    FONT_SMALL,
    GHOST_BTN_STYLE,
    INPUT_BG,
    MENU_STYLE,
    SMALL_BTN_STYLE,
    SURFACE_ALT,
    SURFACE_BG,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    make_card,
)

MAX_THUMBNAIL_PAGES = 40
THUMB_BOX = (76, 94)
SINGLE_FILE_MODES = {"Split / Extract Pages", "PDF to DOCX", "DOCX to PDF"}


class PdfToolsPanel(ctk.CTkFrame):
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

        self.files: list[str] = []
        self._custom_output = False
        self._suppress = False
        self._syncing_pages = False
        self._detected_pages: int = 0
        self._page_vars: list[tk.BooleanVar] = []
        self._page_cards: list[ctk.CTkFrame] = []
        self._thumb_refs: list[ctk.CTkImage | None] = []
        self._thumb_gen_id = 0
        self._preview_modal: PdfPagePreviewModal | ImageSequencePreviewModal | None = None
        self._img_cards: list[ctk.CTkFrame] = []
        self._img_thumb_refs: list[ctk.CTkImage | None] = []
        self._img_gen_id = 0
        self._img_selected_idx = 0

        self.mode_var = tk.StringVar(value="Merge PDFs")
        self.single_input_var = tk.StringVar()
        self.ranges_var = tk.StringVar(value="")
        self.extract_fmt_var = tk.StringVar(value="PNG")
        self.dpi_var = tk.StringVar(value="200")
        self.output_var = tk.StringVar()
        self.force_var = tk.BooleanVar(value=False)

        self._build()
        self._bind_traces()
        self.sync_mode_ui()

    def _is_single_mode(self) -> bool:
        return self.mode_var.get() in SINGLE_FILE_MODES

    def _is_multi_output(self) -> bool:
        return (
            self.mode_var.get() == "Split / Extract Pages"
            and self.extract_fmt_var.get() in ("Split PDFs", "PNG", "JPG")
        )

    def _build(self):
        # 1. Clean Dropdown Toolbar Card (zero horizontal clutter)
        opts_card = make_card(self, pady=(0, 10))
        top = ctk.CTkFrame(opts_card, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=10)

        ctk.CTkLabel(top, text="Operation", font=FONT_SMALL, text_color=TEXT_SECONDARY).pack(
            side="left", padx=(0, 8)
        )
        self.mode_menu = ctk.CTkOptionMenu(
            top,
            values=PDF_MODES,
            variable=self.mode_var,
            command=self._on_mode_changed,
            width=190,
            **MENU_STYLE,
        )
        self.mode_menu.pack(side="left")
        self._add_tooltip(
            self.mode_menu,
            "Choose a PDF/document operation (Merge, Split/Extract, Images to PDF, PDF to DOCX, or DOCX to PDF).",
        )

        # Compact right-side format + DPI dropdowns (shown only in Split / Extract Pages)
        self.extract_opts_box = ctk.CTkFrame(top, fg_color="transparent")
        ctk.CTkLabel(
            self.extract_opts_box, text="Export As", font=FONT_SMALL, text_color=TEXT_SECONDARY
        ).pack(side="left", padx=(0, 6))
        self.fmt_menu = ctk.CTkOptionMenu(
            self.extract_opts_box,
            values=EXTRACT_FORMATS,
            variable=self.extract_fmt_var,
            command=self._on_extract_fmt_changed,
            width=108,
            **MENU_STYLE,
        )
        self.fmt_menu.pack(side="left")
        self._add_tooltip(
            self.fmt_menu,
            "1 PDF: combine selected pages • Split PDFs: 1 PDF per page • PNG/JPG: render pages as images.",
        )

        self.dpi_menu = ctk.CTkOptionMenu(
            self.extract_opts_box,
            values=[f"{d} DPI" for d in EXTRACT_DPI_OPTIONS],
            width=88,
            command=self._on_dpi_changed,
            **MENU_STYLE,
        )
        self.dpi_menu.set("200 DPI")
        self._add_tooltip(self.dpi_menu, "Render resolution for exported PNG/JPG images.")

        # 2. Adaptive Input, Optional Page Preview & Output Card
        self.files_card = make_card(self, pady=(0, 4))

        # --- A) Single-file compact input block (Split / Extract, PDF to DOCX, DOCX to PDF) ---
        self.single_block = ctk.CTkFrame(self.files_card, fg_color="transparent")

        s_hdr = ctk.CTkFrame(self.single_block, fg_color="transparent")
        s_hdr.pack(fill="x", padx=14, pady=(12, 4))
        self.single_lbl = ctk.CTkLabel(s_hdr, text="Source PDF", font=FONT_SECTION, text_color=TEXT_PRIMARY, anchor="w")
        self.single_lbl.pack(side="left")
        self.single_meta_lbl = ctk.CTkLabel(
            s_hdr, text="Drop file anywhere or browse", font=FONT_MICRO, text_color=TEXT_MUTED
        )
        self.single_meta_lbl.pack(side="left", padx=(10, 0))

        s_row = ctk.CTkFrame(self.single_block, fg_color="transparent")
        s_row.pack(fill="x", padx=14, pady=(0, 10))
        self.single_entry = ctk.CTkEntry(
            s_row, textvariable=self.single_input_var, placeholder_text="Select or drop a file...", **ENTRY_STYLE
        )
        self.single_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.single_browse_btn = ctk.CTkButton(
            s_row, text="Browse", width=92, height=32, corner_radius=7, command=self._browse_inputs
        )
        self.single_browse_btn.pack(side="right")

        # --- B) Multi-file queue block (Merge PDFs, Images to PDF) ---
        self.queue_block = ctk.CTkFrame(self.files_card, fg_color="transparent")

        q_hdr = ctk.CTkFrame(self.queue_block, fg_color="transparent")
        q_hdr.pack(fill="x", padx=14, pady=(12, 6))

        title_wrap = ctk.CTkFrame(q_hdr, fg_color="transparent")
        title_wrap.pack(side="left")

        self.list_lbl = ctk.CTkLabel(
            title_wrap, text="Input PDFs", font=FONT_SECTION, text_color=TEXT_PRIMARY, anchor="w"
        )
        self.list_lbl.pack(side="left")

        self.count_lbl = ctk.CTkLabel(
            title_wrap, text="  •  0 files", font=FONT_SMALL, text_color=TEXT_MUTED, anchor="w"
        )
        self.count_lbl.pack(side="left")

        btn_row = ctk.CTkFrame(q_hdr, fg_color="transparent")
        btn_row.pack(side="right")

        self.add_btn = ctk.CTkButton(
            btn_row, text="+ Add PDFs", width=94, height=28, font=FONT_SMALL, corner_radius=7,
            command=self._browse_inputs,
        )
        self.add_btn.pack(side="left", padx=(0, 6))

        self.zoom_img_btn = ctk.CTkButton(
            btn_row, text="Zoom", width=56, command=self._open_selected_image_inspector, **SMALL_BTN_STYLE
        )
        self._add_tooltip(self.zoom_img_btn, "Open zoomable preview for selected image (or double-click thumbnail).")

        self.remove_btn = ctk.CTkButton(
            btn_row, text="Remove", width=66, command=self._remove_selected, **SMALL_BTN_STYLE
        )
        self.remove_btn.pack(side="left", padx=(0, 4))
        self._add_tooltip(self.remove_btn, "Remove selected item (Delete).")

        self.up_btn = ctk.CTkButton(
            btn_row, text="↑", width=32, command=lambda: self._move(-1), **SMALL_BTN_STYLE
        )
        self.up_btn.pack(side="left", padx=(0, 4))
        self._add_tooltip(self.up_btn, "Move selected item up (Alt+Up).")

        self.down_btn = ctk.CTkButton(
            btn_row, text="↓", width=32, command=lambda: self._move(1), **SMALL_BTN_STYLE
        )
        self.down_btn.pack(side="left", padx=(0, 6))
        self._add_tooltip(self.down_btn, "Move selected item down (Alt+Down).")

        self.clear_btn = ctk.CTkButton(
            btn_row, text="Clear", width=54, height=28, font=FONT_SMALL, corner_radius=7,
            fg_color="#3b1d22", hover_color="#58262e", text_color="#fca5a5", command=self._clear,
        )
        self.clear_btn.pack(side="left")

        self.list_wrap = ctk.CTkFrame(
            self.queue_block, fg_color=INPUT_BG, border_width=1, border_color=BORDER_SUBTLE, corner_radius=8
        )
        self.list_wrap.pack(fill="x", padx=14, pady=(0, 4))

        self.list_scroll = ctk.CTkScrollbar(
            self.list_wrap,
            orientation="vertical",
            width=14,
            button_color="#262e3a",
            button_hover_color="#374254",
        )
        self.listbox = tk.Listbox(
            self.list_wrap,
            height=5,
            bg=INPUT_BG,
            fg="#cbd5e1",
            selectbackground=DEFAULT_ACCENT,
            selectforeground="#ffffff",
            activestyle="none",
            borderwidth=0,
            highlightthickness=0,
            font=("Consolas", 10),
            yscrollcommand=self.list_scroll.set,
        )
        self.list_scroll.configure(command=self.listbox.yview)
        self.listbox.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=5)
        self.list_scroll.pack(side="right", fill="y", padx=(4, 4), pady=4)
        self.listbox.bind("<<ListboxSelect>>", lambda _e: self._on_selection_changed())
        self.listbox.bind("<Delete>", lambda _e: self._remove_selected())
        self.listbox.bind("<BackSpace>", lambda _e: self._remove_selected())
        self.listbox.bind("<Alt-Up>", lambda _e: self._move(-1))
        self.listbox.bind("<Alt-Down>", lambda _e: self._move(1))

        self.detail_label = ctk.CTkLabel(
            self.queue_block,
            text="Drop files anywhere, paste with Ctrl+V, or click '+ Add PDFs'.",
            font=FONT_MICRO,
            text_color=TEXT_MUTED,
            anchor="w",
            justify="left",
            wraplength=680,
        )
        self.detail_label.pack(fill="x", padx=14, pady=(0, 8))

        # Visual thumbnail strip (replaces text Listbox in Images to PDF mode — zero redundancy!)
        self.img_preview_frame = ctk.CTkFrame(
            self.queue_block, fg_color=INPUT_BG, border_width=1, border_color=BORDER_SUBTLE, corner_radius=8
        )
        self.img_thumb_strip = ctk.CTkScrollableFrame(
            self.img_preview_frame,
            orientation="horizontal",
            height=136,
            fg_color="transparent",
            scrollbar_button_color="#262e3a",
            scrollbar_button_hover_color="#374254",
        )
        self.img_thumb_strip.pack(fill="x", padx=6, pady=4)

        # --- C) Interactive Page Checker + Thumbnail Strip (ONLY shown once a PDF is loaded!) ---
        self.page_picker_frame = ctk.CTkFrame(
            self.files_card, fg_color=INPUT_BG, border_width=1, border_color=BORDER_SUBTLE, corner_radius=8
        )
        picker_hdr = ctk.CTkFrame(self.page_picker_frame, fg_color="transparent")
        picker_hdr.pack(fill="x", padx=10, pady=(8, 4))

        ctk.CTkLabel(picker_hdr, text="Pages:", font=FONT_SMALL, text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 6))
        self.range_entry = ctk.CTkEntry(
            picker_hdr, textvariable=self.ranges_var, placeholder_text="e.g. 1-3, 5",
            width=140, **{**ENTRY_STYLE, "height": 28},
        )
        self.range_entry.pack(side="left", padx=(0, 6))
        self._add_tooltip(self.range_entry, "Auto-detected page range. Edit manually or toggle thumbnails below.")

        for label, kind in (("All", "all"), ("None", "none"), ("Odd", "odd"), ("Even", "even")):
            ctk.CTkButton(
                picker_hdr, text=label, width=40, command=lambda k=kind: self._quick_select_pages(k), **GHOST_BTN_STYLE
            ).pack(side="left", padx=(0, 2))

        self.inspect_btn = ctk.CTkButton(
            picker_hdr,
            text="Zoom Preview",
            width=96,
            command=lambda: self._open_page_inspector(0),
            **SMALL_BTN_STYLE,
        )
        self.inspect_btn.pack(side="right", padx=(8, 0))
        self._add_tooltip(self.inspect_btn, "Open full-size zoomable PDF page inspector (or click any thumbnail).")

        self.page_status_lbl = ctk.CTkLabel(
            picker_hdr, text="", font=FONT_MICRO, text_color="#60a5fa", anchor="e"
        )
        self.page_status_lbl.pack(side="right")

        self.thumb_strip = ctk.CTkScrollableFrame(
            self.page_picker_frame,
            orientation="horizontal",
            height=154,
            fg_color="transparent",
            scrollbar_button_color="#262e3a",
            scrollbar_button_hover_color="#374254",
        )
        self.thumb_strip.pack(fill="x", padx=6, pady=(2, 6))

        # --- D) Output Block (always anchored cleanly at bottom of card) ---
        self.output_block = ctk.CTkFrame(self.files_card, fg_color="transparent")
        self.output_block.pack(fill="x")

        out_hdr = ctk.CTkFrame(self.output_block, fg_color="transparent")
        out_hdr.pack(fill="x", padx=14, pady=(0, 4))
        self.out_lbl = ctk.CTkLabel(out_hdr, text="Output PDF", font=FONT_SECTION, text_color=TEXT_PRIMARY, anchor="w")
        self.out_lbl.pack(side="left")
        self.out_hint_lbl = ctk.CTkLabel(
            out_hdr, text="defaults to pdf_out/<name>.pdf", font=FONT_MICRO, text_color=TEXT_MUTED
        )
        self.out_hint_lbl.pack(side="left", padx=(8, 0))

        out_row = ctk.CTkFrame(self.output_block, fg_color="transparent")
        out_row.pack(fill="x", padx=14, pady=(0, 10))

        out_entry = ctk.CTkEntry(
            out_row, textvariable=self.output_var, placeholder_text="Auto-generated output path...", **ENTRY_STYLE
        )
        out_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        out_entry.bind("<KeyRelease>", self._on_manual_output)

        self.browse_out_btn = ctk.CTkButton(
            out_row, text="Save As", width=92, height=32, corner_radius=7,
            fg_color=SURFACE_ALT, hover_color="#28313e", border_width=1, border_color=BORDER_SUBTLE,
            command=self._browse_output,
        )
        self.browse_out_btn.pack(side="right")

        bot = ctk.CTkFrame(self.output_block, fg_color="transparent")
        bot.pack(fill="x", padx=14, pady=(0, 12))
        chk = ctk.CTkCheckBox(
            bot, text="Overwrite existing file(s)", variable=self.force_var, command=self._on_change
        )
        chk.pack(side="left")
        self._add_tooltip(chk, "Replace existing destination file(s) if they already exist.")

    def _bind_traces(self):
        for v in (self.mode_var, self.extract_fmt_var, self.dpi_var, self.force_var):
            v.trace_add("write", lambda *_a: None if self._suppress else self._on_change())
        self.ranges_var.trace_add("write", lambda *_a: self._on_range_text_edited())
        self.single_input_var.trace_add("write", lambda *_a: self._on_single_input_edited())

    def _on_single_input_edited(self):
        if self._suppress or not self._is_single_mode():
            return
        raw = self.single_input_var.get().strip().strip('"')
        if raw and os.path.isfile(raw):
            if not self.files or os.path.normcase(self.files[0]) != os.path.normcase(raw):
                self.files = [os.path.abspath(raw)]
                self._custom_output = False
                self._detect_and_load_source_pages()
                self.output_var.set(self.default_output_for(self.files))
                self.refresh_details()
        elif not raw and self.files:
            self.files.clear()
            self._custom_output = False
            self._rebuild_page_checkboxes(0, auto_select_all=False)
            self.output_var.set("")
            self.refresh_details()

    def _on_dpi_changed(self, value: str):
        self.dpi_var.set(value.split()[0])

    def _on_extract_fmt_changed(self, _fmt: str):
        self._custom_output = False
        self.sync_mode_ui()
        self._on_change()

    def _is_page_currently_selected(self, page_idx: int) -> bool:
        if page_idx < len(self._page_vars):
            return bool(self._page_vars[page_idx].get())
        try:
            return page_idx in parse_page_ranges(self.ranges_var.get(), self._detected_pages)
        except ValueError:
            return False

    def _set_page_selected_from_modal(self, page_idx: int, selected: bool):
        if page_idx < len(self._page_vars):
            self._page_vars[page_idx].set(selected)
            self._on_checkbox_toggled()
            return
        try:
            current = set(parse_page_ranges(self.ranges_var.get(), self._detected_pages))
        except ValueError:
            current = set()
        if selected:
            current.add(page_idx)
        else:
            current.discard(page_idx)
        self._syncing_pages = True
        try:
            self.ranges_var.set(format_page_ranges(sorted(current)))
        finally:
            self._syncing_pages = False
        self._sync_checks_from_range_text()
        if self.files and not self._custom_output and self.extract_fmt_var.get() == "1 PDF":
            self.output_var.set(self.default_output_for(self.files))
        self.refresh_details()

    def _open_page_inspector(self, page_idx: int = 0):
        if not self.files or not os.path.isfile(self.files[0]):
            return
        if self._preview_modal is not None and self._preview_modal.winfo_exists():
            try:
                self._preview_modal.destroy()
            except Exception:
                pass
        try:
            self._preview_modal = PdfPagePreviewModal(
                self.winfo_toplevel(),
                self.files[0],
                initial_page=page_idx,
                is_page_selected=self._is_page_currently_selected,
                on_toggle_page=self._set_page_selected_from_modal,
            )
        except Exception as exc:
            self._log(f"Could not open PDF preview: {exc}", "ERR")

    def _active_queue_index(self) -> int:
        if not self.files:
            return -1
        if self.mode_var.get() == "Images to PDF":
            return max(0, min(self._img_selected_idx, len(self.files) - 1))
        sel = self.listbox.curselection()
        return sel[0] if (sel and sel[0] < len(self.files)) else 0

    def _select_image_card(self, idx: int):
        if not self.files:
            return
        self._img_selected_idx = max(0, min(idx, len(self.files) - 1))
        self._highlight_selected_img_card()
        self._sync_action_buttons()
        self.refresh_details()

    def _open_selected_image_inspector(self):
        if not self.files:
            return
        self._open_image_inspector(self._active_queue_index())

    def _open_image_inspector(self, idx: int = 0):
        if not self.files:
            return
        if self._preview_modal is not None and self._preview_modal.winfo_exists():
            try:
                self._preview_modal.destroy()
            except Exception:
                pass
        try:
            self._preview_modal = ImageSequencePreviewModal(
                self.winfo_toplevel(), self.files, initial_index=idx
            )
        except Exception as exc:
            self._log(f"Could not open image preview: {exc}", "ERR")

    def _highlight_selected_img_card(self):
        active_idx = self._active_queue_index()
        for i, card in enumerate(self._img_cards):
            card.configure(border_color=DEFAULT_ACCENT if i == active_idx else BORDER_SUBTLE)

    def _rebuild_image_thumbnails(self):
        self._img_gen_id += 1
        gen_id = self._img_gen_id
        for child in self.img_thumb_strip.winfo_children():
            child.destroy()
        self._img_cards.clear()
        self._img_thumb_refs.clear()

        if self.mode_var.get() != "Images to PDF":
            self.img_preview_frame.pack_forget()
            return

        if not self.img_preview_frame.winfo_ismapped():
            self.img_preview_frame.pack(fill="x", padx=14, pady=(0, 4), before=self.detail_label)

        if not self.files:
            ctk.CTkLabel(
                self.img_thumb_strip,
                text="Drop images anywhere, press Ctrl+V, or click '+ Add Images'.",
                font=FONT_MICRO,
                text_color=TEXT_MUTED,
            ).pack(side="left", padx=10, pady=44)
            return

        paths_snap = list(self.files[:MAX_THUMBNAIL_PAGES])
        labels: list[ctk.CTkLabel] = []

        for idx, path in enumerate(paths_snap):
            self._img_thumb_refs.append(None)
            card = ctk.CTkFrame(
                self.img_thumb_strip,
                fg_color=SURFACE_BG,
                border_width=2,
                border_color=BORDER_SUBTLE,
                corner_radius=8,
            )
            card.pack(side="left", padx=(4, 6), pady=3)
            self._img_cards.append(card)

            img_lbl = ctk.CTkLabel(
                card,
                text="...",
                width=THUMB_BOX[0],
                height=THUMB_BOX[1] - 8,
                fg_color="#10141b",
                text_color=TEXT_MUTED,
                font=FONT_MICRO,
                corner_radius=5,
                cursor="hand2",
            )
            img_lbl.pack(padx=4, pady=(4, 2))
            img_lbl.bind("<Button-1>", lambda _e, i=idx: self._select_image_card(i))
            img_lbl.bind("<Double-Button-1>", lambda _e, i=idx: self._open_image_inspector(i))
            self._add_tooltip(img_lbl, f"Pg {idx + 1}: {os.path.basename(path)} (click to select, double-click to zoom)")
            labels.append(img_lbl)

            pg_lbl = ctk.CTkLabel(card, text=f"Pg {idx + 1}", font=FONT_MICRO, text_color=TEXT_SECONDARY)
            pg_lbl.pack(pady=(0, 3))
            pg_lbl.bind("<Button-1>", lambda _e, i=idx: self._select_image_card(i))

        if len(self.files) > MAX_THUMBNAIL_PAGES:
            ctk.CTkLabel(
                self.img_thumb_strip,
                text=f"+{len(self.files) - MAX_THUMBNAIL_PAGES} more\nUse Zoom Preview",
                font=FONT_MICRO,
                text_color=TEXT_SECONDARY,
                justify="center",
            ).pack(side="left", padx=12)

        self._highlight_selected_img_card()

        def _render():
            w_max, h_max = THUMB_BOX[0], THUMB_BOX[1] - 10
            for idx, p in enumerate(paths_snap):
                if self._img_gen_id != gen_id:
                    return
                try:
                    with Image.open(p) as raw_im:
                        im = ImageOps.exif_transpose(raw_im).convert("RGB")
                        im.thumbnail((w_max * 2, h_max * 2), Image.Resampling.LANCZOS)
                        dw = max(1, im.width // 2)
                        dh = max(1, im.height // 2)
                except Exception:
                    continue

                def _apply(i=idx, img=im, w=dw, h=dh):
                    if self._img_gen_id != gen_id or i >= len(labels):
                        img.close()
                        return
                    ctk_im = ctk.CTkImage(light_image=img, dark_image=img, size=(w, h))
                    self._img_thumb_refs[i] = ctk_im
                    labels[i].configure(image=ctk_im, text="")

                self.after(0, _apply)

        threading.Thread(target=_render, daemon=True).start()

    def _update_card_borders(self):
        for idx, card in enumerate(self._page_cards):
            selected = self._page_vars[idx].get() if idx < len(self._page_vars) else False
            card.configure(border_color=DEFAULT_ACCENT if selected else BORDER_SUBTLE)

    def _sync_page_picker_visibility(self):
        show = (
            self.mode_var.get() == "Split / Extract Pages"
            and self._detected_pages > 0
            and bool(self.files)
        )
        if show:
            if not self.page_picker_frame.winfo_ismapped():
                self.page_picker_frame.pack(fill="x", padx=14, pady=(0, 10), before=self.output_block)
        else:
            self.page_picker_frame.pack_forget()

    def _rebuild_page_checkboxes(self, total_pages: int, auto_select_all: bool = True, pdf_path: str | None = None):
        self._thumb_gen_id += 1
        gen_id = self._thumb_gen_id

        for child in self.thumb_strip.winfo_children():
            child.destroy()
        self._page_vars.clear()
        self._page_cards.clear()
        self._thumb_refs.clear()
        self._detected_pages = total_pages
        self._sync_page_picker_visibility()
        self._rebuild_image_thumbnails()

        if total_pages <= 0:
            self.page_status_lbl.configure(text="")
            return

        if auto_select_all:
            self._syncing_pages = True
            try:
                self.ranges_var.set(f"1-{total_pages}" if total_pages > 1 else "1")
            finally:
                self._syncing_pages = False

        thumb_count = min(total_pages, MAX_THUMBNAIL_PAGES)
        thumb_labels: list[ctk.CTkLabel] = []

        for idx in range(thumb_count):
            var = tk.BooleanVar(value=True)
            self._page_vars.append(var)
            self._thumb_refs.append(None)

            card = ctk.CTkFrame(
                self.thumb_strip,
                fg_color=SURFACE_BG,
                border_width=2,
                border_color=DEFAULT_ACCENT,
                corner_radius=8,
            )
            card.pack(side="left", padx=(4, 6), pady=4)
            self._page_cards.append(card)

            img_lbl = ctk.CTkLabel(
                card,
                text="...",
                width=THUMB_BOX[0],
                height=THUMB_BOX[1],
                fg_color="#10141b",
                text_color=TEXT_MUTED,
                font=FONT_MICRO,
                corner_radius=5,
                cursor="hand2",
            )
            img_lbl.pack(padx=5, pady=(5, 3))
            img_lbl.bind("<Button-1>", lambda _e, i=idx: self._open_page_inspector(i))
            self._add_tooltip(img_lbl, f"Click to zoom & inspect Page {idx + 1}")
            thumb_labels.append(img_lbl)

            cb = ctk.CTkCheckBox(
                card,
                text=f"Pg {idx + 1}",
                variable=var,
                width=74,
                checkbox_width=15,
                checkbox_height=15,
                font=FONT_MICRO,
                command=self._on_checkbox_toggled,
            )
            cb.pack(padx=6, pady=(0, 5))

        if total_pages > MAX_THUMBNAIL_PAGES:
            note = ctk.CTkLabel(
                self.thumb_strip,
                text=f"+{total_pages - MAX_THUMBNAIL_PAGES} more\nUse Zoom Preview\nor range box",
                font=FONT_MICRO,
                text_color=TEXT_SECONDARY,
                justify="center",
            )
            note.pack(side="left", padx=12)

        self._sync_checks_from_range_text()

        if pdf_path and os.path.isfile(pdf_path):
            def _render_thumbs():
                try:
                    import pypdfium2 as pdfium
                except ImportError:
                    return
                doc = None
                try:
                    doc = pdfium.PdfDocument(pdf_path)
                    w_max, h_max = THUMB_BOX
                    for idx in range(min(len(doc), thumb_count)):
                        if self._thumb_gen_id != gen_id:
                            return
                        page = doc[idx]
                        try:
                            pw, ph = page.get_size()
                            scale = min((w_max * 2) / max(pw, 1.0), (h_max * 2) / max(ph, 1.0))
                            bitmap = page.render(scale=max(scale, 0.2))  # type: ignore[arg-type]
                            try:
                                pil_im = bitmap.to_pil().convert("RGB")
                            finally:
                                bitmap.close()
                        finally:
                            page.close()

                        pil_im.thumbnail((w_max * 2, h_max * 2), Image.Resampling.LANCZOS)
                        disp_w = max(1, pil_im.width // 2)
                        disp_h = max(1, pil_im.height // 2)

                        def _apply(i=idx, im=pil_im, dw=disp_w, dh=disp_h):
                            if self._thumb_gen_id != gen_id or i >= len(thumb_labels):
                                im.close()
                                return
                            ctk_im = ctk.CTkImage(light_image=im, dark_image=im, size=(dw, dh))
                            self._thumb_refs[i] = ctk_im
                            thumb_labels[i].configure(image=ctk_im, text="")

                        self.after(0, _apply)
                except Exception:
                    pass
                finally:
                    if doc is not None:
                        try:
                            doc.close()
                        except Exception:
                            pass

            threading.Thread(target=_render_thumbs, daemon=True).start()

    def _on_checkbox_toggled(self):
        if self._syncing_pages:
            return
        selected = [i for i, v in enumerate(self._page_vars) if v.get()]
        self._syncing_pages = True
        try:
            self.ranges_var.set(format_page_ranges(selected))
        finally:
            self._syncing_pages = False
        self._sync_checks_from_range_text()
        if self.files and not self._custom_output and self.extract_fmt_var.get() == "1 PDF":
            self.output_var.set(self.default_output_for(self.files))
        self.refresh_details()

    def _quick_select_pages(self, kind: str):
        if self._detected_pages <= 0:
            return
        if kind == "all":
            picked = list(range(self._detected_pages))
        elif kind == "none":
            picked = []
        elif kind == "odd":
            picked = [i for i in range(self._detected_pages) if (i + 1) % 2 == 1]
        else:
            picked = [i for i in range(self._detected_pages) if (i + 1) % 2 == 0]

        self._syncing_pages = True
        try:
            self.ranges_var.set(format_page_ranges(picked))
            picked_set = set(picked)
            for idx, var in enumerate(self._page_vars):
                var.set(idx in picked_set)
        finally:
            self._syncing_pages = False
        self._sync_checks_from_range_text()
        if self.files and not self._custom_output and self.extract_fmt_var.get() == "1 PDF":
            self.output_var.set(self.default_output_for(self.files))
        self.refresh_details()

    def _on_range_text_edited(self):
        if self._syncing_pages:
            return
        self._sync_checks_from_range_text()
        if self.files and not self._custom_output and self.extract_fmt_var.get() == "1 PDF":
            self.output_var.set(self.default_output_for(self.files))
        self.refresh_details()

    def _sync_checks_from_range_text(self):
        if self._detected_pages <= 0:
            self.page_status_lbl.configure(text="")
            return
        raw = self.ranges_var.get().strip()
        if not raw:
            self._syncing_pages = True
            try:
                for var in self._page_vars:
                    var.set(False)
            finally:
                self._syncing_pages = False
            self._update_card_borders()
            self.page_status_lbl.configure(text=f"0 / {self._detected_pages} selected", text_color=ERR_TEXT)
            return

        try:
            picked = set(parse_page_ranges(raw, self._detected_pages))
            self._syncing_pages = True
            try:
                for idx, var in enumerate(self._page_vars):
                    var.set(idx in picked)
            finally:
                self._syncing_pages = False
            self._update_card_borders()
            self.page_status_lbl.configure(
                text=f"{len(picked)} / {self._detected_pages} selected", text_color="#60a5fa"
            )
        except ValueError as err:
            self.page_status_lbl.configure(text=str(err), text_color=ERR_TEXT)

    def _detect_and_load_source_pages(self):
        if self.mode_var.get() != "Split / Extract Pages" or not self.files:
            self._rebuild_page_checkboxes(0, auto_select_all=False)
            return
        target = self.files[0]
        if os.path.isfile(target) and os.path.splitext(target)[1].lower() == ".pdf":
            try:
                count = get_pdf_page_count(target)
                self._rebuild_page_checkboxes(count, auto_select_all=True, pdf_path=target)
                return
            except Exception:
                pass
        self._rebuild_page_checkboxes(0, auto_select_all=False)

    def _set_single_file(self, path: str, log_selection: bool = True):
        self.files = [os.path.abspath(path)]
        self._custom_output = False
        self._suppress = True
        try:
            self.single_input_var.set(self.files[0])
        finally:
            self._suppress = False
        self._detect_and_load_source_pages()
        self.output_var.set(self.default_output_for(self.files))
        self.refresh_details()
        if log_selection:
            extra = f" ({self._detected_pages} page(s))" if self._detected_pages > 0 else ""
            self._log(f"Selected: {os.path.basename(path)}{extra}", "INFO")

    def _append_unique_files(self, paths: list[str], allowed_exts: set[str], noun: str, log_selection: bool = True):
        added, dupes, invalid = dedupe_and_filter_files(paths, self.files, allowed_exts)
        if added:
            start_idx = len(self.files)
            self.files.extend(added)
            self._refresh_list(start_idx)
        notes = []
        if dupes:
            notes.append(f"skipped {dupes} duplicate(s)")
        if invalid:
            notes.append(f"skipped {invalid} unsupported/empty")
        suffix = f" ({', '.join(notes)})" if notes else ""
        if log_selection:
            if added:
                self._log(f"Added {len(added)} {noun}(s){suffix}.", "INFO")
            elif notes:
                self._log(f"No new {noun}s added ({', '.join(notes)}).", "WARN")

    def load_files(self, paths: list[str], log_selection: bool = True):
        valid = [os.path.abspath(p) for p in paths if os.path.isfile(p)]
        if not valid:
            return
        pdfs = [p for p in valid if os.path.splitext(p)[1].lower() in PDF_EXTS]
        imgs = [p for p in valid if os.path.splitext(p)[1].lower() in IMAGE_EXTS]
        docxs = [p for p in valid if os.path.splitext(p)[1].lower() in DOCX_EXTS]

        if docxs:
            if self.mode_var.get() != "DOCX to PDF":
                self.files.clear()
                self.mode_var.set("DOCX to PDF")
                self.sync_mode_ui()
            self._set_single_file(docxs[0], log_selection=log_selection)
            return

        if imgs and not pdfs:
            if self.mode_var.get() != "Images to PDF":
                self.files.clear()
                self.mode_var.set("Images to PDF")
                self.sync_mode_ui()
            self._append_unique_files(imgs, IMAGE_EXTS, "image", log_selection=log_selection)
        elif pdfs:
            cur_mode = self.mode_var.get()
            if cur_mode in ("Images to PDF", "DOCX to PDF"):
                self.files.clear()
                self.mode_var.set("Merge PDFs" if len(pdfs) > 1 else "Split / Extract Pages")
                self.sync_mode_ui()
                cur_mode = self.mode_var.get()

            if cur_mode in ("Split / Extract Pages", "PDF to DOCX"):
                if len(pdfs) > 1 and cur_mode == "Split / Extract Pages":
                    self.mode_var.set("Merge PDFs")
                    self.sync_mode_ui()
                    self._append_unique_files(pdfs, PDF_EXTS, "PDF", log_selection=log_selection)
                    if self.files and not self._custom_output:
                        self.output_var.set(self.default_output_for(self.files))
                    return
                else:
                    self._set_single_file(pdfs[0], log_selection=log_selection)
                    return
            else:
                self._append_unique_files(pdfs, PDF_EXTS, "PDF", log_selection=log_selection)

        if self.files and not self._custom_output:
            self.output_var.set(self.default_output_for(self.files))

    def apply_norm(self, norm: dict):
        self._suppress = True
        try:
            self.mode_var.set(norm["pdf_mode"] if norm["pdf_mode"] in PDF_MODES else "Merge PDFs")
            if not self.files:
                self.ranges_var.set(norm["pdf_page_ranges"])
            self.force_var.set(norm["pdf_force"])
            self.last_dir = norm["pdf_output_dir"]
            if self.files and not self._custom_output:
                self.output_var.set(self.default_output_for(self.files))
        finally:
            self._suppress = False
        self.sync_mode_ui()

    def collect_dict(self) -> dict:
        out_val = self.output_var.get().strip()
        if out_val and os.path.isdir(out_val):
            out_dir = os.path.abspath(out_val)
        elif out_val:
            out_dir = os.path.dirname(os.path.abspath(out_val)) or self.last_dir
        else:
            out_dir = self.last_dir
        return {
            "pdf_mode": self.mode_var.get(),
            "pdf_page_ranges": self.ranges_var.get().strip() or "1-3",
            "pdf_force": bool(self.force_var.get()),
            "pdf_output_dir": out_dir,
        }

    def _sync_action_buttons(self):
        count = len(self.files)
        can_reorder = not self._is_single_mode() and count > 1

        idx = self._active_queue_index()

        self.zoom_img_btn.configure(state="normal" if count > 0 else "disabled")
        self.remove_btn.configure(state="normal" if count > 0 else "disabled")
        self.clear_btn.configure(state="normal" if count > 0 else "disabled")
        self.up_btn.configure(state="normal" if (can_reorder and idx > 0) else "disabled")
        self.down_btn.configure(
            state="normal" if (can_reorder and 0 <= idx < count - 1) else "disabled"
        )

    def _on_selection_changed(self):
        self._sync_action_buttons()
        self._highlight_selected_img_card()
        self.refresh_details()

    def sync_mode_ui(self):
        mode = self.mode_var.get()
        is_extract = mode == "Split / Extract Pages"
        is_single = self._is_single_mode()
        fmt = self.extract_fmt_var.get()
        is_img_extract = is_extract and fmt in ("PNG", "JPG")
        is_multi = self._is_multi_output()

        # Right-side format & DPI dropdowns
        if is_extract:
            self.extract_opts_box.pack(side="right")
            if is_img_extract:
                self.dpi_menu.pack(side="left", padx=(6, 0))
            else:
                self.dpi_menu.pack_forget()
        else:
            self.extract_opts_box.pack_forget()

        # Swap single-line input vs multi-file queue cleanly
        if is_single:
            self.queue_block.pack_forget()
            if not self.single_block.winfo_ismapped():
                self.single_block.pack(fill="x", before=self.output_block)
            if mode == "DOCX to PDF":
                self.single_lbl.configure(text="Source Word Document (.docx)")
                self.single_entry.configure(placeholder_text="Select or drop a .docx file...")
            else:
                self.single_lbl.configure(text="Source PDF")
                self.single_entry.configure(placeholder_text="Select or drop a .pdf file...")
        else:
            self.single_block.pack_forget()
            if not self.queue_block.winfo_ismapped():
                self.queue_block.pack(fill="x", before=self.output_block)
            if mode == "Images to PDF":
                self.list_lbl.configure(text="Input Images")
                self.add_btn.configure(text="+ Add Images")
                self.up_btn.configure(text="←")
                self.down_btn.configure(text="→")
                self.list_wrap.pack_forget()
                if not self.zoom_img_btn.winfo_ismapped():
                    self.zoom_img_btn.pack(side="left", padx=(0, 4), after=self.add_btn)
            else:
                self.list_lbl.configure(text="Input PDFs")
                self.add_btn.configure(text="+ Add PDFs")
                self.up_btn.configure(text="↑")
                self.down_btn.configure(text="↓")
                self.zoom_img_btn.pack_forget()
                self.img_preview_frame.pack_forget()
                if not self.list_wrap.winfo_ismapped():
                    self.list_wrap.pack(fill="x", padx=14, pady=(0, 4), before=self.detail_label)

        self._sync_page_picker_visibility()

        # Output label, hint & browse button
        if is_multi:
            ext = "pdf" if fmt == "Split PDFs" else fmt.lower()
            zip_suffix = {"Split PDFs": "_split_pdfs", "PNG": "_png", "JPG": "_jpg"}[fmt]
            self.out_lbl.configure(text="Output ZIP Archive")
            self.out_hint_lbl.configure(text=f"packages page_01.{ext}... into <name>{zip_suffix}.zip")
            self.browse_out_btn.configure(text="Save As")
        elif mode == "PDF to DOCX":
            self.out_lbl.configure(text="Output Word Document")
            self.out_hint_lbl.configure(text="defaults to pdf_out/<name>.docx")
            self.browse_out_btn.configure(text="Save As")
        else:
            self.out_lbl.configure(text="Output PDF")
            self.out_hint_lbl.configure(text="defaults to pdf_out/<name>.pdf")
            self.browse_out_btn.configure(text="Save As")

        if self.files and not self._custom_output:
            self.output_var.set(self.default_output_for(self.files))
        self._sync_action_buttons()
        self.refresh_details()

    def refresh_details(self):
        if not hasattr(self, "detail_label"):
            return

        mode = self.mode_var.get()
        count = len(self.files)

        if self._is_single_mode():
            if not count or not os.path.isfile(self.files[0]):
                hint = (
                    "Drop a .docx file or browse (uses Word or LibreOffice)"
                    if mode == "DOCX to PDF"
                    else "Drop a PDF or browse"
                )
                self.single_meta_lbl.configure(text=hint, text_color=TEXT_MUTED)
                return
            target = self.files[0]
            size_kb = os.path.getsize(target) / 1024
            if os.path.splitext(target)[1].lower() == ".pdf":
                try:
                    pages = self._detected_pages if (mode == "Split / Extract Pages" and self._detected_pages > 0) else get_pdf_page_count(target)
                    self.single_meta_lbl.configure(text=f"{pages} page(s)  •  {size_kb:.1f} KB", text_color="#93c5fd")
                    return
                except Exception:
                    pass
            self.single_meta_lbl.configure(text=f"{size_kb:.1f} KB", text_color="#93c5fd")
            return

        noun = "image" if mode == "Images to PDF" else "file"
        plural = noun if count == 1 else f"{noun}s"
        self.count_lbl.configure(text=f"  •  {count} {plural}")

        if not count:
            self.detail_label.configure(
                text=("Click a thumbnail to select, double-click to zoom, or use ← / → to reorder." if mode == "Images to PDF" else "Drop files anywhere, paste with Ctrl+V, or use the add button above."),
                text_color=TEXT_MUTED,
            )
            self._sync_action_buttons()
            return

        idx = max(0, self._active_queue_index())
        target = self.files[idx]
        ext = os.path.splitext(target)[1].lower()

        if ext == ".pdf" and os.path.isfile(target):
            try:
                pages = get_pdf_page_count(target)
                size_kb = os.path.getsize(target) / 1024
                self.detail_label.configure(
                    text=f"Selected #{idx + 1}: {os.path.basename(target)}  •  {pages} page(s)  •  {size_kb:.1f} KB",
                    text_color=TEXT_SECONDARY,
                )
                self._sync_action_buttons()
                return
            except Exception:
                pass

        if os.path.isfile(target):
            size_kb = os.path.getsize(target) / 1024
            self.detail_label.configure(
                text=f"Selected #{idx + 1}: {os.path.basename(target)}  •  {size_kb:.1f} KB",
                text_color=TEXT_SECONDARY,
            )
        else:
            self.detail_label.configure(
                text=f"Selected #{idx + 1}: {os.path.basename(target)}", text_color=TEXT_SECONDARY
            )
        self._sync_action_buttons()

    def _on_mode_changed(self, _m: str):
        self.files.clear()
        self._custom_output = False
        self._suppress = True
        try:
            self.single_input_var.set("")
            self.output_var.set("")
        finally:
            self._suppress = False
        self._rebuild_page_checkboxes(0, auto_select_all=False)
        self._refresh_list()
        self.sync_mode_ui()
        self._on_change()

    def _refresh_list(self, select_idx: int = 0):
        self.listbox.delete(0, "end")
        for i, p in enumerate(self.files, start=1):
            self.listbox.insert("end", f"{i:02d}.  {os.path.basename(p)}")
        if self.files:
            clamped = max(0, min(select_idx, len(self.files) - 1))
            self._img_selected_idx = clamped
            self.listbox.selection_set(clamped)
            self.listbox.see(clamped)
        else:
            self._img_selected_idx = 0
        self._rebuild_image_thumbnails()
        self.refresh_details()

    def _browse_inputs(self):
        mode = self.mode_var.get()
        if mode == "DOCX to PDF":
            p = filedialog.askopenfilename(
                title="Select Word Document", filetypes=[("Word documents", "*.docx *.doc"), ("All files", "*.*")]
            )
            if p:
                self._set_single_file(p, log_selection=True)
            return
        if mode in ("Split / Extract Pages", "PDF to DOCX"):
            p = filedialog.askopenfilename(
                title="Select PDF", filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")]
            )
            if p:
                self._set_single_file(p, log_selection=True)
            return
        if mode == "Images to PDF":
            ps = filedialog.askopenfilenames(
                title="Select Images",
                filetypes=[("Image files", "*.png *.jpg *.jpeg *.webp *.bmp *.tiff"), ("All files", "*.*")],
            )
            if ps:
                self._append_unique_files(list(ps), IMAGE_EXTS, "image", log_selection=True)
        else:
            ps = filedialog.askopenfilenames(
                title="Select PDFs", filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")]
            )
            if ps:
                self._append_unique_files(list(ps), PDF_EXTS, "PDF", log_selection=True)

        if self.files and not self._custom_output:
            self.output_var.set(self.default_output_for(self.files))

    def _remove_selected(self):
        if not self.files:
            return
        idx = self._active_queue_index()
        if idx < 0:
            idx = len(self.files) - 1
        removed = self.files.pop(idx)
        self._refresh_list(idx)
        self._log(f"Removed: {os.path.basename(removed)}", "INFO")
        if not self._custom_output:
            self.output_var.set(self.default_output_for(self.files) if self.files else "")

    def _move(self, delta: int):
        idx = self._active_queue_index()
        if idx < 0:
            return
        nxt = idx + delta
        if nxt < 0 or nxt >= len(self.files):
            return
        self.files[idx], self.files[nxt] = self.files[nxt], self.files[idx]
        self._refresh_list(nxt)
        if not self._custom_output:
            self.output_var.set(self.default_output_for(self.files))

    def _clear(self):
        self.files.clear()
        self._custom_output = False
        self._suppress = True
        try:
            self.single_input_var.set("")
            self.output_var.set("")
        finally:
            self._suppress = False
        self._rebuild_page_checkboxes(0, auto_select_all=False)
        self._refresh_list()

    def default_output_for(self, paths: list[str]) -> str:
        return build_pdf_output_path(
            self.mode_var.get(),
            paths,
            None,
            os.path.abspath(self.last_dir or self.default_dir),
            extract_format=self.extract_fmt_var.get(),
            page_ranges=self.ranges_var.get().strip(),
        )

    def _on_manual_output(self, _e=None):
        val = self.output_var.get().strip()
        default_val = self.default_output_for(self.files) if self.files else ""
        self._custom_output = bool(val) and os.path.normcase(val) != os.path.normcase(default_val)
        if val:
            candidate = os.path.abspath(val) if os.path.isdir(val) else os.path.dirname(os.path.abspath(val))
            if candidate and os.path.isdir(candidate) and os.path.normcase(candidate) != os.path.normcase(self.last_dir or ""):
                self.last_dir = candidate
                self._on_change()

    def _browse_output(self):
        if self._is_multi_output():
            ext = ".zip"
            ftypes = [("ZIP archives", "*.zip"), ("All files", "*.*")]
        elif self.mode_var.get() == "PDF to DOCX":
            ext = ".docx"
            ftypes = [("Word documents", "*.docx"), ("All files", "*.*")]
        else:
            ext = ".pdf"
            ftypes = [("PDF files", "*.pdf"), ("All files", "*.*")]

        cur = self.output_var.get().strip()
        if cur:
            init_dir, init_file = os.path.dirname(cur) or self.last_dir, os.path.basename(cur)
        elif self.files:
            sug = self.default_output_for(self.files)
            init_dir, init_file = os.path.dirname(sug), os.path.basename(sug)
        else:
            init_dir, init_file = self.last_dir, f"output{ext}"

        os.makedirs(init_dir, exist_ok=True)
        path = filedialog.asksaveasfilename(
            title=f"Save {ext.upper()[1:]} As",
            initialdir=init_dir,
            initialfile=init_file,
            defaultextension=ext,
            filetypes=ftypes,
        )
        if path:
            self.output_var.set(path)
            self.last_dir = os.path.dirname(os.path.abspath(path))
            self._custom_output = True
            self._on_immediate_save()
            self._log(f"Output: {path}", "INFO")

    def get_job_params(self) -> tuple[str, list[str], str | None, str, bool, str, int] | None:
        from tkinter import messagebox

        if not self.files:
            messagebox.showerror("No File Selected", "Select or drop an input file first.")
            return None

        mode = self.mode_var.get()
        extract_fmt = self.extract_fmt_var.get()
        ranges = self.ranges_var.get().strip()

        if mode == "Split / Extract Pages" and self._detected_pages > 0:
            try:
                parse_page_ranges(ranges, self._detected_pages)
            except ValueError as err:
                messagebox.showerror("Invalid Page Selection", str(err))
                return None

        try:
            default_ext = ".zip" if self._is_multi_output() else (".docx" if mode == "PDF to DOCX" else ".pdf")
            out_p = sanitize_output_file_path(self.output_var.get(), default_ext, self.files)
            target_dir = os.path.dirname(out_p) if out_p else (self.last_dir or self.default_dir)
            self.last_dir = validate_writable_dir(target_dir)
        except ValueError as err:
            messagebox.showerror("Invalid Output Path", str(err))
            return None

        return (
            mode,
            list(self.files),
            out_p,
            ranges,
            bool(self.force_var.get()),
            extract_fmt,
            int(self.dpi_var.get() or "200"),
        )
