from collections.abc import Callable
import tkinter as tk
from tkinter import messagebox, simpledialog
import customtkinter as ctk

from shared.config_store import normalize_settings
from shared.ui_styles import SMALL_BTN_STYLE, make_card


class ProfileBar(ctk.CTkFrame):
    def __init__(
        self,
        parent,
        config_data: dict,
        get_settings: Callable[[], dict],
        apply_settings: Callable[[dict], None],
        flush_config: Callable[[bool], None],
        log: Callable[[str, str], None],
        add_tooltip: Callable,
        **pack_kwargs,
    ):
        super().__init__(parent, fg_color="transparent", **pack_kwargs)
        self._config_data = config_data
        self._get_settings = get_settings
        self._apply_settings = apply_settings
        self._flush_config = flush_config
        self._log = log
        self._add_tooltip = add_tooltip
        self._suppress_select = False

        self.profile_var = tk.StringVar(value=self._config_data["active_profile"])
        self._build()
        self.update_state()

    def _build(self):
        card = make_card(self, padx=18, pady=(0, 8))
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=8)

        lbl = ctk.CTkLabel(
            row,
            text="Profile:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#d0d7e2",
        )
        lbl.pack(side="left", padx=(0, 8))

        self.menu = ctk.CTkOptionMenu(
            row,
            values=list(self._config_data["profiles"].keys()),
            variable=self.profile_var,
            width=130,
            height=28,
            fg_color="#252c36",
            button_color="#323b48",
            button_hover_color="#3e4959",
            command=self._on_select,
        )
        self.menu.pack(side="left", padx=(0, 8))

        self.state_label = ctk.CTkLabel(
            row, text="", width=74, anchor="w", font=ctk.CTkFont(size=11), text_color="#81c995"
        )
        self.state_label.pack(side="left", padx=(0, 6))

        save_btn = ctk.CTkButton(row, text="Save", width=52, command=self._save, **SMALL_BTN_STYLE)
        save_btn.pack(side="left", padx=(0, 4))

        new_btn = ctk.CTkButton(row, text="New", width=48, command=self._save_new, **SMALL_BTN_STYLE)
        new_btn.pack(side="left", padx=(0, 4))

        dup_btn = ctk.CTkButton(
            row, text="Duplicate", width=68, command=self._duplicate, **SMALL_BTN_STYLE
        )
        dup_btn.pack(side="left", padx=(0, 4))

        ren_btn = ctk.CTkButton(
            row, text="Rename", width=60, command=self._rename, **SMALL_BTN_STYLE
        )
        ren_btn.pack(side="left", padx=(0, 4))

        del_btn = ctk.CTkButton(
            row,
            text="Delete",
            width=56,
            height=28,
            font=ctk.CTkFont(size=11),
            fg_color="#4a2329",
            hover_color="#662e37",
            command=self._delete,
        )
        del_btn.pack(side="left")

        self.autosave_label = ctk.CTkLabel(
            row, text="Auto-save on", font=ctk.CTkFont(size=11), text_color="#8e99a8"
        )
        self.autosave_label.pack(side="right")

        self._add_tooltip([lbl, self.menu], "Switch saved profiles. Changes auto-save to config.json.")
        self._add_tooltip(self.state_label, "Whether current settings match the saved profile.")
        self._add_tooltip(save_btn, "Overwrite selected profile.")
        self._add_tooltip(new_btn, "Save current settings as a new profile.")
        self._add_tooltip(dup_btn, "Duplicate current settings into a new profile.")
        self._add_tooltip(ren_btn, "Rename selected profile (Default cannot be renamed).")
        self._add_tooltip(del_btn, "Delete selected profile (Default is kept).")

    def set_silent_value(self, name: str):
        self._suppress_select = True
        try:
            self._refresh_menu(name)
        finally:
            self._suppress_select = False
        self.update_state()

    def _refresh_menu(self, selected: str | None = None):
        names = list(self._config_data["profiles"].keys())
        self.menu.configure(values=names)
        if selected and selected in names:
            self.profile_var.set(selected)

    def update_state(self):
        name = self.profile_var.get()
        saved = self._config_data["profiles"].get(name)
        if saved is None:
            self.state_label.configure(text="")
            return
        if normalize_settings(self._get_settings()) == normalize_settings(saved):
            self.state_label.configure(text="Saved", text_color="#81c995")
        else:
            self.state_label.configure(text="● Modified", text_color="#fdd663")

    def _ask_name(self, title: str, initial: str = "") -> str | None:
        raw = simpledialog.askstring(title, "Profile name:", initialvalue=initial, parent=self)
        if raw is None:
            return None
        clean = " ".join(raw.split())
        if not clean:
            return None
        if len(clean) > 40:
            messagebox.showwarning("Profile Name", "Name must be 40 characters or fewer.")
            return None
        return clean

    def _commit_profile(self, name: str, settings: dict, msg: str):
        self._config_data["profiles"][name] = settings
        self._config_data["active_profile"] = name
        self._config_data["last_settings"] = settings
        self._flush_config(False)
        self._refresh_menu(name)
        self.update_state()
        self._log(msg, "OK")

    def _on_select(self, name: str):
        if self._suppress_select:
            return
        cfg = self._config_data["profiles"].get(name)
        if not cfg:
            return
        self._config_data["active_profile"] = name
        self._apply_settings(cfg)
        self._flush_config(True)
        self.update_state()
        self._log(f"Loaded profile '{name}'.", "INFO")

    def _save(self):
        name = self.profile_var.get().strip() or "Default"
        self._commit_profile(name, self._get_settings(), f"Updated profile '{name}'.")

    def _save_new(self):
        clean = self._ask_name("New Profile")
        if not clean:
            return
        if clean in self._config_data["profiles"] and not messagebox.askyesno(
            "Overwrite Profile", f"'{clean}' already exists. Overwrite it?"
        ):
            return
        self._commit_profile(clean, self._get_settings(), f"Saved profile '{clean}'.")

    def _duplicate(self):
        src = self.profile_var.get().strip()
        base = f"{src} copy"
        cand, idx = base, 2
        while cand in self._config_data["profiles"]:
            cand, idx = f"{base} {idx}", idx + 1
        clean = self._ask_name("Duplicate Profile", cand)
        if not clean:
            return
        if clean in self._config_data["profiles"]:
            messagebox.showinfo("Duplicate Profile", f"'{clean}' already exists.")
            return
        self._commit_profile(clean, self._get_settings(), f"Duplicated '{src}' as '{clean}'.")

    def _rename(self):
        old = self.profile_var.get().strip()
        if old == "Default":
            messagebox.showinfo("Default Profile", "'Default' cannot be renamed.")
            return
        if old not in self._config_data["profiles"]:
            return
        clean = self._ask_name("Rename Profile", old)
        if not clean or clean == old:
            return
        if clean in self._config_data["profiles"]:
            messagebox.showinfo("Rename Profile", f"'{clean}' already exists.")
            return
        profiles = self._config_data["profiles"]
        self._config_data["profiles"] = {(clean if k == old else k): v for k, v in profiles.items()}
        self._config_data["active_profile"] = clean
        self._flush_config(False)
        self._refresh_menu(clean)
        self.update_state()
        self._log(f"Renamed profile '{old}' to '{clean}'.", "OK")

    def _delete(self):
        name = self.profile_var.get().strip()
        if name == "Default":
            messagebox.showinfo("Default Profile", "'Default' cannot be deleted.")
            return
        if name not in self._config_data["profiles"]:
            return
        if not messagebox.askyesno("Delete Profile", f"Delete '{name}'?"):
            return
        del self._config_data["profiles"][name]
        self._config_data["active_profile"] = "Default"
        self._flush_config(False)
        self._refresh_menu("Default")
        self._on_select("Default")
        self._log(f"Deleted profile '{name}'.", "WARN")