import customtkinter as ctk

# Surface & border palette (deep slate, high contrast, zero visual mud)
APP_BG = "#0f1216"
SURFACE_BG = "#161b22"
SURFACE_ALT = "#1c222b"
INPUT_BG = "#0d1117"
BORDER_SUBTLE = "#262d37"
BORDER_STRONG = "#343e4c"

TEXT_PRIMARY = "#eef2f7"
TEXT_SECONDARY = "#9aa6b8"
TEXT_MUTED = "#6d7888"

DEFAULT_ACCENT = "#2563eb"
DEFAULT_ACCENT_HOVER = "#1d4ed8"
DEFAULT_BORDER = BORDER_SUBTLE

DONE_COLOR = "#1f883d"
DONE_HOVER = "#1a7232"
DONE_TEXT = "#56d364"

ERR_COLOR = "#b91c1c"
ERR_TEXT = "#f87171"

FONT_TITLE = ("Segoe UI", 18, "bold")
FONT_SUBTITLE = ("Segoe UI", 11)
FONT_SECTION = ("Segoe UI", 12, "bold")
FONT_LABEL = ("Segoe UI", 12)
FONT_SMALL = ("Segoe UI", 11)
FONT_SMALL_BOLD = ("Segoe UI", 11, "bold")
FONT_MICRO = ("Segoe UI", 10)
FONT_MONO = ("Consolas", 11)
FONT_MONO_SMALL = ("Consolas", 10)

MENU_STYLE: dict = {
    "fg_color": SURFACE_ALT,
    "button_color": "#27303d",
    "button_hover_color": "#333f50",
    "text_color": TEXT_PRIMARY,
    "height": 30,
    "corner_radius": 7,
}

SMALL_BTN_STYLE: dict = {
    "height": 28,
    "font": FONT_SMALL,
    "fg_color": SURFACE_ALT,
    "hover_color": "#28313e",
    "border_width": 1,
    "border_color": BORDER_SUBTLE,
    "text_color": TEXT_PRIMARY,
    "corner_radius": 7,
}

GHOST_BTN_STYLE: dict = {
    "height": 26,
    "font": FONT_MICRO,
    "fg_color": "transparent",
    "hover_color": SURFACE_ALT,
    "text_color": TEXT_SECONDARY,
    "corner_radius": 6,
}

ENTRY_STYLE: dict = {
    "height": 32,
    "fg_color": INPUT_BG,
    "border_color": BORDER_STRONG,
    "border_width": 1,
    "text_color": TEXT_PRIMARY,
    "placeholder_text_color": TEXT_MUTED,
    "corner_radius": 7,
}


def make_card(parent, **pack_kwargs) -> ctk.CTkFrame:
    frame = ctk.CTkFrame(
        parent,
        fg_color=SURFACE_BG,
        border_width=1,
        border_color=BORDER_SUBTLE,
        corner_radius=10,
    )
    frame.pack(fill="x", **pack_kwargs)
    return frame
