from collections.abc import Callable
import os
import tkinter as tk
from tkinter import filedialog
import customtkinter as ctk

from builders.pdf_tools.pdf_ops import PDF_MODES, build_pdf_output_path, parse_page_ranges
from shared.quick_io import IMAGE_EXTS, PDF_EXTS
from shared.ui_styles import (
    BORDER_SUBTLE,
    DEFAULT_ACCENT,
    DEFAULT_ACCENT_HOVER,
    ENTRY_STYLE,
    FONT_MICRO,
    FONT_SECTION,
    FONT_SMALL,
    INPUT_BG,
    SMALL_BTN_STYLE,
    SURFACE_ALT,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    make_card,
)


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

        self.mode_var = tk.StringVar(value="Merge PDFs")
        self.ranges_var = tk.StringVar(value="1-3")
        self.output_var = tk.StringVar()
        self.force_var = tk.BooleanVar(value=False)

        self._build()
        self._bind_traces()
        self.sync_mode_ui()

    def _build(self):
        # 1. Segmented Operation & Page Range Card
        opts_card = make_card(self, pady=(0, 10))
        top = ctk.CTkFrame(opts_card, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=10)

        self.mode_seg = ctk.CTkSegmentedButton(
            top,
            values=PDF_MODES,
            variable=self.mode_var,
            command=self._on_mode_changed,
            height=30,
            font=FONT_SMALL,
            fg_color=INPUT_BG,
            unselected_color=INPUT_BG,
            unselected_hover_color=SURFACE_ALT,
            selected_color=DEFAULT_ACCENT,
            selected_hover_color=DEFAULT_ACCENT_HOVER,
            text_color=TEXT_PRIMARY,
            corner_radius=7,
        )
        self.mode_seg.pack(side="left")
        self._add_tooltip(
            self.mode_seg,
            "Combine multiple PDFs, extract specific pages, or build a PDF from images.",
        )

        self.range_box = ctk.CTkFrame(top, fg_color="transparent")
        ctk.CTkLabel(
            self.range_box, text="Pages:", font=FONT_SMALL, text_color=TEXT_SECONDARY
        ).pack(side="left", padx=(0, 6))
        self.range_entry = ctk.CTkEntry(
            self.range_box, textvariable=self.ranges_var, placeholder_text="1-3, 5, 8-10",
            width=155, **ENTRY_STYLE,
        )
        self.range_entry.pack(side="left")
        self._add_tooltip(self.range_entry, "1-based page numbers or ranges separated by commas.")

        # 2. Queue & Output Card
        files_card = make_card(self, pady=(0, 4))

        hdr = ctk.CTkFrame(files_card, fg_color="transparent")
        hdr.pack(fill="x", padx=14, pady=(12, 6))

        title_wrap = ctk.CTkFrame(hdr, fg_color="transparent")
        title_wrap.pack(side="left")

        self.list_lbl = ctk.CTkLabel(
            title_wrap, text="Input PDFs", font=FONT_SECTION, text_color=TEXT_PRIMARY, anchor="w"
        )
        self.list_lbl.pack(side="left")

        self.count_lbl = ctk.CTkLabel(
            title_wrap, text="  •  0 files", font=FONT_SMALL, text_color=TEXT_MUTED, anchor="w"
        )
        self.count_lbl.pack(side="left")

        btn_row = ctk.CTkFrame(hdr, fg_color="transparent")
        btn_row.pack(side="right")

        self.add_btn = ctk.CTkButton(
            btn_row, text="+ Add PDFs", width=94, height=28, font=FONT_SMALL, corner_radius=7,
            command=self._browse_inputs,
        )
        self.add_btn.pack(side="left", padx=(0, 6))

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

        list_wrap = ctk.CTkFrame(
            files_card, fg_color=INPUT_BG, border_width=1, border_color=BORDER_SUBTLE, corner_radius=8
        )
        list_wrap.pack(fill="x", padx=14, pady=(0, 4))

        self.listbox = tk.Listbox(
            list_wrap,
            height=4,
            bg=INPUT_BG,
            fg="#cbd5e1",
            selectbackground=DEFAULT_ACCENT,
            selectforeground="#ffffff",
            activestyle="none",
            borderwidth=0,
            highlightthickness=0,
            font=("Consolas", 10),
        )
        self.listbox.pack(fill="x", padx=8, pady=6)
        self.listbox.bind("<<ListboxSelect>>", lambda _e: self._on_selection_changed())
        self.listbox.bind("<Delete>", lambda _e: self._remove_selected())
        self.listbox.bind("<BackSpace>", lambda _e: self._remove_selected())
        self.listbox.bind("<Alt-Up>", lambda _e: self._move(-1))
        self.listbox.bind("<Alt-Down>", lambda _e: self._move(1))

        self.detail_label = ctk.CTkLabel(
            files_card,
            text="Drop files anywhere, paste with Ctrl+V, or click '+ Add PDFs'.",
            font=FONT_MICRO,
            text_color=TEXT_MUTED,
            anchor="w",
            justify="left",
            wraplength=680,
        )
        self.detail_label.pack(fill="x", padx=14, pady=(0, 10))

        out_hdr = ctk.CTkFrame(files_card, fg_color="transparent")
        out_hdr.pack(fill="x", padx=14, pady=(0, 4))
        ctk.CTkLabel(out_hdr, text="Output PDF", font=FONT_SECTION, text_color=TEXT_PRIMARY, anchor="w").pack(side="left")
        ctk.CTkLabel(out_hdr, text="defaults to pdf_out/<name>.pdf", font=FONT_MICRO, text_color=TEXT_MUTED).pack(
            side="left", padx=(8, 0)
        )

        out_row = ctk.CTkFrame(files_card, fg_color="transparent")
        out_row.pack(fill="x", padx=14, pady=(0, 10))

        out_entry = ctk.CTkEntry(
            out_row, textvariable=self.output_var, placeholder_text="Auto-generated output path...", **ENTRY_STYLE
        )
        out_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        out_entry.bind("<KeyRelease>", self._on_manual_output)

        ctk.CTkButton(
            out_row, text="Save As", width=92, height=32, corner_radius=7,
            fg_color=SURFACE_ALT, hover_color="#28313e", border_width=1, border_color=BORDER_SUBTLE,
            command=self._browse_output,
        ).pack(side="right")

        bot = ctk.CTkFrame(files_card, fg_color="transparent")
        bot.pack(fill="x", padx=14, pady=(0, 12))
        chk = ctk.CTkCheckBox(
            bot, text="Overwrite existing file", variable=self.force_var, command=self._on_change
        )
        chk.pack(side="left")
        self._add_tooltip(chk, "Replace the destination PDF if a file with that name already exists.")

    def _bind_traces(self):
        for v in (self.mode_var, self.ranges_var, self.force_var, self.output_var):
            v.trace_add("write", lambda *_a: self._on_change())
        self.ranges_var.trace_add("write", lambda *_a: self.refresh_details())

    def load_files(self, paths: list[str], log_selection: bool = True):
        valid = [os.path.abspath(p) for p in paths if os.path.isfile(p)]
        if not valid:
            return
        pdfs = [p for p in valid if os.path.splitext(p)[1].lower() in PDF_EXTS]
        imgs = [p for p in valid if os.path.splitext(p)[1].lower() in IMAGE_EXTS]

        if imgs and not pdfs:
            if self.mode_var.get() != "Images to PDF":
                self.files.clear()
                self.mode_var.set("Images to PDF")
                self.sync_mode_ui()
            self.files.extend(imgs)
            self._refresh_list(len(self.files) - len(imgs))
            if log_selection:
                self._log(f"Added {len(imgs)} image(s) to PDF queue.", "INFO")
        elif pdfs:
            if self.mode_var.get() == "Images to PDF":
                self.files.clear()
                self.mode_var.set("Merge PDFs" if len(pdfs) > 1 else "Split / Extract Pages")
                self.sync_mode_ui()
            if self.mode_var.get() == "Split / Extract Pages":
                if len(pdfs) > 1:
                    self.mode_var.set("Merge PDFs")
                    self.sync_mode_ui()
                    self.files.extend(pdfs)
                    self._refresh_list(len(self.files) - len(pdfs))
                else:
                    self.files = [pdfs[0]]
                    self._refresh_list(0)
            else:
                self.files.extend(pdfs)
                self._refresh_list(len(self.files) - len(pdfs))
            if log_selection:
                self._log(f"Added {len(pdfs)} PDF(s) to queue.", "INFO")

        if self.files and not self._custom_output:
            self.output_var.set(self.default_output_for(self.files))

    def apply_norm(self, norm: dict):
        self._suppress = True
        try:
            self.mode_var.set(norm["pdf_mode"] if norm["pdf_mode"] in PDF_MODES else "Merge PDFs")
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
        out_dir = os.path.dirname(os.path.abspath(out_val)) if out_val else self.last_dir
        return {
            "pdf_mode": self.mode_var.get(),
            "pdf_page_ranges": self.ranges_var.get().strip() or "1-3",
            "pdf_force": bool(self.force_var.get()),
            "pdf_output_dir": out_dir,
        }

    def _sync_action_buttons(self):
        count = len(self.files)
        mode = self.mode_var.get()
        can_reorder = mode != "Split / Extract Pages" and count > 1

        sel = self.listbox.curselection()
        idx = sel[0] if (sel and sel[0] < count) else -1

        self.remove_btn.configure(state="normal" if count > 0 else "disabled")
        self.clear_btn.configure(state="normal" if count > 0 else "disabled")
        self.up_btn.configure(state="normal" if (can_reorder and idx > 0) else "disabled")
        self.down_btn.configure(
            state="normal" if (can_reorder and 0 <= idx < count - 1) else "disabled"
        )

    def _on_selection_changed(self):
        self._sync_action_buttons()
        self.refresh_details()

    def sync_mode_ui(self):
        mode = self.mode_var.get()
        if mode == "Split / Extract Pages":
            self.range_box.pack(side="right")
            self.list_lbl.configure(text="Source PDF")
            self.add_btn.configure(text="Select PDF")
        elif mode == "Images to PDF":
            self.range_box.pack_forget()
            self.list_lbl.configure(text="Input Images")
            self.add_btn.configure(text="+ Add Images")
        else:
            self.range_box.pack_forget()
            self.list_lbl.configure(text="Input PDFs")
            self.add_btn.configure(text="+ Add PDFs")

        if self.files and not self._custom_output:
            self.output_var.set(self.default_output_for(self.files))
        self._sync_action_buttons()
        self.refresh_details()

    def refresh_details(self):
        if not hasattr(self, "detail_label"):
            return

        count = len(self.files)
        noun = "image" if self.mode_var.get() == "Images to PDF" else "file"
        plural = noun if count == 1 else f"{noun}s"
        self.count_lbl.configure(text=f"  •  {count} {plural}")

        if not count:
            hint = (
                "Drop a PDF or click 'Select PDF' to choose page ranges."
                if self.mode_var.get() == "Split / Extract Pages"
                else "Drop files anywhere, paste with Ctrl+V, or use the add button above."
            )
            self.detail_label.configure(text=hint, text_color=TEXT_MUTED)
            self._sync_action_buttons()
            return

        sel = self.listbox.curselection()
        idx = sel[0] if (sel and sel[0] < count) else 0
        target = self.files[idx]
        ext = os.path.splitext(target)[1].lower()

        if ext == ".pdf" and os.path.isfile(target):
            try:
                from pypdf import PdfReader

                reader = PdfReader(target)
                pages = len(reader.pages)
                size_kb = os.path.getsize(target) / 1024
                summary = f"Selected #{idx + 1}: {os.path.basename(target)}  •  {pages} page(s)  •  {size_kb:.1f} KB"
                if self.mode_var.get() == "Split / Extract Pages":
                    try:
                        picked = parse_page_ranges(self.ranges_var.get(), pages)
                        summary += f"  •  Extracting {len(picked)} page(s)"
                    except ValueError as err:
                        summary += f"  •  {err}"
                self.detail_label.configure(text=summary, text_color=TEXT_SECONDARY)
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
        self._refresh_list()
        self.sync_mode_ui()
        self._on_change()

    def _refresh_list(self, select_idx: int = 0):
        self.listbox.delete(0, "end")
        for i, p in enumerate(self.files, start=1):
            self.listbox.insert("end", f"{i:02d}.  {os.path.basename(p)}")
        if self.files:
            clamped = max(0, min(select_idx, len(self.files) - 1))
            self.listbox.selection_set(clamped)
        self.refresh_details()

    def _browse_inputs(self):
        mode = self.mode_var.get()
        if mode == "Split / Extract Pages":
            p = filedialog.askopenfilename(
                title="Select PDF", filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")]
            )
            if p:
                self.files = [p]
                self._refresh_list(0)
                self._log(f"Selected PDF: {os.path.basename(p)}", "INFO")
        elif mode == "Images to PDF":
            ps = filedialog.askopenfilenames(
                title="Select Images",
                filetypes=[("Image files", "*.png *.jpg *.jpeg *.webp *.bmp *.tiff"), ("All files", "*.*")],
            )
            if ps:
                self.files.extend(ps)
                self._refresh_list(len(self.files) - len(ps))
                self._log(f"Added {len(ps)} image(s).", "INFO")
        else:
            ps = filedialog.askopenfilenames(
                title="Select PDFs", filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")]
            )
            if ps:
                self.files.extend(ps)
                self._refresh_list(len(self.files) - len(ps))
                self._log(f"Added {len(ps)} PDF(s).", "INFO")

        if self.files and not self._custom_output:
            self.output_var.set(self.default_output_for(self.files))

    def _remove_selected(self):
        if not self.files:
            return
        sel = self.listbox.curselection()
        idx = sel[0] if (sel and sel[0] < len(self.files)) else len(self.files) - 1
        removed = self.files.pop(idx)
        self._refresh_list(idx)
        self._log(f"Removed: {os.path.basename(removed)}", "INFO")
        if not self._custom_output:
            self.output_var.set(self.default_output_for(self.files) if self.files else "")

    def _move(self, delta: int):
        sel = self.listbox.curselection()
        if not sel:
            return
        idx, nxt = sel[0], sel[0] + delta
        if nxt < 0 or nxt >= len(self.files):
            return
        self.files[idx], self.files[nxt] = self.files[nxt], self.files[idx]
        self._refresh_list(nxt)
        if not self._custom_output:
            self.output_var.set(self.default_output_for(self.files))

    def _clear(self):
        self.files.clear()
        self._refresh_list()
        if not self._custom_output:
            self.output_var.set("")

    def default_output_for(self, paths: list[str]) -> str:
        return build_pdf_output_path(
            self.mode_var.get(), paths, None, os.path.abspath(self.last_dir or self.default_dir)
        )

    def _on_manual_output(self, _e=None):
        self._custom_output = bool(self.output_var.get().strip())
        self._on_change()

    def _browse_output(self):
        cur = self.output_var.get().strip()
        if cur:
            init_dir, init_file = os.path.dirname(cur) or self.last_dir, os.path.basename(cur)
        elif self.files:
            sug = self.default_output_for(self.files)
            init_dir, init_file = os.path.dirname(sug), os.path.basename(sug)
        else:
            init_dir, init_file = self.last_dir, "output.pdf"

        os.makedirs(init_dir, exist_ok=True)
        path = filedialog.asksaveasfilename(
            title="Save PDF As",
            initialdir=init_dir,
            initialfile=init_file,
            defaultextension=".pdf",
            filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
        )
        if path:
            self.output_var.set(path)
            self.last_dir = os.path.dirname(os.path.abspath(path))
            self._custom_output = True
            self._on_immediate_save()
            self._log(f"Output PDF: {path}", "INFO")

    def get_job_params(self) -> tuple[str, list[str], str | None, str, bool] | None:
        from tkinter import messagebox

        if not self.files:
            messagebox.showerror("No Files Selected", "Add one or more input files first.")
            return None
        out_p = self.output_var.get().strip() or None
        self.last_dir = os.path.dirname(os.path.abspath(out_p)) if out_p else self.default_dir
        return (
            self.mode_var.get(),
            list(self.files),
            out_p,
            self.ranges_var.get().strip(),
            bool(self.force_var.get()),
        )
