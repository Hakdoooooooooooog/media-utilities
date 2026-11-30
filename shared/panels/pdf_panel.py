from collections.abc import Callable
import os
import tkinter as tk
from tkinter import filedialog
import customtkinter as ctk

from builders.pdf_tools.pdf_ops import PDF_MODES, build_pdf_output_path, parse_page_ranges
from shared.ui_styles import MENU_STYLE, SMALL_BTN_STYLE, make_card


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
        opts_card = make_card(self, padx=18, pady=(0, 8))
        top = ctk.CTkFrame(opts_card, fg_color="transparent")
        top.pack(fill="x", padx=10, pady=(10, 8))
        top.columnconfigure((0, 1), weight=1)

        ctk.CTkLabel(top, text="Operation", font=ctk.CTkFont(size=12)).grid(row=0, column=0, padx=6, pady=(0, 3), sticky="w")
        ctk.CTkOptionMenu(
            top, values=PDF_MODES, variable=self.mode_var, command=self._on_mode_changed, **MENU_STYLE
        ).grid(row=1, column=0, padx=6, pady=(0, 4), sticky="ew")

        self.range_box = ctk.CTkFrame(top, fg_color="transparent")
        self.range_box.grid(row=0, column=1, rowspan=2, padx=6, sticky="ew")
        ctk.CTkLabel(self.range_box, text="Pages to Extract (e.g., 1-3, 5)", font=ctk.CTkFont(size=12)).pack(
            anchor="w", pady=(0, 3)
        )
        ctk.CTkEntry(
            self.range_box, textvariable=self.ranges_var, placeholder_text="1-3, 5, 8-10",
            height=30, fg_color="#121417", border_color="#323944"
        ).pack(fill="x")

        files_card = make_card(self, padx=18, pady=(0, 8))
        hdr = ctk.CTkFrame(files_card, fg_color="transparent")
        hdr.pack(fill="x", padx=14, pady=(10, 4))

        self.list_lbl = ctk.CTkLabel(
            hdr, text="Input PDFs (in merge order)", font=ctk.CTkFont(size=12, weight="bold"), text_color="#d0d7e2"
        )
        self.list_lbl.pack(side="left")

        btn_row = ctk.CTkFrame(hdr, fg_color="transparent")
        btn_row.pack(side="right")

        self.add_btn = ctk.CTkButton(btn_row, text="Add PDFs", width=82, command=self._browse_inputs, **SMALL_BTN_STYLE)
        self.add_btn.pack(side="left", padx=(0, 5))

        self.up_btn = ctk.CTkButton(btn_row, text="Up", width=46, command=lambda: self._move(-1), **SMALL_BTN_STYLE)
        self.up_btn.pack(side="left", padx=(0, 5))

        self.down_btn = ctk.CTkButton(btn_row, text="Down", width=54, command=lambda: self._move(1), **SMALL_BTN_STYLE)
        self.down_btn.pack(side="left", padx=(0, 5))

        ctk.CTkButton(
            btn_row, text="Clear", width=54, height=28, font=ctk.CTkFont(size=11),
            fg_color="#4a2329", hover_color="#662e37", command=self._clear
        ).pack(side="left")

        list_wrap = ctk.CTkFrame(files_card, fg_color="#121417", border_width=1, border_color="#323944", corner_radius=6)
        list_wrap.pack(fill="x", padx=14, pady=(2, 8))

        self.listbox = tk.Listbox(
            list_wrap, height=4, bg="#121417", fg="#cfd7e3", selectbackground="#1f6aa5",
            selectforeground="#ffffff", borderwidth=0, highlightthickness=0, font=("Consolas", 10)
        )
        self.listbox.pack(fill="x", padx=6, pady=(6, 2))
        self.listbox.bind("<<ListboxSelect>>", lambda _e: self.refresh_details())

        self.detail_label = ctk.CTkLabel(
            list_wrap, text="Add files to inspect details.", font=ctk.CTkFont(size=10),
            text_color="#8e99a8", anchor="w", justify="left", wraplength=700
        )
        self.detail_label.pack(fill="x", padx=8, pady=(0, 6))

        ctk.CTkLabel(
            files_card, text="Output PDF (defaults to pdf_out/<name>.pdf)",
            font=ctk.CTkFont(size=12, weight="bold"), text_color="#d0d7e2", anchor="w"
        ).pack(fill="x", padx=14, pady=(0, 4))

        out_row = ctk.CTkFrame(files_card, fg_color="transparent")
        out_row.pack(fill="x", padx=14, pady=(0, 8))
        out_entry = ctk.CTkEntry(
            out_row, textvariable=self.output_var, placeholder_text="pdf_out/<name>_merged.pdf",
            height=32, fg_color="#121417", border_color="#323944"
        )
        out_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        out_entry.bind("<KeyRelease>", self._on_manual_output)
        ctk.CTkButton(
            out_row, text="Save As", width=96, height=32, fg_color="#2a313c", hover_color="#363f4d",
            command=self._browse_output
        ).pack(side="right")

        bot = ctk.CTkFrame(files_card, fg_color="transparent")
        bot.pack(fill="x", padx=14, pady=(0, 10))
        chk = ctk.CTkCheckBox(bot, text="Force Overwrite", variable=self.force_var, command=self._on_change)
        chk.pack(side="left")
        self._add_tooltip(chk, "Overwrite existing output PDF if present.")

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

    def sync_mode_ui(self):
        mode = self.mode_var.get()
        if mode == "Split / Extract Pages":
            self.range_box.grid()
            self.list_lbl.configure(text="Source PDF (1 file)")
            self.add_btn.configure(text="Select PDF")
            self.up_btn.configure(state="disabled")
            self.down_btn.configure(state="disabled")
        elif mode == "Images to PDF":
            self.range_box.grid_remove()
            self.list_lbl.configure(text="Input Images (in page order)")
            self.add_btn.configure(text="Add Images")
            self.up_btn.configure(state="normal")
            self.down_btn.configure(state="normal")
        else:
            self.range_box.grid_remove()
            self.list_lbl.configure(text="Input PDFs (in merge order)")
            self.add_btn.configure(text="Add PDFs")
            self.up_btn.configure(state="normal")
            self.down_btn.configure(state="normal")

        if self.files and not self._custom_output:
            self.output_var.set(self.default_output_for(self.files))
        self.refresh_details()

    def refresh_details(self):
        if not hasattr(self, "detail_label"):
            return
        if not self.files:
            self.detail_label.configure(text="Add files to inspect details.", text_color="#8e99a8")
            return

        sel = self.listbox.curselection()
        idx = sel[0] if (sel and sel[0] < len(self.files)) else 0
        target = self.files[idx]
        ext = os.path.splitext(target)[1].lower()

        if ext == ".pdf" and os.path.isfile(target):
            try:
                from pypdf import PdfReader

                reader = PdfReader(target)
                pages = len(reader.pages)
                summary = f"{os.path.basename(target)} • {pages} page(s)"
                if self.mode_var.get() == "Split / Extract Pages":
                    try:
                        picked = parse_page_ranges(self.ranges_var.get(), pages)
                        summary += f" • Will extract {len(picked)} page(s)"
                    except ValueError as err:
                        summary += f" • {err}"
                self.detail_label.configure(text=summary, text_color="#a8b4c4")
                return
            except Exception:
                pass

        self.detail_label.configure(text=f"{len(self.files)} file(s) queued", text_color="#a8b4c4")

    def _on_mode_changed(self, _m: str):
        self.files.clear()
        self._refresh_list()
        self.sync_mode_ui()
        self._on_change()

    def _refresh_list(self):
        self.listbox.delete(0, "end")
        for i, p in enumerate(self.files, start=1):
            self.listbox.insert("end", f"{i}. {os.path.basename(p)}  ({p})")
        if self.files:
            self.listbox.selection_set(0)
        self.refresh_details()

    def _browse_inputs(self):
        mode = self.mode_var.get()
        if mode == "Split / Extract Pages":
            p = filedialog.askopenfilename(title="Select PDF", filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")])
            if p:
                self.files = [p]
                self._refresh_list()
        elif mode == "Images to PDF":
            ps = filedialog.askopenfilenames(
                title="Select Images",
                filetypes=[("Image files", "*.png *.jpg *.jpeg *.webp *.bmp *.tiff"), ("All files", "*.*")],
            )
            if ps:
                self.files.extend(ps)
                self._refresh_list()
        else:
            ps = filedialog.askopenfilenames(title="Select PDFs", filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")])
            if ps:
                self.files.extend(ps)
                self._refresh_list()

        if self.files and not self._custom_output:
            self.output_var.set(self.default_output_for(self.files))

    def _move(self, delta: int):
        sel = self.listbox.curselection()
        if not sel:
            return
        idx, nxt = sel[0], sel[0] + delta
        if nxt < 0 or nxt >= len(self.files):
            return
        self.files[idx], self.files[nxt] = self.files[nxt], self.files[idx]
        self._refresh_list()
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(nxt)
        self.refresh_details()
        if not self._custom_output:
            self.output_var.set(self.default_output_for(self.files))

    def _clear(self):
        self.files.clear()
        self._refresh_list()
        if not self._custom_output:
            self.output_var.set("")

    def default_output_for(self, paths: list[str]) -> str:
        return build_pdf_output_path(self.mode_var.get(), paths, None, os.path.abspath(self.last_dir or self.default_dir))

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
            title="Save PDF As", initialdir=init_dir, initialfile=init_file,
            defaultextension=".pdf", filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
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
        return self.mode_var.get(), list(self.files), out_p, self.ranges_var.get().strip(), bool(self.force_var.get())