from __future__ import annotations

import tkinter as tk
from collections.abc import Callable

import customtkinter as ctk

from shared.config_store import MAX_PROFILE_NAME_LEN, normalize_settings
from shared.dialogs import ask_confirm, ask_text, show_info
from shared.ui_styles import (
    BORDER_SUBTLE,
    DANGER_BG,
    DONE_TEXT,
    FONT_MICRO,
    FONT_SMALL,
    FONT_SMALL_BOLD,
    GHOST_BTN_STYLE,
    SURFACE_ALT,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    WARN_TEXT,
)


class ProfileBar(ctk.CTkFrame):
    """Low-profile inline toolbar for switching and managing saved presets."""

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
        self._locked = False

        self.profile_var = tk.StringVar(value=self._config_data["active_profile"])
        self._build()
        self.update_state()

    def _build(self) -> None:
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x")

        lbl = ctk.CTkLabel(row, text="Preset", font=FONT_SMALL_BOLD, text_color=TEXT_SECONDARY)
        lbl.pack(side="left", padx=(0, 8))

        self.menu = ctk.CTkOptionMenu(
            row,
            values=list(self._config_data["profiles"].keys()),
            variable=self.profile_var,
            width=142,
            height=26,
            font=FONT_SMALL,
            fg_color=SURFACE_ALT,
            button_color="#27303d",
            button_hover_color="#333f50",
            text_color=TEXT_PRIMARY,
            corner_radius=6,
            command=self._on_select,
        )
        self.menu.pack(side="left", padx=(0, 8))

        self.state_label = ctk.CTkLabel(
            row, text="", width=72, anchor="w", font=FONT_MICRO, text_color=DONE_TEXT
        )
        self.state_label.pack(side="left", padx=(0, 4))

        sep = ctk.CTkFrame(row, width=1, height=16, fg_color=BORDER_SUBTLE)
        sep.pack(side="left", padx=(2, 6))

        self.save_btn = ctk.CTkButton(row, text="Save", width=44, command=self._save, **GHOST_BTN_STYLE)
        self.save_btn.pack(side="left", padx=(0, 2))

        self.revert_btn = ctk.CTkButton(
            row, text="Revert", width=48, command=self._revert, **GHOST_BTN_STYLE
        )
        self.revert_btn.pack(side="left", padx=(0, 2))

        self.new_btn = ctk.CTkButton(row, text="New", width=42, command=self._save_new, **GHOST_BTN_STYLE)
        self.new_btn.pack(side="left", padx=(0, 2))

        self.dup_btn = ctk.CTkButton(
            row, text="Duplicate", width=62, command=self._duplicate, **GHOST_BTN_STYLE
        )
        self.dup_btn.pack(side="left", padx=(0, 2))

        self.ren_btn = ctk.CTkButton(row, text="Rename", width=56, command=self._rename, **GHOST_BTN_STYLE)
        self.ren_btn.pack(side="left", padx=(0, 2))

        self.del_btn = ctk.CTkButton(
            row,
            text="Delete",
            width=50,
            height=26,
            font=FONT_MICRO,
            fg_color="transparent",
            hover_color=DANGER_BG,
            text_color="#f87171",
            corner_radius=6,
            command=self._delete,
        )
        self.del_btn.pack(side="left")

        self.autosave_label = ctk.CTkLabel(
            row, text="Auto-save", font=FONT_MICRO, text_color=TEXT_MUTED
        )
        self.autosave_label.pack(side="right")

        self._add_tooltip([lbl, self.menu], "Switch saved profiles. Changes auto-save to config.json.")
        self._add_tooltip(self.state_label, "Whether current settings match the saved profile.")
        self._add_tooltip(self.save_btn, "Overwrite selected profile.")
        self._add_tooltip(self.revert_btn, "Discard unsaved edits and restore selected profile.")
        self._add_tooltip(self.new_btn, "Save current settings as a new profile.")
        self._add_tooltip(self.dup_btn, "Duplicate current settings into a new profile.")
        self._add_tooltip(self.ren_btn, "Rename selected profile (Default cannot be renamed).")
        self._add_tooltip(self.del_btn, "Delete selected profile (Default is kept).")

    def set_enabled(self, enabled: bool) -> None:
        self._locked = not enabled
        state = "normal" if enabled else "disabled"
        for btn in (self.menu, self.save_btn, self.new_btn, self.dup_btn):
            btn.configure(state=state)
        self.update_state()

    def set_silent_value(self, name: str) -> None:
        self._suppress_select = True
        try:
            self._refresh_menu(name)
        finally:
            self._suppress_select = False
        self.update_state()

    def _refresh_menu(self, selected: str | None = None) -> None:
        names = list(self._config_data["profiles"].keys())
        self.menu.configure(values=names)
        if selected and selected in names:
            self.profile_var.set(selected)

    def update_state(self) -> None:
        name = self.profile_var.get()
        is_default = name == "Default"
        if self._locked:
            self.ren_btn.configure(state="disabled")
            self.del_btn.configure(state="disabled")
            self.revert_btn.configure(state="disabled")
        else:
            self.ren_btn.configure(state="disabled" if is_default else "normal")
            self.del_btn.configure(state="disabled" if is_default else "normal")

        saved = self._config_data["profiles"].get(name)
        if saved is None:
            self.state_label.configure(text="")
            self.revert_btn.configure(state="disabled")
            return

        is_clean = normalize_settings(self._get_settings()) == normalize_settings(saved)
        if is_clean:
            self.state_label.configure(text="Saved", text_color=DONE_TEXT)
            self.revert_btn.configure(state="disabled")
        else:
            self.state_label.configure(text="● Modified", text_color=WARN_TEXT)
            if not self._locked:
                self.revert_btn.configure(state="normal")

    def _ask_name(self, title: str, initial: str = "") -> str | None:
        return ask_text(
            self.winfo_toplevel(),
            title,
            "Profile name:",
            initial=initial,
            max_len=MAX_PROFILE_NAME_LEN,
        )

    def _commit_profile(self, name: str, settings: dict, msg: str) -> None:
        norm_copy = dict(normalize_settings(settings))
        self._config_data["profiles"][name] = dict(norm_copy)
        self._config_data["active_profile"] = name
        self._config_data["last_settings"] = dict(norm_copy)
        self._flush_config(False)
        self._refresh_menu(name)
        self.update_state()
        self._log(msg, "OK")

    def _on_select(self, name: str) -> None:
        if self._suppress_select:
            return
        cfg = self._config_data["profiles"].get(name)
        if not cfg:
            return
        self._config_data["active_profile"] = name
        self._config_data["last_settings"] = dict(normalize_settings(cfg))
        self._apply_settings(cfg)
        self._flush_config(True)
        self.update_state()
        self._log(f"Loaded profile '{name}'.", "INFO")

    def _save(self) -> None:
        name = self.profile_var.get().strip() or "Default"
        self._commit_profile(name, self._get_settings(), f"Updated profile '{name}'.")

    def _revert(self) -> None:
        name = self.profile_var.get().strip() or "Default"
        saved = self._config_data["profiles"].get(name)
        if not saved:
            return
        self._config_data["last_settings"] = dict(normalize_settings(saved))
        self._apply_settings(saved)
        self._flush_config(True)
        self.update_state()
        self._log(f"Reverted unsaved changes to '{name}'.", "INFO")

    def _save_new(self) -> None:
        clean = self._ask_name("New Profile")
        if not clean:
            return
        if clean in self._config_data["profiles"] and not ask_confirm(
            self.winfo_toplevel(),
            "Overwrite Profile",
            f"'{clean}' already exists. Overwrite it?",
            confirm_label="Overwrite",
            destructive=True,
        ):
            return
        self._commit_profile(clean, self._get_settings(), f"Saved profile '{clean}'.")

    def _duplicate(self) -> None:
        src = self.profile_var.get().strip()
        base = f"{src} copy"
        cand, idx = base, 2
        while cand in self._config_data["profiles"]:
            cand, idx = f"{base} {idx}", idx + 1
        clean = self._ask_name("Duplicate Profile", cand)
        if not clean:
            return
        if clean in self._config_data["profiles"]:
            show_info(self.winfo_toplevel(), "Duplicate Profile", f"'{clean}' already exists.")
            return
        self._commit_profile(clean, self._get_settings(), f"Duplicated '{src}' as '{clean}'.")

    def _rename(self) -> None:
        old = self.profile_var.get().strip()
        if old == "Default":
            show_info(self.winfo_toplevel(), "Default Profile", "'Default' cannot be renamed.")
            return
        if old not in self._config_data["profiles"]:
            return
        clean = self._ask_name("Rename Profile", old)
        if not clean or clean == old:
            return
        if clean in self._config_data["profiles"]:
            show_info(self.winfo_toplevel(), "Rename Profile", f"'{clean}' already exists.")
            return
        profiles = self._config_data["profiles"]
        self._config_data["profiles"] = {(clean if k == old else k): v for k, v in profiles.items()}
        self._config_data["active_profile"] = clean
        self._flush_config(False)
        self._refresh_menu(clean)
        self.update_state()
        self._log(f"Renamed profile '{old}' to '{clean}'.", "OK")

    def _delete(self) -> None:
        name = self.profile_var.get().strip()
        if name == "Default":
            show_info(self.winfo_toplevel(), "Default Profile", "'Default' cannot be deleted.")
            return
        if name not in self._config_data["profiles"]:
            return
        if not ask_confirm(
            self.winfo_toplevel(),
            "Delete Profile",
            f"Delete profile '{name}'?",
            confirm_label="Delete",
            destructive=True,
        ):
            return
        del self._config_data["profiles"][name]
        default_cfg = self._config_data["profiles"]["Default"]
        self._config_data["active_profile"] = "Default"
        self._config_data["last_settings"] = dict(normalize_settings(default_cfg))
        self._apply_settings(default_cfg)
        self._flush_config(False)
        self.set_silent_value("Default")
        self._log(f"Deleted profile '{name}'. Switched to 'Default'.", "WARN")
