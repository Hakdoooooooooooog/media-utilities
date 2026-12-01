from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from tqdm import tqdm

from shared.constants import (
    AMF_QUALITY_MAP,
    NVENC_PRESET_MAP,
    OUTPUT_FORMATS,
    UTILIZATION_MODES,
    VP9_CPU_USED_MAP,
)
from shared.job_runner import JobCancelledError, ProcessRegistry
from shared.logging_setup import get_logger
from shared.paths import APP_PATHS
from shared.validators import sanitize_filename

logger = get_logger(__name__)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_BELOW_NORMAL_PRIORITY = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
_UNSET = object()

_GPU_ENCODER_CACHE: dict[tuple[str, bool], tuple[str, str] | None] = {}
_GPU_CACHE_LOCK = threading.Lock()


@dataclass(frozen=True)
class VideoInfo:
    duration: float
    has_audio: bool
    width: int
    height: int
    video_stream_index: int
    audio_stream_index: int | None
    fps: float | None
    sar_non_square: bool


@dataclass(frozen=True)
class _BitratePlan:
    effective_audio_kbps: int
    video_kbps: int
    strip_audio: bool
    audio_args: list[str]
    map_args: list[str]


def clear_encoder_cache() -> None:
    with _GPU_CACHE_LOCK:
        _GPU_ENCODER_CACHE.clear()


def normalize_output_format(fmt: str | None) -> str:
    cleaned = (fmt or "mp4").strip().lower().lstrip(".")
    if cleaned not in OUTPUT_FORMATS:
        raise ValueError(f"Unsupported output format '{fmt}'. Supported: {', '.join(OUTPUT_FORMATS)}.")
    return cleaned


def resolve_utilization(
    utilization: str,
    explicit_threads: int | None,
    is_webm: bool,
) -> tuple[int, int]:
    """Returns (effective_threads, creationflags) for the chosen CPU utilization strategy."""
    cpus = os.cpu_count() or 4
    mode = utilization if utilization in UTILIZATION_MODES else "Balanced"

    if explicit_threads is not None:
        eff_threads = max(1, min(explicit_threads, cpus))
    elif mode == "Max Speed":
        eff_threads = cpus
    elif mode == "Eco / Cool":
        eff_threads = max(2, cpus // 2)
    else:
        eff_threads = max(2, cpus - 2) if cpus > 4 else max(1, cpus - 1)

    if is_webm:
        eff_threads = min(eff_threads, 16)

    flags = _NO_WINDOW
    if mode in ("Balanced", "Eco / Cool"):
        flags |= _BELOW_NORMAL_PRIORITY
    return eff_threads, flags


def _vp9_tile_args(target_height: int) -> list[str]:
    """Chooses resolution-appropriate VP9 tile counts so row-mt scales across multi-core CPUs."""
    if target_height >= 1440:
        cols, rows = "3", "1"
    elif target_height >= 720:
        cols, rows = "2", "1"
    else:
        cols, rows = "1", "0"
    return ["-tile-columns", cols, "-tile-rows", rows, "-frame-parallel", "1", "-row-mt", "1"]


def _format_eta(seconds: float) -> str:
    secs = max(0, int(round(seconds)))
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {rem:02d}s"
    hrs, mins = divmod(mins, 60)
    return f"{hrs}h {mins:02d}m"


def find_binary(name: str) -> str:
    """Finds ffmpeg/ffprobe in local tools/ffmpeg/, PATH, or WinGet Links folder on Windows."""
    exe_name = f"{name}.exe" if os.name == "nt" else name
    for cand_dir in dict.fromkeys((APP_PATHS.ffmpeg_dir, os.path.join(APP_PATHS.install_dir, "tools", "ffmpeg"))):
        local_bin = os.path.join(cand_dir, exe_name)
        if os.path.isfile(local_bin):
            return local_bin

    path = shutil.which(name)
    if path:
        return path

    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        winget_bin = os.path.join(local_app_data, "Microsoft", "WinGet", "Links", f"{name}.exe")
        if os.path.isfile(winget_bin):
            return winget_bin

    raise OSError(
        f"'{name}' not found in local tools/ffmpeg, PATH, or WinGet Links folder."
    )


def test_encoder(ffmpeg_bin: str, codec: str, timeout: int = 10) -> bool:
    """Probes whether a specific FFmpeg video encoder works on the host."""
    try:
        res = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=256x256:d=0.1",
                "-frames:v",
                "1",
                "-pix_fmt",
                "yuv420p",
                "-c:v",
                codec,
                "-f",
                "null",
                "-",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
        return res.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def detect_gpu_encoder(ffmpeg_bin: str, use_hevc: bool) -> tuple[str, str] | None:
    """Tests available GPU encoders (NVIDIA, AMD, Intel) and caches the result per binary+codec."""
    cache_key = (os.path.normcase(os.path.abspath(ffmpeg_bin)), bool(use_hevc))
    with _GPU_CACHE_LOCK:
        if cache_key in _GPU_ENCODER_CACHE:
            return _GPU_ENCODER_CACHE[cache_key]

    prefix = "hevc" if use_hevc else "h264"
    candidates = [
        ("nvenc", f"{prefix}_nvenc"),
        ("amf", f"{prefix}_amf"),
        ("qsv", f"{prefix}_qsv"),
    ]
    found: tuple[str, str] | None = None
    for vendor, codec in candidates:
        if test_encoder(ffmpeg_bin, codec):
            found = (vendor, codec)
            break

    with _GPU_CACHE_LOCK:
        _GPU_ENCODER_CACHE[cache_key] = found
    return found


def _parse_float(value: object) -> float | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.upper() == "N/A":
        return None
    try:
        v = float(s)
        return v if v > 0 else None
    except ValueError:
        return None


def _parse_hms_duration(value: object) -> float | None:
    if not value:
        return None
    m = re.match(r"^(\d+):(\d{2}):(\d{2}(?:\.\d+)?)$", str(value).strip())
    if not m:
        return None
    total = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return total if total > 0 else None


def _parse_fraction(value: object) -> float | None:
    if not value:
        return None
    s = str(value).strip()
    if "/" in s:
        num_s, den_s = s.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
            if num > 0 and den > 0:
                return num / den
        except ValueError:
            return None
    return _parse_float(s)


def _extract_rotation(stream: dict) -> int:
    tags = stream.get("tags") or {}
    for key in ("rotate", "ROTATE"):
        if key in tags:
            try:
                return int(round(float(tags[key])))
            except (TypeError, ValueError):
                pass
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                return int(round(float(sd["rotation"])))
            except (TypeError, ValueError):
                pass
    return 0


def _probe_duration_fallback(input_path: str, ffprobe_bin: str, fps: float | None) -> float | None:
    """Counts packets on the primary video stream for headerless WebM/MKV/TS files."""
    try:
        res = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-count_packets",
                "-show_entries",
                "stream=nb_read_packets",
                "-of",
                "json",
                input_path,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_NO_WINDOW,
            timeout=30,
        )
        if res.returncode == 0 and fps and fps > 0:
            data = json.loads(res.stdout or "{}")
            streams = data.get("streams") or []
            if streams:
                pkts = _parse_float(streams[0].get("nb_read_packets"))
                if pkts:
                    return pkts / fps
    except Exception as exc:
        logger.debug("Packet-count duration fallback failed: %s", exc)
    return None


def probe_video_info(input_path: str, ffprobe_bin: str, timeout: int = 30) -> VideoInfo:
    """Probes video metadata safely, ignoring attached cover-art and handling rotated/headerless files."""
    result = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            (
                "format=duration,tags:"
                "stream=index,codec_type,width,height,duration,avg_frame_rate,r_frame_rate,"
                "sample_aspect_ratio,disposition,tags,side_data_list"
            ),
            "-of",
            "json",
            input_path,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        timeout=timeout,
        creationflags=_NO_WINDOW,
    )
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams") or []

    video_streams = [
        s
        for s in streams
        if s.get("codec_type") == "video"
        and not (s.get("disposition") or {}).get("attached_pic")
        and s.get("width")
        and s.get("height")
    ]
    if not video_streams:
        raise ValueError("Could not find a valid video stream.")

    v_stream = video_streams[0]
    v_index = int(v_stream.get("index", 0))
    width = int(v_stream["width"])
    height = int(v_stream["height"])

    rotation = _extract_rotation(v_stream)
    if abs(rotation) % 180 == 90:
        width, height = height, width

    fps = _parse_fraction(v_stream.get("avg_frame_rate")) or _parse_fraction(v_stream.get("r_frame_rate"))
    if fps is not None and (fps < 1.0 or fps > 1000.0):
        fps = None

    sar = str(v_stream.get("sample_aspect_ratio") or "").strip()
    sar_non_square = bool(sar and sar not in ("1:1", "0:1", "N/A"))

    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    has_audio = bool(audio_streams)
    a_index = int(audio_streams[0]["index"]) if has_audio and "index" in audio_streams[0] else None

    fmt = data.get("format") or {}
    fmt_tags = fmt.get("tags") or {}
    v_tags = v_stream.get("tags") or {}

    duration = (
        _parse_float(fmt.get("duration"))
        or _parse_float(v_stream.get("duration"))
        or _parse_hms_duration(v_tags.get("DURATION") or v_tags.get("duration"))
        or _parse_hms_duration(fmt_tags.get("DURATION") or fmt_tags.get("duration"))
        or _probe_duration_fallback(input_path, ffprobe_bin, fps)
    )
    if not duration or duration <= 0:
        raise ValueError("Could not determine a valid video duration.")

    return VideoInfo(
        duration=duration,
        has_audio=has_audio,
        width=width,
        height=height,
        video_stream_index=v_index,
        audio_stream_index=a_index,
        fps=fps,
        sar_non_square=sar_non_square,
    )


def probe_video(input_path: str, ffprobe_bin: str) -> tuple[float, bool, int]:
    """Returns (duration_seconds, has_audio, height) using ffprobe JSON output."""
    info = probe_video_info(input_path, ffprobe_bin)
    return info.duration, info.has_audio, info.height


def choose_auto_audio_kbps(target_total_kbps: float) -> int:
    """Selects a balanced stereo audio bitrate that scales down gracefully for tight size targets."""
    if target_total_kbps > 300:
        return 128
    if target_total_kbps > 180:
        return 96
    if target_total_kbps > 110:
        return 64
    return 48


def resolve_target_height(
    source_height: int,
    video_kbps: int,
    use_hevc: bool,
    max_height: int | None,
    auto_scale: bool,
) -> int:
    """Determines the optimal output height based on bitrate and --max-height."""
    target = source_height

    if auto_scale:
        if use_hevc:
            if video_kbps < 400:
                target = min(target, 480)
            elif video_kbps < 1000:
                target = min(target, 720)
            elif video_kbps < 2200:
                target = min(target, 1080)
        else:
            if video_kbps < 600:
                target = min(target, 480)
            elif video_kbps < 1500:
                target = min(target, 720)
            elif video_kbps < 3500:
                target = min(target, 1080)

    if max_height is not None:
        if max_height < 144:
            raise ValueError("--max-height must be at least 144.")
        target = min(target, max_height)

    target = max(144, target - (target % 2))
    return target


def build_output_path(
    input_abs: str,
    output_path: str | None,
    output_dir: str,
    output_format: str = "mp4",
) -> str:
    """Uses explicit output path if provided, otherwise creates <output_dir>/<name>_compressed.<ext>."""
    ext = normalize_output_format(output_format)
    if output_path:
        return os.path.abspath(output_path)

    stem = sanitize_filename(os.path.splitext(os.path.basename(input_abs))[0], fallback="video", max_len=160)
    os.makedirs(output_dir, exist_ok=True)
    return os.path.abspath(os.path.join(output_dir, f"{stem}_compressed.{ext}"))


def _build_video_filter(info: VideoInfo, target_height: int) -> list[str]:
    """Builds a compatibility-hardened filtergraph (even dims, square SAR, 8-bit yuv420p)."""
    filters: list[str] = []
    if target_height < info.height:
        filters.append(f"scale=-2:{target_height}")
    elif (info.width % 2 != 0) or (info.height % 2 != 0):
        filters.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")

    if info.sar_non_square or target_height < info.height:
        filters.append("setsar=1")

    filters.append("format=yuv420p")
    return ["-vf", ",".join(filters)]


def _compat_codec_args(
    fmt: str,
    use_hevc: bool,
    target_height: int,
    gpu_vendor: str | None,
) -> list[str]:
    """Returns profile/level/tag flags for broad playback across iOS, Android, web, Discord, and Windows."""
    args = ["-pix_fmt", "yuv420p"]
    if fmt == "webm":
        return args
    if use_hevc:
        if fmt in ("mp4", "mov"):
            args.extend(["-tag:v", "hvc1"])
    else:
        args.extend(["-profile:v", "high"])
        if gpu_vendor is None:
            level = "4.1" if target_height <= 1080 else "5.1"
            args.extend(["-level:v", level])
    return args


def run_ffmpeg_with_progress(
    command: list[str],
    duration: float,
    desc: str,
    cwd: str,
    progress_callback: Callable[[str, float], None] | None = None,
    fps: float | None = None,
    creationflags: int = _NO_WINDOW,
    cancel_event: threading.Event | None = None,
    process_registry: ProcessRegistry | None = None,
) -> None:
    """Runs FFmpeg with real-time + optimistic progress and explicit cancellation support."""
    if cancel_event is not None and cancel_event.is_set():
        raise JobCancelledError("Compression cancelled.")

    full_cmd = [
        command[0],
        "-progress",
        "pipe:1",
        "-nostats",
        "-loglevel",
        "error",
        *command[1:],
    ]

    est_total_frames = (duration * fps) if (fps and fps > 0 and duration > 0) else None
    start_ts = time.monotonic()
    state = {
        "real_frac": 0.0,
        "shown_frac": 0.0,
        "speed_x": None,
        "last_real_ts": start_ts,
        "done": False,
    }
    state_lock = threading.Lock()

    def _build_label(frac: float, speed_x: float | None, elapsed: float) -> str:
        parts = [desc]
        if speed_x and speed_x > 0.01:
            parts.append(f"{speed_x:.2f}x")
            if 0.01 < frac < 0.995:
                rem_sec = (duration * (1.0 - frac)) / speed_x
                parts.append(f"ETA {_format_eta(rem_sec)}")
        elif elapsed >= 2.0 and frac < 0.995:
            if frac >= 0.02:
                rem_sec = (elapsed / frac) * (1.0 - frac)
                parts.append(f"ETA {_format_eta(rem_sec)}")
            else:
                parts.append(f"{_format_eta(elapsed)} elapsed")
        return "  •  ".join(parts)

    if progress_callback is not None:
        progress_callback(desc, 0.01)

    stop_ticker = threading.Event()

    def _optimistic_ticker() -> None:
        while not stop_ticker.wait(0.6):
            if progress_callback is None or (cancel_event is not None and cancel_event.is_set()):
                continue
            now = time.monotonic()
            with state_lock:
                if state["done"]:
                    break
                real_f = state["real_frac"]
                shown_f = state["shown_frac"]
                speed_x = state["speed_x"]
                elapsed = now - start_ts
                since_real = now - state["last_real_ts"]

                if real_f <= 0.001:
                    opt = 0.12 * (1.0 - (1.0 / (1.0 + elapsed / 12.0)))
                    shown_f = max(shown_f, min(opt, 0.12))
                elif since_real >= 1.0 and shown_f < 0.985:
                    if speed_x and speed_x > 0.01 and duration > 0:
                        est_step = (speed_x * since_real) / duration
                    else:
                        est_step = (real_f / max(elapsed, 1.0)) * since_real * 0.5
                    cap = min(0.985, real_f + 0.04)
                    shown_f = max(shown_f, min(real_f + est_step, cap))

                state["shown_frac"] = shown_f
                lbl = _build_label(shown_f, speed_x, elapsed)
            progress_callback(lbl, shown_f)

    ticker_thread = threading.Thread(target=_optimistic_ticker, daemon=True)
    if progress_callback is not None:
        ticker_thread.start()

    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as stderr_file:
        process = subprocess.Popen(
            full_cmd,
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            cwd=cwd,
            creationflags=creationflags,
        )
        if process_registry is not None:
            process_registry.register(process)

        try:
            with tqdm(
                total=round(duration, 1),
                unit="s",
                desc=desc,
                disable=progress_callback is not None,
            ) as pbar:
                if process.stdout:
                    cur_frame: int | None = None
                    cur_speed: float | None = None
                    cur_time_sec: float | None = None

                    for raw_line in process.stdout:
                        if cancel_event is not None and cancel_event.is_set():
                            raise JobCancelledError("Compression cancelled.")
                        line = raw_line.strip()
                        if "=" not in line:
                            continue
                        key, val = line.split("=", 1)
                        val = val.strip()

                        if key in ("out_time_us", "out_time_ms"):
                            if val.isdigit():
                                sec = int(val) / 1_000_000
                                if sec > 0:
                                    cur_time_sec = sec
                        elif key == "out_time":
                            parsed = _parse_hms_duration(val)
                            if parsed:
                                cur_time_sec = parsed
                        elif key == "frame":
                            if val.isdigit():
                                cur_frame = int(val)
                        elif key == "speed":
                            s_clean = val.rstrip("xX").strip()
                            sp = _parse_float(s_clean)
                            if sp:
                                cur_speed = sp
                        elif key == "progress":
                            now = time.monotonic()
                            if val == "end":
                                with state_lock:
                                    state["real_frac"] = 1.0
                                    state["shown_frac"] = 1.0
                                    state["done"] = True
                                pbar.n = pbar.total
                                pbar.refresh()
                                if progress_callback is not None:
                                    progress_callback(desc, 1.0)
                            else:
                                frac = 0.0
                                if cur_time_sec is not None and duration > 0:
                                    frac = min(max(cur_time_sec / duration, 0.0), 0.995)
                                elif cur_frame and est_total_frames and est_total_frames > 0:
                                    frac = min(max(cur_frame / est_total_frames, 0.0), 0.995)

                                if frac > 0:
                                    with state_lock:
                                        state["real_frac"] = max(state["real_frac"], frac)
                                        state["shown_frac"] = max(state["shown_frac"], state["real_frac"])
                                        state["speed_x"] = cur_speed or state["speed_x"]
                                        state["last_real_ts"] = now
                                        shown_f = state["shown_frac"]
                                        sp_x = state["speed_x"]
                                    pbar.n = min(round(frac * duration, 1), pbar.total)
                                    pbar.refresh()
                                    if progress_callback is not None:
                                        progress_callback(_build_label(shown_f, sp_x, now - start_ts), shown_f)

            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelledError("Compression cancelled.")
            process.wait()
        except (KeyboardInterrupt, JobCancelledError):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
            raise
        finally:
            with state_lock:
                state["done"] = True
            stop_ticker.set()
            if process_registry is not None:
                process_registry.unregister(process)

        if cancel_event is not None and cancel_event.is_set():
            raise JobCancelledError("Compression cancelled.")

        if process.returncode != 0:
            stderr_file.seek(0)
            err = stderr_file.read().strip() or "Unknown FFmpeg error"
            raise RuntimeError(f"FFmpeg failed during {desc}:\n{err}")


def _validate_compress_params(
    input_path: str,
    target_mb: float,
    output_format: str,
    output_path: str | None,
    output_dir: str,
    preset: str,
    audio_kbps: int | None,
    max_fps: int | None,
    threads: int | None,
) -> tuple[str, str, str]:
    input_abs = os.path.abspath(input_path)
    if not os.path.isfile(input_abs):
        raise FileNotFoundError(f"Input file not found: {input_path}")
    if target_mb <= 0:
        raise ValueError("Target size must be greater than 0 MB.")
    if threads is not None and threads < 1:
        raise ValueError("--threads must be at least 1.")
    if preset not in NVENC_PRESET_MAP:
        raise ValueError(f"Unsupported preset '{preset}'.")
    if max_fps is not None and max_fps < 1:
        raise ValueError("--max-fps must be at least 1.")
    if audio_kbps is not None and audio_kbps < 0:
        raise ValueError("--audio-kbps cannot be negative.")

    fmt = normalize_output_format(output_format)
    if output_path:
        explicit_ext = os.path.splitext(output_path)[1].lower().lstrip(".")
        if explicit_ext in OUTPUT_FORMATS:
            fmt = explicit_ext

    output_abs = build_output_path(input_abs, output_path, output_dir, output_format=fmt)
    if os.path.normcase(input_abs) == os.path.normcase(output_abs):
        raise ValueError("Output path cannot be the same as the input path.")
    return input_abs, output_abs, fmt


def _compute_bitrate_plan(
    info: VideoInfo,
    target_mb: float,
    fmt: str,
    audio_kbps: int | None,
    mute_audio: bool,
) -> _BitratePlan:
    target_total_kbps = (target_mb * 8192 * 0.95) / info.duration
    has_audio = info.has_audio and (info.audio_stream_index is not None)
    strip_audio = mute_audio or (audio_kbps == 0) or (not has_audio)

    if strip_audio:
        effective_audio_kbps = 0
        audio_args = ["-an"]
        map_args = ["-map", f"0:{info.video_stream_index}", "-dn", "-sn"]
    else:
        effective_audio_kbps = (
            audio_kbps if audio_kbps is not None else choose_auto_audio_kbps(target_total_kbps)
        )
        audio_codec = "libopus" if fmt == "webm" else "aac"
        audio_args = [
            "-c:a",
            audio_codec,
            "-ac",
            "2",
            "-ar",
            "48000",
            "-b:a",
            f"{effective_audio_kbps}k",
        ]
        map_args = [
            "-map",
            f"0:{info.video_stream_index}",
            "-map",
            f"0:{info.audio_stream_index}",
            "-dn",
            "-sn",
        ]

    video_kbps = int(target_total_kbps - effective_audio_kbps)
    if video_kbps < 50:
        raise ValueError(
            f"Target size ({target_mb} MB) is too small for a {info.duration:.1f}s video "
            f"(calculated video bitrate: {video_kbps}k)."
        )
    return _BitratePlan(
        effective_audio_kbps=effective_audio_kbps,
        video_kbps=video_kbps,
        strip_audio=strip_audio,
        audio_args=audio_args,
        map_args=map_args,
    )


def _build_gpu_encoder_args(gpu_vendor: str, preset: str, video_kbps: int) -> list[str] | None:
    if gpu_vendor == "nvenc":
        return [
            "-preset",
            NVENC_PRESET_MAP[preset],
            "-rc",
            "vbr",
            "-multipass",
            "fullres",
            "-b:v",
            f"{video_kbps}k",
            "-maxrate",
            f"{int(video_kbps * 1.5)}k",
            "-bufsize",
            f"{int(video_kbps * 2)}k",
        ]
    if gpu_vendor == "amf":
        return [
            "-quality",
            AMF_QUALITY_MAP[preset],
            "-rc",
            "vbr_peak",
            "-b:v",
            f"{video_kbps}k",
            "-maxrate",
            f"{int(video_kbps * 1.5)}k",
            "-bufsize",
            f"{int(video_kbps * 2)}k",
        ]
    if gpu_vendor == "qsv":
        return [
            "-preset",
            preset,
            "-b:v",
            f"{video_kbps}k",
            "-maxrate",
            f"{int(video_kbps * 1.5)}k",
            "-bufsize",
            f"{int(video_kbps * 2)}k",
        ]
    return None


def _build_two_pass_args(fmt: str, use_hevc: bool, work_dir: str) -> tuple[list[str], list[str], str]:
    """Returns (pass1_args, pass2_args, pass1_muxer). Uses relative stats name for x265 on Windows."""
    if fmt == "webm":
        passlog = os.path.join(work_dir, "vp9_2pass")
        return ["-pass", "1", "-passlogfile", passlog], ["-pass", "2", "-passlogfile", passlog], "webm"
    if use_hevc:
        # Relative stats filename avoids Windows drive colon (C:/) colliding with x265's ':' delimiter
        return (
            ["-x265-params", "pass=1:stats=x265_2pass.log"],
            ["-x265-params", "pass=2:stats=x265_2pass.log"],
            "matroska" if fmt == "mkv" else "mp4",
        )
    passlog = os.path.join(work_dir, "ffmpeg2pass")
    return (
        ["-pass", "1", "-passlogfile", passlog],
        ["-pass", "2", "-passlogfile", passlog],
        "matroska" if fmt == "mkv" else "mp4",
    )


def _run_cpu_two_pass(
    *,
    ffmpeg_bin: str,
    input_abs: str,
    temp_output: str,
    work_dir: str,
    info: VideoInfo,
    fmt: str,
    use_hevc: bool,
    preset: str,
    target_height: int,
    effective_fps: float,
    video_kbps: int,
    vf_args: list[str],
    fps_args: list[str],
    map_args: list[str],
    audio_args: list[str],
    mux_args: list[str],
    thread_args: list[str],
    proc_flags: int,
    weighted_cb: Callable[[float, float], Callable[[str, float], None] | None],
    cancel_event: threading.Event | None,
    process_registry: ProcessRegistry | None,
) -> None:
    compat_args = _compat_codec_args(fmt, use_hevc, target_height, gpu_vendor=None)
    pass1_args, pass2_args, pass1_muxer = _build_two_pass_args(fmt, use_hevc, work_dir)
    is_webm = fmt == "webm"

    if is_webm:
        vp9_speed = VP9_CPU_USED_MAP.get(preset, "3")
        tile_args = _vp9_tile_args(target_height)
        pass1_codec_args = ["-c:v", "libvpx-vp9", *compat_args, "-b:v", f"{video_kbps}k", "-deadline", "good", "-cpu-used", "4", *tile_args]
        pass2_codec_args = ["-c:v", "libvpx-vp9", *compat_args, "-b:v", f"{video_kbps}k", "-deadline", "good", "-cpu-used", vp9_speed, "-auto-alt-ref", "1", "-lag-in-frames", "25", *tile_args]
        p1_desc, p2_desc, p1_weight = "Pass 1/2 (VP9 Analyzing)", "Pass 2/2 (VP9 Encoding)", 0.20
    else:
        cpu_codec = "libx265" if use_hevc else "libx264"
        common = ["-c:v", cpu_codec, *compat_args, "-b:v", f"{video_kbps}k", "-preset", preset]
        pass1_codec_args, pass2_codec_args = common, common
        p1_desc, p2_desc, p1_weight = "Pass 1/2 (Analyzing)", "Pass 2/2 (Encoding)", 0.25

    run_ffmpeg_with_progress(
        [
            ffmpeg_bin,
            "-y",
            "-i",
            input_abs,
            "-map",
            f"0:{info.video_stream_index}",
            "-dn",
            "-sn",
            *vf_args,
            *fps_args,
            *pass1_codec_args,
            *thread_args,
            *pass1_args,
            "-an",
            "-max_muxing_queue_size",
            "4096",
            "-f",
            pass1_muxer,
            os.devnull,
        ],
        info.duration,
        desc=p1_desc,
        cwd=work_dir,
        progress_callback=weighted_cb(0.0, p1_weight),
        fps=effective_fps,
        creationflags=proc_flags,
        cancel_event=cancel_event,
        process_registry=process_registry,
    )
    run_ffmpeg_with_progress(
        [
            ffmpeg_bin,
            "-y",
            "-i",
            input_abs,
            *map_args,
            *vf_args,
            *fps_args,
            *pass2_codec_args,
            *thread_args,
            *pass2_args,
            *audio_args,
            *mux_args,
            temp_output,
        ],
        info.duration,
        desc=p2_desc,
        cwd=work_dir,
        progress_callback=weighted_cb(p1_weight, 1.0 - p1_weight),
        fps=effective_fps,
        creationflags=proc_flags,
        cancel_event=cancel_event,
        process_registry=process_registry,
    )


def compress_to_target_size(
    input_path: str,
    target_mb: float,
    output_path: str | None = None,
    output_dir: str = "compressed",
    output_format: str = "mp4",
    preset: str = "medium",
    audio_kbps: int | None = None,
    mute_audio: bool = False,
    use_gpu: bool = False,
    use_hevc: bool = False,
    max_height: int | None = None,
    max_fps: int | None = 60,
    auto_scale: bool = True,
    threads: int | None = None,
    utilization: str = "Balanced",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
    process_registry: ProcessRegistry | None = None,
    cached_gpu_info: tuple[str, str] | None | object = _UNSET,
) -> str | None:
    """Compresses a video file to a target size in MB with broad cross-platform compatibility."""
    ffmpeg_bin = find_binary("ffmpeg")
    ffprobe_bin = find_binary("ffprobe")

    input_abs, output_abs, fmt = _validate_compress_params(
        input_path, target_mb, output_format, output_path, output_dir, preset, audio_kbps, max_fps, threads
    )

    input_mb = os.path.getsize(input_abs) / (1024 * 1024)
    if input_mb <= target_mb and not force:
        logger.info(
            "Skipping '%s' (%.2f MB) — already <= %s MB. Use --force to re-encode.",
            os.path.basename(input_abs),
            input_mb,
            target_mb,
        )
        return None

    dest_dir = os.path.dirname(output_abs)
    if dest_dir:
        os.makedirs(dest_dir, exist_ok=True)

    info = probe_video_info(input_abs, ffprobe_bin)
    plan = _compute_bitrate_plan(info, target_mb, fmt, audio_kbps, mute_audio)

    eff_high_efficiency = use_hevc or (fmt == "webm")
    target_height = resolve_target_height(
        info.height, plan.video_kbps, eff_high_efficiency, max_height, auto_scale
    )
    vf_args = _build_video_filter(info, target_height)

    fps_args: list[str] = []
    effective_fps = info.fps or 30.0
    if max_fps is not None and (info.fps is None or info.fps > max_fps + 0.5):
        fps_args = ["-r", str(max_fps)]
        effective_fps = float(max_fps)

    mux_args = ["-max_muxing_queue_size", "4096", "-avoid_negative_ts", "make_zero"]
    if fmt in ("mp4", "mov"):
        mux_args.extend(["-movflags", "+faststart"])

    is_webm = fmt == "webm"
    if is_webm or not use_gpu:
        gpu_info = None
    elif cached_gpu_info is not _UNSET:
        gpu_info = cached_gpu_info  # type: ignore[assignment]
    else:
        gpu_info = detect_gpu_encoder(ffmpeg_bin, use_hevc)

    if use_gpu and not is_webm and gpu_info is None:
        logger.warning("No working GPU encoder (NVENC/AMF/QSV) detected. Falling back to CPU.")

    if is_webm:
        gpu_vendor, codec = None, "libvpx-vp9"
    elif gpu_info is not None:
        gpu_vendor, codec = gpu_info
    else:
        gpu_vendor, codec = None, ("libx265" if use_hevc else "libx264")

    eff_threads, proc_flags = resolve_utilization(utilization, threads, is_webm=is_webm)
    thread_args = ["-threads", str(eff_threads)]

    audio_label = (
        f"{plan.effective_audio_kbps}k {'opus' if is_webm else 'aac'} stereo 48kHz"
        if not plan.strip_audio
        else ("muted" if (mute_audio or audio_kbps == 0) else "none")
    )
    res_label = (
        f"{info.height}p -> {target_height}p"
        if target_height < info.height
        else f"{info.height}p (original)"
    )
    fps_label = f" | FPS: cap {max_fps}" if fps_args else ""
    util_label = f" | {utilization} ({eff_threads}T)" if not gpu_vendor else f" | {utilization}"
    logger.info("Input: '%s' (%.2f MB, %.1fs)", input_abs, input_mb, info.duration)
    logger.info("Output: '%s' (%s, target ~%s MB)", output_abs, fmt.upper(), target_mb)
    logger.info(
        "Encoder: %s | Resolution: %s | Video: %dk | Audio: %s | Preset: %s%s%s",
        codec,
        res_label,
        plan.video_kbps,
        audio_label,
        preset,
        fps_label,
        util_label,
    )

    temp_fd, temp_output = tempfile.mkstemp(suffix=f".{fmt}", dir=dest_dir or ".")
    os.close(temp_fd)

    def _weighted_cb(start_frac: float, span_frac: float) -> Callable[[str, float], None] | None:
        if progress_callback is None:
            return None

        def _cb(desc: str, frac: float) -> None:
            overall = start_frac + (min(max(frac, 0.0), 1.0) * span_frac)
            pct = int(round(overall * 100))
            progress_callback(f"{desc} — {pct}%", overall)

        return _cb

    try:
        with tempfile.TemporaryDirectory() as work_dir:
            gpu_args = _build_gpu_encoder_args(gpu_vendor, preset, plan.video_kbps) if gpu_vendor else None
            if gpu_args is not None:
                compat_args = _compat_codec_args(fmt, use_hevc, target_height, gpu_vendor=gpu_vendor)
                try:
                    run_ffmpeg_with_progress(
                        [
                            ffmpeg_bin,
                            "-y",
                            "-i",
                            input_abs,
                            *plan.map_args,
                            *vf_args,
                            *fps_args,
                            "-c:v",
                            codec,
                            *compat_args,
                            *gpu_args,
                            *plan.audio_args,
                            *mux_args,
                            temp_output,
                        ],
                        info.duration,
                        desc=f"GPU Encoding ({codec})",
                        cwd=work_dir,
                        progress_callback=_weighted_cb(0.0, 1.0),
                        fps=effective_fps,
                        creationflags=proc_flags,
                        cancel_event=cancel_event,
                        process_registry=process_registry,
                    )
                except JobCancelledError:
                    raise
                except RuntimeError as gpu_err:
                    logger.warning(
                        "GPU encoding (%s) failed; falling back to CPU. Reason: %s",
                        codec,
                        str(gpu_err).splitlines()[-1],
                    )
                    _run_cpu_two_pass(
                        ffmpeg_bin=ffmpeg_bin,
                        input_abs=input_abs,
                        temp_output=temp_output,
                        work_dir=work_dir,
                        info=info,
                        fmt=fmt,
                        use_hevc=use_hevc,
                        preset=preset,
                        target_height=target_height,
                        effective_fps=effective_fps,
                        video_kbps=plan.video_kbps,
                        vf_args=vf_args,
                        fps_args=fps_args,
                        map_args=plan.map_args,
                        audio_args=plan.audio_args,
                        mux_args=mux_args,
                        thread_args=thread_args,
                        proc_flags=proc_flags,
                        weighted_cb=_weighted_cb,
                        cancel_event=cancel_event,
                        process_registry=process_registry,
                    )
            else:
                _run_cpu_two_pass(
                    ffmpeg_bin=ffmpeg_bin,
                    input_abs=input_abs,
                    temp_output=temp_output,
                    work_dir=work_dir,
                    info=info,
                    fmt=fmt,
                    use_hevc=use_hevc,
                    preset=preset,
                    target_height=target_height,
                    effective_fps=effective_fps,
                    video_kbps=plan.video_kbps,
                    vf_args=vf_args,
                    fps_args=fps_args,
                    map_args=plan.map_args,
                    audio_args=plan.audio_args,
                    mux_args=mux_args,
                    thread_args=thread_args,
                    proc_flags=proc_flags,
                    weighted_cb=_weighted_cb,
                    cancel_event=cancel_event,
                    process_registry=process_registry,
                )

        if not os.path.isfile(temp_output) or os.path.getsize(temp_output) == 0:
            raise RuntimeError(f"FFmpeg completed without producing a valid non-empty {fmt.upper()} file.")

        os.replace(temp_output, output_abs)
    except BaseException:
        if os.path.exists(temp_output):
            with contextlib.suppress(OSError):
                os.remove(temp_output)
        raise

    final_mb = os.path.getsize(output_abs) / (1024 * 1024)
    logger.info("Done! Saved to '%s' (%.2f MB)", output_abs, final_mb)
    return output_abs


def parse_args():
    parser = argparse.ArgumentParser(description="Compress a video to a target file size in MB.")
    parser.add_argument("input", help="Path to the input video file")
    parser.add_argument("target_mb", type=float, help="Target file size in MB")
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Optional custom output file path (default: compressed/<name>_compressed.<format>)",
    )
    parser.add_argument(
        "-d",
        "--output-dir",
        default="compressed",
        help="Auto-generated folder for compressed videos when -o is omitted (default: compressed)",
    )
    parser.add_argument(
        "--format",
        default="mp4",
        choices=list(OUTPUT_FORMATS),
        help="Output container format (default: mp4)",
    )
    parser.add_argument(
        "-p",
        "--preset",
        default="medium",
        choices=list(NVENC_PRESET_MAP.keys()),
        help="Encoding speed/efficiency preset (default: medium)",
    )
    parser.add_argument(
        "-a",
        "--audio-kbps",
        type=int,
        default=None,
        help="Audio bitrate in kbps (0 to mute; default: auto 48k-128k stereo 48kHz)",
    )
    parser.add_argument(
        "--mute",
        action="store_true",
        help="Strip audio track completely to give 100%% of target size to video",
    )
    parser.add_argument(
        "--gpu",
        action="store_true",
        help="Auto-detect and use hardware acceleration (NVIDIA NVENC, AMD AMF, or Intel QSV)",
    )
    parser.add_argument(
        "--hevc",
        action="store_true",
        help="Use H.265/HEVC for better compression efficiency (MP4/MKV/MOV)",
    )
    parser.add_argument(
        "--max-height",
        type=int,
        default=None,
        help="Cap output video height in pixels (e.g. 1080, 720, 480); never upscales",
    )
    parser.add_argument(
        "--max-fps",
        type=int,
        default=60,
        help="Cap output framerate (default: 60; pass 0 to keep original framerate)",
    )
    parser.add_argument(
        "--no-auto-scale",
        action="store_true",
        help="Disable automatic resolution downscaling when bitrate is low",
    )
    parser.add_argument(
        "-t",
        "--threads",
        type=int,
        default=None,
        help="Limit CPU threads during software encoding to reduce heat (e.g. 6 or 8)",
    )
    parser.add_argument(
        "--utilization",
        default="Balanced",
        choices=list(UTILIZATION_MODES),
        help="CPU utilization & OS process priority strategy (default: Balanced)",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Re-encode even if the input file is already smaller than target_mb",
    )
    return parser.parse_args()


if __name__ == "__main__":
    cli_logger = logging.getLogger("media_utilities")
    if not cli_logger.handlers:
        cli_logger.setLevel(logging.INFO)
        cli_logger.addHandler(logging.StreamHandler(sys.stdout))

    args = parse_args()
    try:
        compress_to_target_size(
            input_path=args.input,
            target_mb=args.target_mb,
            output_path=args.output,
            output_dir=args.output_dir,
            output_format=args.format,
            preset=args.preset,
            audio_kbps=args.audio_kbps,
            mute_audio=args.mute,
            use_gpu=args.gpu,
            use_hevc=args.hevc,
            max_height=args.max_height,
            max_fps=None if args.max_fps == 0 else args.max_fps,
            auto_scale=not args.no_auto_scale,
            threads=args.threads,
            utilization=args.utilization,
            force=args.force,
        )
    except KeyboardInterrupt:
        print("\nCancelled by user.", file=sys.stderr)
        sys.exit(130)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
