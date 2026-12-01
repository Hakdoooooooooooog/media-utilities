from __future__ import annotations

import threading
from collections import OrderedDict

import pytest
from PIL import Image

from builders.bg_remove.remover import (
    _MODEL_SPECS,
    MAX_MATTING_PIXELS,
    MAX_SESSION_CACHE,
    _bounded_ichol,
    _cache_put,
    _compute_bg_runtime_profile,
    _predict_cutout_alpha_matting,
    _predict_cutout_fast,
    _save_image_for_ext,
    get_available_memory_mb,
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
    seen_sizes: list[tuple[int, int]] = []

    monkeypatch.setattr(
        "builders.bg_remove.remover._predict_mask_from_oriented",
        lambda oriented, *_a, **_kw: Image.new("L", oriented.size, 200),
    )

    def _fake_matting(work_rgba, _work_mask, _erode_size, _profile=None):
        seen_sizes.append(work_rgba.size)
        return Image.new("RGBA", work_rgba.size, (10, 20, 30, 180))

    monkeypatch.setattr("builders.bg_remove.remover.get_available_memory_mb", lambda: 3072)
    monkeypatch.setattr("builders.bg_remove.remover._run_pymatting_alpha", _fake_matting)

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


def test_alpha_matting_memory_error_falls_back_without_re_running_onnx(monkeypatch) -> None:
    mask_calls = 0

    def _fake_mask(oriented, *_a, **_kw):
        nonlocal mask_calls
        mask_calls += 1
        return Image.new("L", oriented.size, 222)

    def _oom_matting(_work_rgba, _work_mask, _erode_size, _profile=None):
        raise MemoryError("Unable to allocate array")

    monkeypatch.setattr("builders.bg_remove.remover._predict_mask_from_oriented", _fake_mask)
    monkeypatch.setattr("builders.bg_remove.remover._run_pymatting_alpha", _oom_matting)

    src = Image.new("RGB", (64, 64), (10, 20, 30))
    try:
        cutout = _predict_cutout_alpha_matting(src, "birefnet-general-lite")
        try:
            assert mask_calls == 1
            assert cutout.size == (64, 64)
            assert cutout.mode == "RGBA"
            assert cutout.getpixel((0, 0))[3] == 222
        finally:
            cutout.close()
    finally:
        src.close()


def test_bounded_ichol_caps_max_nnz_and_falls_back_to_jacobi(monkeypatch) -> None:
    import types

    recorded_nnz: list[int] = []

    class _FakeMatrix:
        nnz = 100

    def _fake_ichol(_matrix, *, max_nnz: int):
        recorded_nnz.append(max_nnz)
        raise MemoryError("simulated OOM")

    sentinel = object()
    monkeypatch.setitem(
        __import__("sys").modules,
        "pymatting.preconditioner.ichol",
        types.SimpleNamespace(ichol=_fake_ichol),
    )
    monkeypatch.setitem(
        __import__("sys").modules,
        "pymatting.preconditioner.jacobi",
        types.SimpleNamespace(jacobi=lambda _m: sentinel),
    )

    result = _bounded_ichol(_FakeMatrix())
    assert recorded_nnz == [500_000]
    assert recorded_nnz[0] <= 20_000_000
    assert result is sentinel


def test_get_available_memory_mb_returns_positive_or_none() -> None:
    avail = get_available_memory_mb()
    assert avail is None or (isinstance(avail, int) and avail > 0)


def test_compute_bg_runtime_profile_scales_with_ram_and_cpu(monkeypatch) -> None:
    high = _compute_bg_runtime_profile(avail_mb=8192, cpu_count=16)
    normal = _compute_bg_runtime_profile(avail_mb=3072, cpu_count=8)
    tight = _compute_bg_runtime_profile(avail_mb=1536, cpu_count=8)
    critical = _compute_bg_runtime_profile(avail_mb=512, cpu_count=8)

    monkeypatch.setattr("builders.bg_remove.remover.get_available_memory_mb", lambda: None)
    unknown = _compute_bg_runtime_profile(avail_mb=None, cpu_count=8)

    assert high.matting_pixel_budget > normal.matting_pixel_budget > tight.matting_pixel_budget > critical.matting_pixel_budget
    assert high.ort_threads == 8
    assert normal.ort_threads == 4
    assert tight.ort_threads == 2
    assert critical.ort_threads == 1
    assert critical.allow_ichol is False
    assert high.allow_ichol is True
    assert unknown.matting_pixel_budget == MAX_MATTING_PIXELS
    assert unknown.ort_threads == 4


def test_bounded_ichol_skips_ichol_when_disabled(monkeypatch) -> None:
    import types

    class _FakeMatrix:
        nnz = 100

    def _unexpected_ichol(*_a, **_kw):
        raise AssertionError("ichol should be skipped when allow_ichol=False")

    sentinel = object()
    monkeypatch.setitem(
        __import__("sys").modules,
        "pymatting.preconditioner.ichol",
        types.SimpleNamespace(ichol=_unexpected_ichol),
    )
    monkeypatch.setitem(
        __import__("sys").modules,
        "pymatting.preconditioner.jacobi",
        types.SimpleNamespace(jacobi=lambda _m: sentinel),
    )

    assert _bounded_ichol(_FakeMatrix(), max_nnz_cap=1_000_000, allow_ichol=False) is sentinel
