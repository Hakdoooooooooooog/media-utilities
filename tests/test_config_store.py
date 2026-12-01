from __future__ import annotations

import os

from shared.config_store import (
    DEFAULT_SETTINGS,
    load_config_store_with_status,
    normalize_settings,
    save_config_store,
)
from shared.paths import resolve_app_paths


def test_normalize_settings_parses_booleans_and_new_fields() -> None:
    norm = normalize_settings(
        {
            "use_gpu": "false",
            "use_hevc": "true",
            "bg_auto_copy": True,
            "pdf_extract_fmt": "JPG",
            "pdf_dpi": "300",
            "target_mb": "not-a-number",
            "threads": "99999",
            "bg_model": "unknown_model",
        }
    )
    assert norm["use_gpu"] is False
    assert norm["use_hevc"] is True
    assert norm["bg_auto_copy"] is True
    assert norm["pdf_extract_fmt"] == "JPG"
    assert norm["pdf_dpi"] == "300"
    assert norm["target_mb"] == DEFAULT_SETTINGS["target_mb"]
    assert norm["threads"] == "Auto"
    assert norm["bg_model"] == "u2netp"


def test_save_and_load_config_store_with_corrupt_backup(tmp_path) -> None:
    cfg_path = tmp_path / "config.json"
    data = {
        "active_profile": "Default",
        "profiles": {"Default": dict(DEFAULT_SETTINGS)},
        "last_settings": dict(DEFAULT_SETTINGS),
    }
    save_config_store(data, str(cfg_path))
    loaded, notice = load_config_store_with_status(str(cfg_path))
    assert notice is None
    assert loaded["active_profile"] == "Default"

    cfg_path.write_text("{corrupt json", encoding="utf-8")
    recovered, notice2 = load_config_store_with_status(str(cfg_path))
    assert notice2 is not None
    assert recovered["active_profile"] == "Default"
    assert list(tmp_path.glob("config.json.corrupt.*"))


def test_resolve_app_paths_portable_vs_readonly_fallback(monkeypatch, tmp_path) -> None:
    writable_paths = resolve_app_paths(str(tmp_path))
    assert writable_paths.is_portable is True
    assert writable_paths.data_dir == os.path.abspath(str(tmp_path))

    monkeypatch.setattr("shared.paths.is_dir_writable_probe", lambda _p: False)
    ro_paths = resolve_app_paths(str(tmp_path))
    assert ro_paths.is_portable is False
    assert ro_paths.data_dir != os.path.abspath(str(tmp_path))
    assert ro_paths.default_compress_dir.endswith("compressed")
