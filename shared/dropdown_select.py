from collections.abc import Callable
import tkinter as tk
import customtkinter as ctk

from shared.ui_styles import (
    DEFAULT_ACCENT,
    DEFAULT_ACCENT_HOVER,
    DEFAULT_BORDER,
    FONT_SMALL,
    FONT_SMALL_BOLD,
)


class CheckDropdown(ctk.CTkFrame):
    """Searchable checkbox dropdown with default selection support and clean dismiss handling."""

    def __init__(
        self,
        parent,
        items: list[str] | None = None,
        default_value: str | None = None,
        placeholder: str = "Search & select...",
        on_selection_change: Callable[[list[str]], None] | None = None,
        width: int = 220,
        **kwargs,
    ):
        super().__init__(parent, fg_color="transparent", width=width, **kwargs)
        self._on_selection_change = on_selection_change
        self._items: list[str] = []
        self._vars: dict[str, tk.BooleanVar] = {}
        self._open = False
        self._popup: tk.Toplevel | None = None
        self._configure_funcid: str | None = None
        self._click_funcid: str | None = None
        self._suppress_search = False
        self._is_filtering = False
        self._placeholder = placeholder

        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_a: self._on_search_typed())

        box = ctk.CTkFrame(
            self,
            fg_color="#121417",
            border_width=1,
            border_color="#323944",
            corner_radius=8,
            height=32,
        )
        box.pack(fill="x")
        box.pack_propagate(False)

        self.entry = ctk.CTkEntry(
            box,
            textvariable=self.search_var,
            placeholder_text=placeholder,
            border_width=0,
            fg_color="transparent",
            font=FONT_SMALL,
            height=28,
        )
        self.entry.pack(side="left", fill="both", expand=True, padx=(10, 4))
        self.entry.bind("<FocusIn>", self._on_entry_focus_in)
        self.entry.bind("<Down>", lambda _e: self.open_dropdown())
        self.entry.bind("<Escape>", lambda _e: self.close_dropdown())

        self.clear_btn = ctk.CTkButton(
            box,
            text="×",
            width=22,
            height=22,
            corner_radius=6,
            fg_color="transparent",
            hover_color="#262d37",
            text_color="#8e99a8",
            font=FONT_SMALL,
            command=self._clear_search,
        )
        self.clear_btn.pack(side="left", padx=(0, 2))

        self.toggle_btn = ctk.CTkButton(
            box,
            text="⌄",
            width=22,
            height=22,
            corner_radius=6,
            fg_color="transparent",
            hover_color="#262d37",
            text_color="#b8c2cf",
            font=FONT_SMALL,
            command=self.toggle_dropdown,
        )
        self.toggle_btn.pack(side="left", padx=(0, 6))

        if items is not None:
            initial_checked = {default_value} if (default_value and default_value in items) else set()
            self.set_items(items, checked=initial_checked)

    def _sync_display_text(self):
        if self._is_filtering:
            return
        checked = self.get_checked()
        self._suppress_search = True
        try:
            if not checked:
                self.search_var.set("")
            elif len(checked) == 1:
                self.search_var.set(checked[0])
            else:
                self.search_var.set(f"{checked[0]} (+{len(checked) - 1})")
        finally:
            self._suppress_search = False

    def set_items(self, items: list[str], checked: set[str] | None = None):
        prev_checked = {k for k, v in self._vars.items() if v.get()}
        target_checked = checked if checked is not None else prev_checked
        self._items = list(items)
        self._vars = {
            item: tk.BooleanVar(value=(item in target_checked)) for item in self._items
        }
        self._sync_display_text()
        if self._open:
            self._rebuild_rows()

    def set_checked(self, checked: set[str]):
        for item, var in self._vars.items():
            var.set(item in checked)
        self._sync_display_text()
        if self._open:
            self._rebuild_rows()

    def get_checked(self) -> list[str]:
        return [item for item in self._items if self._vars.get(item) and self._vars[item].get()]

    def toggle_dropdown(self):
        if self._open:
            self.close_dropdown()
        else:
            self.open_dropdown()

    def _on_entry_focus_in(self, _event):
        self._is_filtering = True
        self._suppress_search = True
        try:
            self.search_var.set("")
        finally:
            self._suppress_search = False
        self.open_dropdown()

    def open_dropdown(self):
        if self._open:
            self._rebuild_rows()
            return

        self.update_idletasks()
        x = self.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height() + 4
        w = max(self.winfo_width(), 220)
        popup_h = min(176, max(76, len(self._items) * 34 + 14))

        popup = tk.Toplevel(self)
        popup.wm_overrideredirect(True)
        popup.configure(bg=DEFAULT_BORDER)
        popup.geometry(f"{w}x{popup_h}+{x}+{y}")
        popup.lift()

        inner = ctk.CTkFrame(
            popup,
            fg_color="#1b1f24",
            border_width=1,
            border_color=DEFAULT_BORDER,
            corner_radius=8,
        )
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        self._scroll = ctk.CTkScrollableFrame(inner, fg_color="transparent")
        self._scroll.pack(fill="both", expand=True, padx=4, pady=4)

        self._popup = popup
        self._open = True
        self.toggle_btn.configure(text="⌃")
        self._rebuild_rows()

        top = self.winfo_toplevel()
        self._configure_funcid = top.bind("<Configure>", self._on_parent_move, add="+")
        self._click_funcid = top.bind("<Button-1>", self._on_outside_click, add="+")

    def close_dropdown(self):
        self._is_filtering = False
        self.toggle_btn.configure(text="⌄")

        top = self.winfo_toplevel()
        if self._configure_funcid:
            try:
                top.unbind("<Configure>", self._configure_funcid)
            except Exception:
                pass
            self._configure_funcid = None
        if self._click_funcid:
            try:
                top.unbind("<Button-1>", self._click_funcid)
            except Exception:
                pass
            self._click_funcid = None

        popup = self._popup
        self._popup = None
        self._open = False
        if popup is not None:
            try:
                popup.grab_release()
            except Exception:
                pass
            try:
                popup.destroy()
            except Exception:
                pass

        self._sync_display_text()

    def _on_parent_move(self, _event):
        if not self._open or self._popup is None:
            return
        x = self.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height() + 4
        w = max(self.winfo_width(), 220)
        popup_h = min(176, max(76, len(self._items) * 34 + 14))
        try:
            self._popup.geometry(f"{w}x{popup_h}+{x}+{y}")
        except Exception:
            pass

    @staticmethod
    def _widget_in_tree(widget: tk.Misc | None, root: tk.Misc | None) -> bool:
        cur = widget
        while cur is not None:
            if cur is root:
                return True
            parent_name = cur.winfo_parent()
            if not parent_name:
                break
            try:
                cur = cur.nametowidget(parent_name)
            except Exception:
                break
        return False

    def _on_outside_click(self, event):
        if not self._open or self._popup is None:
            return
        clicked = event.widget
        if self._widget_in_tree(clicked, self) or self._widget_in_tree(clicked, self._popup):
            return
        self.close_dropdown()

    def _on_search_typed(self):
        if self._suppress_search:
            return
        self._is_filtering = True
        if not self._open:
            self.open_dropdown()
        else:
            self._rebuild_rows()

    def _clear_search(self):
        self._is_filtering = True
        self._suppress_search = True
        try:
            self.search_var.set("")
        finally:
            self._suppress_search = False
        if not self._open:
            self.open_dropdown()
        else:
            self._rebuild_rows()
        self.entry.focus_set()

    def _rebuild_rows(self):
        if not self._open or not hasattr(self, "_scroll"):
            return
        for child in self._scroll.winfo_children():
            child.destroy()

        query = self.search_var.get().strip().lower()
        matches = [item for item in self._items if not query or query in item.lower()]

        if not matches:
            ctk.CTkLabel(
                self._scroll,
                text="No matching items",
                font=FONT_SMALL,
                text_color="#8e99a8",
                anchor="w",
            ).pack(fill="x", padx=8, pady=6)
            return

        for item in matches:
            var = self._vars[item]
            chk = ctk.CTkCheckBox(
                self._scroll,
                text=item,
                variable=var,
                font=FONT_SMALL,
                text_color="#d0d7e2",
                fg_color=DEFAULT_ACCENT,
                hover_color="#144870",
                border_color="#465161",
                command=self._handle_check,
            )
            chk.pack(fill="x", padx=6, pady=3, anchor="w")

    def _handle_check(self):
        self._is_filtering = False
        self._sync_display_text()
        if self._on_selection_change:
            self._on_selection_change(self.get_checked())



class SelectDropdown(ctk.CTkFrame):
    """Single-select dropdown: a button showing the current value and a popup list.

    Bound to a ``tk.StringVar`` so callers keep one source of truth. Dismisses on
    outside click, Escape, window move, or selection.
    """

    ROW_H = 32

    def __init__(
        self,
        parent,
        values: list[str],
        variable: tk.StringVar,
        on_select: Callable[[str], None] | None = None,
        width: int = 190,
        label: str | None = None,
        **kwargs,
    ):
        super().__init__(parent, fg_color="transparent", **kwargs)
        self._values = list(values)
        self._var = variable
        self._on_select = on_select
        self._popup: tk.Toplevel | None = None
        self._configure_funcid: str | None = None
        self._click_funcid: str | None = None
        self._key_funcid: str | None = None

        if label:
            ctk.CTkLabel(
                self, text=label, font=FONT_SMALL_BOLD, text_color="#8e99a8"
            ).pack(side="left", padx=(2, 8))

        self.button = ctk.CTkButton(
            self,
            text="",
            width=width,
            height=32,
            corner_radius=8,
            anchor="w",
            font=FONT_SMALL_BOLD,
            fg_color="#181c22",
            hover_color="#262d37",
            border_width=1,
            border_color="#323944",
            text_color="#e6ebf2",
            command=self.toggle,
        )
        self.button.pack(side="left")
        self._arrow = ctk.CTkLabel(
            self.button, text="⌄", font=FONT_SMALL_BOLD, text_color="#b8c2cf", width=18
        )
        self._arrow.place(relx=1.0, rely=0.5, x=-10, anchor="e")
        self._arrow.bind("<Button-1>", lambda _e: self.toggle())
        self._refresh_text()

    # --- public API ---
    def get(self) -> str:
        return self._var.get()

    def set(self, value: str):
        if value in self._values:
            self._var.set(value)
            self._refresh_text()

    def set_values(self, values: list[str]):
        self._values = list(values)
        if self._var.get() not in self._values and self._values:
            self._var.set(self._values[0])
        self._refresh_text()

    def toggle(self):
        if self._popup is not None:
            self.close()
        else:
            self.open()

    def open(self):
        if self._popup is not None or not self._values:
            return
        self.update_idletasks()
        x = self.button.winfo_rootx()
        y = self.button.winfo_rooty() + self.button.winfo_height() + 4
        w = max(self.button.winfo_width(), 160)
        h = len(self._values) * (self.ROW_H + 2) + 12

        popup = tk.Toplevel(self)
        popup.wm_overrideredirect(True)
        popup.configure(bg=DEFAULT_BORDER)
        popup.geometry(f"{w}x{h}+{x}+{y}")
        popup.lift()

        inner = ctk.CTkFrame(
            popup,
            fg_color="#1b1f24",
            border_width=1,
            border_color=DEFAULT_BORDER,
            corner_radius=8,
        )
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        current = self._var.get()
        self._rows: list[ctk.CTkButton] = []
        self._hover_idx = self._values.index(current) if current in self._values else 0
        for idx, value in enumerate(self._values):
            row = ctk.CTkButton(
                inner,
                text="",
                height=self.ROW_H,
                corner_radius=6,
                anchor="w",
                font=FONT_SMALL,
                command=lambda v=value: self._choose(v),
            )
            row.pack(fill="x", padx=5, pady=(5, 0) if idx == 0 else (2, 0))
            row.bind("<Enter>", lambda _e, i=idx: self._set_hover(i), add="+")
            self._rows.append(row)

        self._popup = popup
        self._style_rows()
        self._arrow.configure(text="⌃")
        top = self.winfo_toplevel()
        self._configure_funcid = top.bind("<Configure>", self._on_parent_move, add="+")
        self._click_funcid = top.bind("<Button-1>", self._on_outside_click, add="+")
        self._key_funcid = top.bind("<Escape>", lambda _e: self.close(), add="+")
        self._nav_ids = [
            (seq, top.bind(seq, fn, add="+"))
            for seq, fn in (
                ("<Up>", lambda _e: self._move_hover(-1)),
                ("<Down>", lambda _e: self._move_hover(1)),
                ("<Return>", lambda _e: self._choose(self._values[self._hover_idx])),
            )
        ]

    def _set_hover(self, idx: int):
        self._hover_idx = idx
        self._style_rows()

    def _move_hover(self, delta: int):
        if self._popup is None:
            return
        self._hover_idx = (self._hover_idx + delta) % len(self._values)
        self._style_rows()

    def _style_rows(self):
        current = self._var.get()
        for idx, (value, row) in enumerate(zip(self._values, self._rows)):
            active = value == current
            hovered = idx == self._hover_idx
            row.configure(
                text=f"{'✓' if active else ' '}  {value}",
                font=FONT_SMALL_BOLD if active else FONT_SMALL,
                fg_color=DEFAULT_ACCENT if active else ("#262d37" if hovered else "transparent"),
                hover_color=DEFAULT_ACCENT_HOVER if active else "#2d3541",
                text_color="#ffffff" if active else "#cfd7e3",
            )

    def close(self):
        self._arrow.configure(text="⌄")
        top = self.winfo_toplevel()
        for seq, fid in getattr(self, "_nav_ids", []):
            try:
                top.unbind(seq, fid)
            except Exception:
                pass
        self._nav_ids = []
        for seq, attr in (
            ("<Configure>", "_configure_funcid"),
            ("<Button-1>", "_click_funcid"),
            ("<Escape>", "_key_funcid"),
        ):
            fid = getattr(self, attr)
            if fid:
                try:
                    top.unbind(seq, fid)
                except Exception:
                    pass
                setattr(self, attr, None)
        popup, self._popup = self._popup, None
        if popup is not None:
            try:
                popup.destroy()
            except Exception:
                pass

    # --- internals ---
    def _refresh_text(self):
        self.button.configure(text=self._var.get())

    def _choose(self, value: str):
        changed = value != self._var.get()
        self._var.set(value)
        self._refresh_text()
        self.after(10, self.close)
        if changed and self._on_select:
            self._on_select(value)

    def _on_parent_move(self, _event):
        if self._popup is None:
            return
        x = self.button.winfo_rootx()
        y = self.button.winfo_rooty() + self.button.winfo_height() + 4
        try:
            self._popup.geometry(f"+{x}+{y}")
        except Exception:
            pass

    def _on_outside_click(self, event):
        if self._popup is None:
            return
        w = event.widget
        if CheckDropdown._widget_in_tree(w, self) or CheckDropdown._widget_in_tree(w, self._popup):
            return
        self.close()
