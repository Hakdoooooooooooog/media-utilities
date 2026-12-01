import json
import os
import sys

from builders.compress_video.compress import NVENC_PRESET_MAP, OUTPUT_FORMATS, UTILIZATION_MODES

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
TOOLS_DIR = os.path.join(BASE_DIR, "tools")
FFMPEG_DIR = os.path.join(TOOLS_DIR, "ffmpeg")

VALID_PDF_MODES = (
    "Merge PDFs",
    "Split / Extract Pages",
    "Images to PDF",
    "PDF to DOCX",
    "DOCX to PDF",
)

VALID_MAX_FPS = ("Auto (cap 60)", "Original", "60", "30", "24")
VALID_AUDIO_BITRATES = ("Auto", "192k", "128k", "96k", "64k", "48k", "Mute")

DEFAULT_SETTINGS: dict = {
    "tool": "Compress Video",
    "target_mb": "85",
    "output_format": "MP4",
    "preset": "medium",
    "max_height": "Auto",
    "max_fps": "Auto (cap 60)",
    "audio_bitrate": "Auto",
    "threads": "Auto",
    "utilization": "Balanced",
    "use_gpu": False,
    "use_hevc": False,
    "auto_scale": True,
    "force": False,
    "output_dir": os.path.join(BASE_DIR, "compressed"),
    "bg_model": "u2netp",
    "bg_alpha_matting": False,
    "bg_color": "Transparent",
    "bg_force": False,
    "bg_output_dir": os.path.join(BASE_DIR, "bg_removed"),
    "pdf_mode": "Merge PDFs",
    "pdf_page_ranges": "1-3",
    "pdf_force": False,
    "pdf_output_dir": os.path.join(BASE_DIR, "pdf_out"),
}


def normalize_settings(raw: dict | None) -> dict:
    merged = dict(DEFAULT_SETTINGS)
    if isinstance(raw, dict):
        for k in DEFAULT_SETTINGS:
            if k in raw:
                merged[k] = raw[k]

    merged["tool"] = (
        str(merged["tool"])
        if str(merged["tool"]) in ("Compress Video", "Remove BG", "PDF Tools")
        else "Compress Video"
    )
    merged["target_mb"] = str(merged["target_mb"])
    fmt_up = str(merged["output_format"] or "MP4").strip().upper()
    merged["output_format"] = fmt_up if fmt_up.lower() in OUTPUT_FORMATS else "MP4"
    merged["preset"] = (
        str(merged["preset"]) if str(merged["preset"]) in NVENC_PRESET_MAP else "medium"
    )
    merged["max_height"] = str(merged["max_height"])
    merged["max_fps"] = (
        str(merged["max_fps"]) if str(merged["max_fps"]) in VALID_MAX_FPS else "Auto (cap 60)"
    )
    merged["audio_bitrate"] = (
        str(merged["audio_bitrate"])
        if str(merged["audio_bitrate"]) in VALID_AUDIO_BITRATES
        else "Auto"
    )
    merged["threads"] = str(merged["threads"])
    merged["utilization"] = (
        str(merged["utilization"])
        if str(merged["utilization"]) in UTILIZATION_MODES
        else "Balanced"
    )
    merged["use_gpu"] = bool(merged["use_gpu"])
    merged["use_hevc"] = bool(merged["use_hevc"])
    merged["auto_scale"] = bool(merged["auto_scale"])
    merged["force"] = bool(merged["force"])
    merged["output_dir"] = str(merged["output_dir"] or DEFAULT_SETTINGS["output_dir"])

    merged["bg_model"] = str(merged["bg_model"] or "u2netp")
    merged["bg_alpha_matting"] = bool(merged["bg_alpha_matting"])
    merged["bg_color"] = str(merged["bg_color"] or "Transparent")
    merged["bg_force"] = bool(merged["bg_force"])
    merged["bg_output_dir"] = str(merged["bg_output_dir"] or DEFAULT_SETTINGS["bg_output_dir"])

    merged["pdf_mode"] = (
        str(merged["pdf_mode"])
        if str(merged["pdf_mode"]) in VALID_PDF_MODES
        else "Merge PDFs"
    )
    merged["pdf_page_ranges"] = str(merged["pdf_page_ranges"] or "1-3")
    merged["pdf_force"] = bool(merged["pdf_force"])
    merged["pdf_output_dir"] = str(merged["pdf_output_dir"] or DEFAULT_SETTINGS["pdf_output_dir"])
    return merged


def load_config_store() -> dict:
    store = {
        "active_profile": "Default",
        "profiles": {"Default": dict(DEFAULT_SETTINGS)},
        "last_settings": dict(DEFAULT_SETTINGS),
    }
    if not os.path.isfile(CONFIG_FILE):
        return store

    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            raw_profiles = loaded.get("profiles")
            if isinstance(raw_profiles, dict) and raw_profiles:
                store["profiles"] = {
                    str(name): normalize_settings(cfg)
                    for name, cfg in raw_profiles.items()
                    if str(name).strip()
                }
            if "Default" not in store["profiles"]:
                store["profiles"]["Default"] = dict(DEFAULT_SETTINGS)

            active = str(loaded.get("active_profile", "Default"))
            store["active_profile"] = active if active in store["profiles"] else "Default"
            store["last_settings"] = normalize_settings(
                loaded.get("last_settings", store["profiles"][store["active_profile"]])
            )
    except Exception:
        pass

    return store


def save_config_store(config_data: dict):
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config_data, f, indent=2)
