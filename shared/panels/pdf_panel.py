from collections.abc import Callable
import os
import tkinter as tk
from tkinter import filedialog
import customtkinter as ctk

from builders.pdf_tools.pdf_ops import PDF_MODES, build_pdf_output_path, parse_page_ranges
from shared.ui_styles import FONT_MICRO, FONT_SECTION, FONT_SMALL, MENU_STYLE, SMALL_BTN_STYLE, make_card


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
        # 1. Operation & Page Range Card
        opts_card = make_card(self, padx=18, pady=(0, 8))
        top = ctk.CTkFrame(opts_card, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=10)

        mode_box = ctk.CTkFrame(top, fg_color="transparent")
        mode_box.pack(side="left", fill="x", expand=True)

        mode_lbl = ctk.CTkLabel(
            mode_box, text="Operation", font=FONT_SECTION, text_color="#d0d7e2", anchor="w"
        )
        mode_lbl.pack(anchor="w", pady=(0, 4))

        mode_menu = ctk.CTkOptionMenu(
            mode_box,
            values=PDF_MODES,
            variable=self.mode_var,
            command=self._on_mode_changed,
            width=220,
            **MENU_STYLE,
        )
        mode_menu.pack(anchor="w")
        self._add_tooltip(
            [mode_lbl, mode_menu],
            "Combine multiple PDFs, extract specific pages, or build a PDF from images.",
        )

        self.range_box = ctk.CTkFrame(top, fg_color="transparent")
        range_lbl = ctk.CTkLabel(
            self.range_box,
            text="Pages to Extract",
            font=FONT_SECTION,
            text_color="#d0d7e2",
            anchor="w",
        )
        range_lbl.pack(anchor="w", pady=(0, 4))

        self.range_entry = ctk.CTkEntry(
            self.range_box,
            textvariable=self.ranges_var,
            placeholder_text="e.g. 1-3, 5, 8-10",
            width=210,
            height=30,
            fg_color="#121417",
            border_color="#323944",
        )
        self.range_entry.pack(anchor="w")
        self._add_tooltip(
            [range_lbl, self.range_entry],
            "1-based page numbers or ranges separated by commas.",
        )

        # 2. Queue & Output Card
        files_card = make_card(self, padx=18, pady=(0, 8))

        hdr = ctk.CTkFrame(files_card, fg_color="transparent")
        hdr.pack(fill="x", padx=14, pady=(10, 6))

        title_wrap = ctk.CTkFrame(hdr, fg_color="transparent")
        title_wrap.pack(side="left")

        self.list_lbl = ctk.CTkLabel(
            title_wrap,
            text="Input PDFs",
            font=FONT_SECTION,
            text_color="#d0d7e2",
            anchor="w",
        )
        self.list_lbl.pack(side="left")

        self.count_lbl = ctk.CTkLabel(
            title_wrap,
            text="  •  0 files",
            font=FONT_SMALL,
            text_color="#8e99a8",
            anchor="w",
        )
        self.count_lbl.pack(side="left")

        btn_row = ctk.CTkFrame(hdr, fg_color="transparent")
        btn_row.pack(side="right")

        self.add_btn = ctk.CTkButton(
            btn_row,
            text="+ Add PDFs",
            width=96,
            height=28,
            font=FONT_SMALL,
            command=self._browse_inputs,
        )
        self.add_btn.pack(side="left", padx=(0, 6))

        self.remove_btn = ctk.CTkButton(
            btn_row,
            text="Remove",
            width=66,
            command=self._remove_selected,
            **SMALL_BTN_STYLE,
        )
        self.remove_btn.pack(side="left", padx=(0, 4))

        self.up_btn = ctk.CTkButton(
            btn_row, text="↑", width=34, command=lambda: self._move(-1), **SMALL_BTN_STYLE
        )
        self.up_btn.pack(side="left", padx=(0, 4))
        self._add_tooltip(self.up_btn, "Move selected item up")

        self.down_btn = ctk.CTkButton(
            btn_row, text="↓", width=34, command=lambda: self._move(1), **SMALL_BTN_STYLE
        )
        self.down_btn.pack(side="left", padx=(0, 6))
        self._add_tooltip(self.down_btn, "Move selected item down")

        self.clear_btn = ctk.CTkButton(
            btn_row,
            text="Clear",
            width=56,
            height=28,
            font=FONT_SMALL,
            fg_color="#4a2329",
            hover_color="#662e37",
            command=self._clear,
        )
        self.clear_btn.pack(side="left")

        list_wrap = ctk.CTkFrame(
            files_card,
            fg_color="#121417",
            border_width=1,
            border_color="#323944",
            corner_radius=8,
        )
        list_wrap.pack(fill="x", padx=14, pady=(0, 4))

        self.listbox = tk.Listbox(
            list_wrap,
            height=4,
            bg="#121417",
            fg="#cfd7e3",
            selectbackground="#1f6aa5",
            selectforeground="#ffffff",
            activestyle="none",
            borderwidth=0,
            highlightthickness=0,
            font=("Consolas", 10),
        )
        self.listbox.pack(fill="x", padx=8, pady=6)
        self.listbox.bind("<<ListboxSelect>>", lambda _e: self._on_selection_changed())

        self.detail_label = ctk.CTkLabel(
            files_card,
            text="No files queued yet. Click '+ Add PDFs' to get started.",
            font=FONT_MICRO,
            text_color="#8e99a8",
            anchor="w",
            justify="left",
            wraplength=700,
        )
        self.detail_label.pack(fill="x", padx=14, pady=(0, 8))

        out_lbl = ctk.CTkLabel(
            files_card,
            text="Output PDF",
            font=FONT_SECTION,
            text_color="#d0d7e2",
            anchor="w",
        )
        out_lbl.pack(fill="x", padx=14, pady=(0, 4))

        out_row = ctk.CTkFrame(files_card, fg_color="transparent")
        out_row.pack(fill="x", padx=14, pady=(0, 8))

        out_entry = ctk.CTkEntry(
            out_row,
            textvariable=self.output_var,
            placeholder_text="Defaults to pdf_out/<name>.pdf",
            height=32,
            fg_color="#121417",
            border_color="#323944",
        )
        out_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        out_entry.bind("<KeyRelease>", self._on_manual_output)

        ctk.CTkButton(
            out_row,
            text="Save As",
            width=96,
            height=32,
            fg_color="#2a313c",
            hover_color="#363f4d",
            command=self._browse_output,
        ).pack(side="right")

        bot = ctk.CTkFrame(files_card, fg_color="transparent")
        bot.pack(fill="x", padx=14, pady=(0, 10))
        chk = ctk.CTkCheckBox(
            bot, text="Overwrite existing file", variable=self.force_var, command=self._on_change
        )
        chk.pack(side="left")
        self._add_tooltip(chk, "Replace the destination PDF if a file with that name already exists.")

    def _bind_traces(self):
        for v in (self.mode_var, self.ranges_var, self.force_var, self.output_var):
            v.trace_add("write", lambda *_a: self._on_change())
        self.ranges_var.trace_add("write", lambda *_a: self.refresh_details())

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
            self.range_box.pack(side="right", padx=(16, 0))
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
                "Select a PDF to choose page ranges."
                if self.mode_var.get() == "Split / Extract Pages"
                else "No files queued yet. Use the add button above to select files."
            )
            self.detail_label.configure(text=hint, text_color="#8e99a8")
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
                self.detail_label.configure(text=summary, text_color="#a8b4c4")
                self._sync_action_buttons()
                return
            except Exception:
                pass

        if os.path.isfile(target):
            size_kb = os.path.getsize(target) / 1024
            self.detail_label.configure(
                text=f"Selected #{idx + 1}: {os.path.basename(target)}  •  {size_kb:.1f} KB",
                text_color="#a8b4c4",
            )
        else:
            self.detail_label.configure(
                text=f"Selected #{idx + 1}: {os.path.basename(target)}", text_color="#a8b4c4"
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