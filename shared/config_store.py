from __future__ import annotations

import contextlib
import json
import math
import os
import shutil
import tempfile
from datetime import datetime

from shared.constants import (
    BG_BACKDROP_OPTIONS,
    BG_MODELS,
    EXTRACT_DPI_OPTIONS,
    EXTRACT_FORMATS,
    MAX_HEIGHT_OPTIONS,
    NVENC_PRESET_MAP,
    OUTPUT_FORMATS,
    PDF_MODES,
    UTILIZATION_MODES,
    VALID_AUDIO_BITRATES,
    VALID_MAX_FPS,
    ToolMode,
)
from shared.logging_setup import get_logger
from shared.paths import APP_PATHS
from shared.validators import clean_path

logger = get_logger(__name__)

BASE_DIR = APP_PATHS.install_dir
CONFIG_FILE = APP_PATHS.config_file
TOOLS_DIR = APP_PATHS.tools_dir
FFMPEG_DIR = APP_PATHS.ffmpeg_dir

VALID_PDF_MODES = tuple(PDF_MODES)
MAX_PROFILES = 100
MAX_PROFILE_NAME_LEN = 40

DEFAULT_SETTINGS: dict = {
    "tool": ToolMode.COMPRESS_VIDEO.value,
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
    "output_dir": APP_PATHS.default_compress_dir,
    "bg_model": "u2netp",
    "bg_alpha_matting": False,
    "bg_color": "Transparent",
    "bg_force": False,
    "bg_auto_copy": False,
    "bg_output_dir": APP_PATHS.default_bg_dir,
    "pdf_mode": "Merge PDFs",
    "pdf_page_ranges": "1-3",
    "pdf_extract_fmt": "PNG",
    "pdf_dpi": "200",
    "pdf_force": False,
    "pdf_output_dir": APP_PATHS.default_pdf_dir,
}


def _parse_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off", ""):
            return False
    return default


def _normalize_target_mb(value: object) -> str:
    try:
        num = float(str(value or "").strip())
        if math.isfinite(num) and 0.1 <= num <= 50_000.0:
            return str(value).strip()
    except (ValueError, TypeError):
        pass
    return str(DEFAULT_SETTINGS["target_mb"])


def _normalize_threads(value: object) -> str:
    raw = str(value or "Auto").strip()
    if raw == "Auto":
        return "Auto"
    if raw.isdigit() and 1 <= int(raw) <= 256:
        return raw
    return "Auto"


def _normalize_dir(value: object, fallback: str) -> str:
    cleaned = clean_path(str(value or ""))
    return cleaned or fallback


def normalize_settings(raw: dict | None) -> dict:
    merged = dict(DEFAULT_SETTINGS)
    if isinstance(raw, dict):
        for k in DEFAULT_SETTINGS:
            if k in raw:
                merged[k] = raw[k]

    valid_tools = {m.value for m in ToolMode}
    merged["tool"] = (
        str(merged["tool"]) if str(merged["tool"]) in valid_tools else ToolMode.COMPRESS_VIDEO.value
    )
    merged["target_mb"] = _normalize_target_mb(merged["target_mb"])
    fmt_up = str(merged["output_format"] or "MP4").strip().upper()
    merged["output_format"] = fmt_up if fmt_up.lower() in OUTPUT_FORMATS else "MP4"
    merged["preset"] = (
        str(merged["preset"]) if str(merged["preset"]) in NVENC_PRESET_MAP else "medium"
    )
    merged["max_height"] = (
        str(merged["max_height"]) if str(merged["max_height"]) in MAX_HEIGHT_OPTIONS else "Auto"
    )
    merged["max_fps"] = (
        str(merged["max_fps"]) if str(merged["max_fps"]) in VALID_MAX_FPS else "Auto (cap 60)"
    )
    merged["audio_bitrate"] = (
        str(merged["audio_bitrate"])
        if str(merged["audio_bitrate"]) in VALID_AUDIO_BITRATES
        else "Auto"
    )
    merged["threads"] = _normalize_threads(merged["threads"])
    merged["utilization"] = (
        str(merged["utilization"])
        if str(merged["utilization"]) in UTILIZATION_MODES
        else "Balanced"
    )
    merged["use_gpu"] = _parse_bool(merged["use_gpu"], False)
    merged["use_hevc"] = _parse_bool(merged["use_hevc"], False)
    merged["auto_scale"] = _parse_bool(merged["auto_scale"], True)
    merged["force"] = _parse_bool(merged["force"], False)
    merged["output_dir"] = _normalize_dir(merged["output_dir"], DEFAULT_SETTINGS["output_dir"])

    merged["bg_model"] = str(merged["bg_model"]) if str(merged["bg_model"]) in BG_MODELS else "u2netp"
    merged["bg_alpha_matting"] = _parse_bool(merged["bg_alpha_matting"], False)
    merged["bg_color"] = (
        str(merged["bg_color"]) if str(merged["bg_color"]) in BG_BACKDROP_OPTIONS else "Transparent"
    )
    merged["bg_force"] = _parse_bool(merged["bg_force"], False)
    merged["bg_auto_copy"] = _parse_bool(merged["bg_auto_copy"], False)
    merged["bg_output_dir"] = _normalize_dir(merged["bg_output_dir"], DEFAULT_SETTINGS["bg_output_dir"])

    merged["pdf_mode"] = (
        str(merged["pdf_mode"]) if str(merged["pdf_mode"]) in VALID_PDF_MODES else "Merge PDFs"
    )
    merged["pdf_page_ranges"] = clean_path(str(merged["pdf_page_ranges"] or "1-3"))[:200] or "1-3"
    merged["pdf_extract_fmt"] = (
        str(merged["pdf_extract_fmt"]) if str(merged["pdf_extract_fmt"]) in EXTRACT_FORMATS else "PNG"
    )
    merged["pdf_dpi"] = (
        str(merged["pdf_dpi"]) if str(merged["pdf_dpi"]) in EXTRACT_DPI_OPTIONS else "200"
    )
    merged["pdf_force"] = _parse_bool(merged["pdf_force"], False)
    merged["pdf_output_dir"] = _normalize_dir(merged["pdf_output_dir"], DEFAULT_SETTINGS["pdf_output_dir"])
    return merged


def _backup_corrupt_config(config_path: str) -> str | None:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = f"{config_path}.corrupt.{stamp}"
    try:
        shutil.copy2(config_path, backup_path)
        return backup_path
    except OSError:
        return None


def load_config_store_with_status(config_path: str = CONFIG_FILE) -> tuple[dict, str | None]:
    """Loads config store, backing up corrupt JSON files and returning (store, warning_notice)."""
    store = {
        "active_profile": "Default",
        "profiles": {"Default": dict(DEFAULT_SETTINGS)},
        "last_settings": dict(DEFAULT_SETTINGS),
    }
    if not os.path.isfile(config_path):
        return store, None

    notice: str | None = None
    try:
        with open(config_path, encoding="utf-8") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            raise ValueError("Top-level config JSON must be an object.")

        raw_profiles = loaded.get("profiles")
        if isinstance(raw_profiles, dict) and raw_profiles:
            sanitized_profiles: dict[str, dict] = {}
            for name, cfg in raw_profiles.items():
                clean_name = " ".join(str(name).split())[:MAX_PROFILE_NAME_LEN]
                if not clean_name:
                    continue
                sanitized_profiles[clean_name] = normalize_settings(cfg)
                if len(sanitized_profiles) >= MAX_PROFILES:
                    break
            if sanitized_profiles:
                store["profiles"] = sanitized_profiles

        if "Default" not in store["profiles"]:
            store["profiles"]["Default"] = dict(DEFAULT_SETTINGS)

        active = " ".join(str(loaded.get("active_profile", "Default")).split())
        store["active_profile"] = active if active in store["profiles"] else "Default"
        store["last_settings"] = normalize_settings(
            loaded.get("last_settings", store["profiles"][store["active_profile"]])
        )
    except Exception as exc:
        backup = _backup_corrupt_config(config_path)
        logger.warning("Failed to load config file '%s': %s (backup=%s)", config_path, exc, backup)
        notice = (
            f"Corrupt config.json was reset to defaults (backup saved as {os.path.basename(backup)})."
            if backup
            else "Corrupt config.json could not be read and was reset to defaults."
        )

    return store, notice


def load_config_store(config_path: str = CONFIG_FILE) -> dict:
    store, _ = load_config_store_with_status(config_path)
    return store


def save_config_store(config_data: dict, config_path: str = CONFIG_FILE) -> None:
    """Atomically persists config_data to config_path using write + fsync + os.replace."""
    abs_path = os.path.abspath(config_path)
    parent = os.path.dirname(abs_path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".config_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(config_data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, abs_path)
    except BaseException:
        if os.path.exists(tmp_path):
            with contextlib.suppress(OSError):
                os.remove(tmp_path)
        raise
