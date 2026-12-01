from __future__ import annotations

import threading
from collections import OrderedDict

import pytest
from PIL import Image

from builders.bg_remove.remover import (
    _MODEL_SPECS,
    MAX_SESSION_CACHE,
    _cache_put,
    _save_image_for_ext,
    remove_image_background,
)
from shared.constants import BG_MODELS
from shared.job_runner import JobCancelledError


def test_model_specs_have_valid_pinned_digests() -> None:
    for model in BG_MODELS:
        spec = _MODEL_SPECS[model]
        assert len(spec["sha256"]) == 64
        assert len(spec["md5"]) == 32


def test_lru_cache_put_evicts_oldest() -> None:
    cache: OrderedDict[str, int] = OrderedDict()
    for i in range(MAX_SESSION_CACHE + 2):
        _cache_put(cache, f"m{i}", i)
    assert len(cache) == MAX_SESSION_CACHE
    assert "m0" not in cache


def test_save_image_for_ext_supports_webp_and_jpeg(tmp_path) -> None:
    im = Image.new("RGBA", (16, 16), (10, 20, 30, 128))
    try:
        webp_path = tmp_path / "out.webp"
        _save_image_for_ext(im, str(webp_path), ".webp")
        with Image.open(webp_path) as check:
            assert check.format == "WEBP"

        jpg_path = tmp_path / "out.jpg"
        _save_image_for_ext(im, str(jpg_path), ".jpg")
        with Image.open(jpg_path) as check:
            assert check.format == "JPEG"
    finally:
        im.close()


def test_remover_respects_cancel_event(tmp_path) -> None:
    src = tmp_path / "in.png"
    Image.new("RGB", (16, 16), (0, 0, 0)).save(src)
    ev = threading.Event()
    ev.set()
    with pytest.raises(JobCancelledError):
        remove_image_background(str(src), output_dir=str(tmp_path), cancel_event=ev)
