import customtkinter as ctk

DEFAULT_ACCENT = "#1f6aa5"
DEFAULT_ACCENT_HOVER = "#144870"
DEFAULT_BORDER = "#2b313a"

DONE_COLOR = "#1e7e46"
DONE_HOVER = "#165e34"
DONE_TEXT = "#81c995"

ERR_COLOR = "#9e2a2b"
ERR_TEXT = "#f28b82"

FONT_TITLE = ("Segoe UI", 20, "bold")
FONT_SUBTITLE = ("Segoe UI", 12)
FONT_SECTION = ("Segoe UI", 12, "bold")
FONT_LABEL = ("Segoe UI", 12)
FONT_SMALL = ("Segoe UI", 11)
FONT_SMALL_BOLD = ("Segoe UI", 11, "bold")
FONT_MICRO = ("Segoe UI", 10)
FONT_MONO = ("Consolas", 11)
FONT_MONO_SMALL = ("Consolas", 10)

MENU_STYLE: dict = {
    "fg_color": "#252c36",
    "button_color": "#323b48",
    "button_hover_color": "#3e4959",
    "height": 30,
}

SMALL_BTN_STYLE: dict = {
    "height": 28,
    "font": FONT_SMALL,
    "fg_color": "#2a313c",
    "hover_color": "#363f4d",
}


def make_card(parent, **pack_kwargs) -> ctk.CTkFrame:
    frame = ctk.CTkFrame(
        parent,
        fg_color="#1b1f24",
        border_width=1,
        border_color=DEFAULT_BORDER,
        corner_radius=10,
    )
    frame.pack(fill="x", **pack_kwargs)
    return frame