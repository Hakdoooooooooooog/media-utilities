from __future__ import annotations

import threading
from collections import OrderedDict

import pytest
from PIL import Image

from builders.bg_remove.remover import (
    _MODEL_SPECS,
    MAX_MATTING_PIXELS,
    MAX_SESSION_CACHE,
    _cache_put,
    _predict_cutout_alpha_matting,
    _predict_cutout_fast,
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


def test_predict_cutout_fast_applies_sigmoid_when_configured(monkeypatch) -> None:
    import numpy as np

    class _FakeInput:
        name = "input_image"

    class _FakeSession:
        @staticmethod
        def get_inputs():
            return [_FakeInput()]

        @staticmethod
        def run(_outputs, _feed):
            # Half negative logits (background) and half positive logits (foreground)
            logits = np.full((1, 1, 8, 8), -8.0, dtype=np.float32)
            logits[:, :, :, 4:] = 8.0
            return [logits]

    assert "birefnet-general-lite" in BG_MODELS
    assert _MODEL_SPECS["birefnet-general-lite"].get("apply_sigmoid") is True
    monkeypatch.setattr(
        "builders.bg_remove.remover._get_ort_session",
        lambda _model, _cb=None, cancel_event=None: _FakeSession(),
    )

    src = Image.new("RGB", (8, 8), (200, 150, 100))
    try:
        cutout = _predict_cutout_fast(src, "birefnet-general-lite")
        try:
            alpha = cutout.getchannel("A")
            assert alpha.getpixel((0, 0)) < 10
            assert alpha.getpixel((7, 0)) > 245
        finally:
            cutout.close()
    finally:
        src.close()


def test_alpha_matting_downscales_oversized_image_and_preserves_full_res(monkeypatch) -> None:
    import types

    seen_sizes: list[tuple[int, int]] = []

    def _fake_remove(img, **_kwargs):
        seen_sizes.append(img.size)
        out = Image.new("RGBA", img.size, (10, 20, 30, 180))
        return out

    fake_rembg = types.SimpleNamespace(
        new_session=lambda _model: object(),
        remove=_fake_remove,
    )
    monkeypatch.setitem(__import__("sys").modules, "rembg", fake_rembg)
    monkeypatch.setattr("builders.bg_remove.remover._resolve_model_path", lambda *_a, **_kw: "fake.onnx")
    monkeypatch.setattr("builders.bg_remove.remover._REMBG_SESSION_CACHE", OrderedDict())

    src = Image.new("RGB", (3000, 3000), (120, 140, 160))
    try:
        cutout = _predict_cutout_alpha_matting(src, "birefnet-general-lite")
        try:
            assert len(seen_sizes) == 1
            w, h = seen_sizes[0]
            assert w * h <= MAX_MATTING_PIXELS
            assert cutout.size == (3000, 3000)
            assert cutout.mode == "RGBA"
        finally:
            cutout.close()
    finally:
        src.close()


def test_alpha_matting_memory_error_falls_back_cleanly(monkeypatch) -> None:
    import types

    def _oom_remove(_img, **_kwargs):
        raise MemoryError("Unable to allocate 1.52 GiB")

    fake_rembg = types.SimpleNamespace(
        new_session=lambda _model: object(),
        remove=_oom_remove,
    )
    monkeypatch.setitem(__import__("sys").modules, "rembg", fake_rembg)
    monkeypatch.setattr("builders.bg_remove.remover._resolve_model_path", lambda *_a, **_kw: "fake.onnx")
    monkeypatch.setattr("builders.bg_remove.remover._REMBG_SESSION_CACHE", OrderedDict())
    monkeypatch.setattr(
        "builders.bg_remove.remover._predict_cutout_fast",
        lambda src, *_a, **_kw: Image.new("RGBA", src.size, (1, 2, 3, 255)),
    )

    src = Image.new("RGB", (64, 64), (10, 20, 30))
    try:
        cutout = _predict_cutout_alpha_matting(src, "u2netp")
        try:
            assert cutout.size == (64, 64)
            assert cutout.mode == "RGBA"
        finally:
            cutout.close()
    finally:
        src.close()
