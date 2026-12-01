from __future__ import annotations

import threading

import pytest

from builders.compress_video.compress import (
    _build_two_pass_args,
    _vp9_tile_args,
    choose_auto_audio_kbps,
    resolve_target_height,
    resolve_utilization,
    run_ffmpeg_with_progress,
)
from shared.job_runner import JobCancelledError


def test_build_two_pass_args_x265_has_no_drive_colon(tmp_path) -> None:
    p1, p2, muxer = _build_two_pass_args("mp4", use_hevc=True, work_dir=str(tmp_path))
    assert muxer == "mp4"
    assert p1 == ["-x265-params", "pass=1:stats=x265_2pass.log"]
    assert p2 == ["-x265-params", "pass=2:stats=x265_2pass.log"]


def test_resolve_target_height_and_audio_kbps() -> None:
    assert choose_auto_audio_kbps(400) == 128
    assert choose_auto_audio_kbps(200) == 96
    assert choose_auto_audio_kbps(120) == 64
    assert choose_auto_audio_kbps(80) == 48

    assert resolve_target_height(1080, 500, use_hevc=False, max_height=None, auto_scale=True) == 480
    assert resolve_target_height(1080, 5000, use_hevc=False, max_height=720, auto_scale=True) == 720
    with pytest.raises(ValueError):
        resolve_target_height(1080, 2000, use_hevc=False, max_height=100, auto_scale=False)


def test_resolve_utilization_and_vp9_tiles() -> None:
    threads_webm, _flags = resolve_utilization("Max Speed", explicit_threads=64, is_webm=True)
    assert threads_webm <= 16
    assert "-row-mt" in _vp9_tile_args(1080)


def test_run_ffmpeg_raises_cancelled_immediately(tmp_path) -> None:
    ev = threading.Event()
    ev.set()
    with pytest.raises(JobCancelledError):
        run_ffmpeg_with_progress(["ffmpeg"], 10.0, "test", str(tmp_path), cancel_event=ev)
