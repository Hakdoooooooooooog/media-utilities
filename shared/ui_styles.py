from __future__ import annotations

from types import MappingProxyType

import customtkinter as ctk

# Surface & border palette (deep slate, WCAG AA contrast)
APP_BG = "#0f1216"
SURFACE_BG = "#161b22"
SURFACE_ALT = "#1c222b"
INPUT_BG = "#0d1117"
BORDER_SUBTLE = "#262d37"
BORDER_STRONG = "#343e4c"
DROP_HIGHLIGHT = "#3b82f6"

TEXT_PRIMARY = "#eef2f7"
TEXT_SECONDARY = "#9aa6b8"
TEXT_MUTED = "#8b97a8"

DEFAULT_ACCENT = "#2563eb"
DEFAULT_ACCENT_HOVER = "#1d4ed8"
DEFAULT_BORDER = BORDER_SUBTLE
ACCENT_TEXT = "#60a5fa"
INFO_TEXT = "#93c5fd"
WARN_TEXT = "#fbbf24"
BTN_HOVER = "#28313e"

DONE_COLOR = "#1f883d"
DONE_HOVER = "#1a7232"
DONE_TEXT = "#56d364"

ERR_COLOR = "#b91c1c"
ERR_TEXT = "#f87171"
DANGER_BG = "#3b1d22"
DANGER_HOVER = "#58262e"
DANGER_TEXT = "#fca5a5"

FONT_TITLE = ("Segoe UI", 18, "bold")
FONT_SUBTITLE = ("Segoe UI", 11)
FONT_SECTION = ("Segoe UI", 12, "bold")
FONT_LABEL = ("Segoe UI", 12)
FONT_SMALL = ("Segoe UI", 11)
FONT_SMALL_BOLD = ("Segoe UI", 11, "bold")
FONT_MICRO = ("Segoe UI", 10)
FONT_MICRO_BOLD = ("Segoe UI", 10, "bold")
FONT_MONO = ("Consolas", 11)
FONT_MONO_SMALL = ("Consolas", 10)

MENU_STYLE: MappingProxyType[str, object] = MappingProxyType(
    {
        "fg_color": SURFACE_ALT,
        "button_color": "#27303d",
        "button_hover_color": "#333f50",
        "text_color": TEXT_PRIMARY,
        "height": 30,
        "corner_radius": 7,
    }
)

SMALL_BTN_STYLE: MappingProxyType[str, object] = MappingProxyType(
    {
        "height": 28,
        "font": FONT_SMALL,
        "fg_color": SURFACE_ALT,
        "hover_color": BTN_HOVER,
        "border_width": 1,
        "border_color": BORDER_SUBTLE,
        "text_color": TEXT_PRIMARY,
        "corner_radius": 7,
    }
)

GHOST_BTN_STYLE: MappingProxyType[str, object] = MappingProxyType(
    {
        "height": 26,
        "font": FONT_MICRO,
        "fg_color": "transparent",
        "hover_color": SURFACE_ALT,
        "text_color": TEXT_SECONDARY,
        "corner_radius": 6,
    }
)

ENTRY_STYLE: MappingProxyType[str, object] = MappingProxyType(
    {
        "height": 32,
        "fg_color": INPUT_BG,
        "border_color": BORDER_STRONG,
        "border_width": 1,
        "text_color": TEXT_PRIMARY,
        "placeholder_text_color": TEXT_MUTED,
        "corner_radius": 7,
    }
)


def make_card(parent, pack: bool = True, **pack_kwargs) -> ctk.CTkFrame:
    frame = ctk.CTkFrame(
        parent,
        fg_color=SURFACE_BG,
        border_width=1,
        border_color=BORDER_SUBTLE,
        corner_radius=10,
    )
    if pack:
        frame.pack(fill="x", **pack_kwargs)
    return frame
