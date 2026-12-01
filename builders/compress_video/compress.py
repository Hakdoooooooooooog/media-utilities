import argparse
from collections.abc import Callable
import json
import os
import shutil
import subprocess
import sys
import tempfile
from tqdm import tqdm

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

NVENC_PRESET_MAP = {
    "ultrafast": "p1",
    "superfast": "p2",
    "veryfast": "p2",
    "faster": "p3",
    "fast": "p3",
    "medium": "p4",
    "slow": "p5",
    "slower": "p6",
    "veryslow": "p7",
}

AMF_QUALITY_MAP = {
    "ultrafast": "speed",
    "superfast": "speed",
    "veryfast": "speed",
    "faster": "speed",
    "fast": "speed",
    "medium": "balanced",
    "slow": "quality",
    "slower": "quality",
    "veryslow": "quality",
}


def _app_base_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def find_binary(name: str) -> str:
    """Finds ffmpeg/ffprobe in local tools/ffmpeg/, PATH, or WinGet Links folder on Windows."""
    exe_name = f"{name}.exe" if os.name == "nt" else name
    local_bin = os.path.join(_app_base_dir(), "tools", "ffmpeg", exe_name)
    if os.path.isfile(local_bin):
        return local_bin

    path = shutil.which(name)
    if path:
        return path

    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        winget_bin = os.path.join(
            local_app_data, "Microsoft", "WinGet", "Links", f"{name}.exe"
        )
        if os.path.isfile(winget_bin):
            return winget_bin

    raise EnvironmentError(
        f"'{name}' not found in local tools/ffmpeg, PATH, or WinGet Links folder."
    )


def detect_gpu_encoder(ffmpeg_bin: str, use_hevc: bool) -> tuple[str, str] | None:
    """Tests available GPU encoders (NVIDIA, AMD, Intel) and returns (vendor, codec)."""
    prefix = "hevc" if use_hevc else "h264"
    candidates = [
        ("nvenc", f"{prefix}_nvenc"),
        ("amf", f"{prefix}_amf"),
        ("qsv", f"{prefix}_qsv"),
    ]

    for vendor, codec in candidates:
        test = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1",
                "-frames:v", "1",
                "-c:v", codec,
                "-f", "null", "-",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
        )
        if test.returncode == 0:
            return vendor, codec

    return None


def probe_video(input_path: str, ffprobe_bin: str) -> tuple[float, bool, int]:
    """Returns (duration_seconds, has_audio, height) using ffprobe JSON output."""
    result = subprocess.run(
        [
            ffprobe_bin,
            "-v", "error",
            "-show_entries", "format=duration:stream=codec_type,height",
            "-of", "json",
            input_path,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
        creationflags=_NO_WINDOW,
    )
    data = json.loads(result.stdout)
    duration = float(data.get("format", {}).get("duration", 0))
    if duration <= 0:
        raise ValueError("Could not determine a valid video duration.")

    streams = data.get("streams", [])
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    if not video_streams or not video_streams[0].get("height"):
        raise ValueError("Could not find a valid video stream.")

    height = int(video_streams[0]["height"])
    return duration, has_audio, height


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

    target -= target % 2
    return target


def build_output_path(input_abs: str, output_path: str | None, output_dir: str) -> str:
    """Uses explicit output path if provided, otherwise creates <output_dir>/<name>_compressed.mp4."""
    if output_path:
        return os.path.abspath(output_path)

    stem = os.path.splitext(os.path.basename(input_abs))[0]
    os.makedirs(output_dir, exist_ok=True)
    return os.path.abspath(os.path.join(output_dir, f"{stem}_compressed.mp4"))


def run_ffmpeg_with_progress(
    command: list[str],
    duration: float,
    desc: str,
    cwd: str,
    progress_callback: Callable[[str, float], None] | None = None,
):
    """Runs FFmpeg with a real-time tqdm bar (and optional callback), safe stderr, and Ctrl+C handling."""
    full_cmd = [
        command[0],
        "-progress", "pipe:1",
        "-nostats",
        "-loglevel", "error",
        *command[1:],
    ]

    if progress_callback is not None:
        progress_callback(desc, 0.0)

    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr_file:
        process = subprocess.Popen(
            full_cmd,
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            text=True,
            bufsize=1,
            cwd=cwd,
            creationflags=_NO_WINDOW,
        )

        try:
            with tqdm(
                total=round(duration, 1),
                unit="s",
                desc=desc,
                disable=progress_callback is not None,
            ) as pbar:
                if process.stdout:
                    for line in process.stdout:
                        line = line.strip()
                        if line.startswith("out_time_us="):
                            val = line.split("=", 1)[1]
                            if val.isdigit():
                                current_sec = int(val) / 1_000_000
                                fraction = min(max(current_sec / duration, 0.0), 1.0)
                                pbar.n = min(round(current_sec, 1), pbar.total)
                                pbar.refresh()
                                if progress_callback is not None:
                                    progress_callback(desc, fraction)
                        elif line == "progress=end":
                            pbar.n = pbar.total
                            pbar.refresh()
                            if progress_callback is not None:
                                progress_callback(desc, 1.0)
            process.wait()
        except KeyboardInterrupt:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
            raise

        if process.returncode != 0:
            stderr_file.seek(0)
            err = stderr_file.read().strip() or "Unknown FFmpeg error"
            raise RuntimeError(f"FFmpeg failed during {desc}:\n{err}")


def compress_to_target_size(
    input_path: str,
    target_mb: float,
    output_path: str | None = None,
    output_dir: str = "compressed",
    preset: str = "medium",
    audio_kbps: int | None = None,
    use_gpu: bool = False,
    use_hevc: bool = False,
    max_height: int | None = None,
    auto_scale: bool = True,
    threads: int | None = None,
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
) -> str | None:
    """Compresses an MP4 file to a target size in MB with broad playback compatibility."""
    ffmpeg_bin = find_binary("ffmpeg")
    ffprobe_bin = find_binary("ffprobe")

    input_abs = os.path.abspath(input_path)
    if not os.path.isfile(input_abs):
        raise FileNotFoundError(f"Input file not found: {input_path}")
    if target_mb <= 0:
        raise ValueError("Target size must be greater than 0 MB.")
    if threads is not None and threads < 1:
        raise ValueError("--threads must be at least 1.")

    output_abs = build_output_path(input_abs, output_path, output_dir)
    if os.path.normcase(input_abs) == os.path.normcase(output_abs):
        raise ValueError("Output path cannot be the same as the input path.")

    input_mb = os.path.getsize(input_abs) / (1024 * 1024)
    if input_mb <= target_mb and not force:
        print(
            f"Skipping: '{input_path}' ({input_mb:.2f} MB) is already <= {target_mb} MB. "
            "Use --force to re-encode anyway."
        )
        return None

    dest_dir = os.path.dirname(output_abs)
    if dest_dir:
        os.makedirs(dest_dir, exist_ok=True)

    duration, has_audio, source_height = probe_video(input_abs, ffprobe_bin)

    # Convert MB to kilobits (1 MB = 8192 kbits) with a 5% buffer for MP4 overhead
    target_total_kbps = (target_mb * 8192 * 0.95) / duration

    if not has_audio:
        effective_audio_kbps = 0
        audio_args = ["-an"]
    else:
        effective_audio_kbps = (
            audio_kbps if audio_kbps is not None else (128 if target_total_kbps > 256 else 64)
        )
        audio_args = ["-c:a", "aac", "-b:a", f"{effective_audio_kbps}k"]

    video_kbps = int(target_total_kbps - effective_audio_kbps)
    if video_kbps < 50:
        raise ValueError(
            f"Target size ({target_mb} MB) is too small for a {duration:.1f}s video "
            f"(calculated video bitrate: {video_kbps}k)."
        )

    target_height = resolve_target_height(
        source_height, video_kbps, use_hevc, max_height, auto_scale
    )
    scale_args = (
        ["-vf", f"scale=-2:{target_height}"] if target_height < source_height else []
    )

    gpu_info = detect_gpu_encoder(ffmpeg_bin, use_hevc) if use_gpu else None
    if use_gpu and gpu_info is None:
        print("Warning: No working GPU encoder (NVENC/AMF/QSV) detected. Falling back to CPU.\n")

    if gpu_info is not None:
        gpu_vendor, codec = gpu_info
    else:
        gpu_vendor = None
        codec = "libx265" if use_hevc else "libx264"

    compat_video_args = ["-pix_fmt", "yuv420p"]
    if use_hevc:
        compat_video_args.extend(["-tag:v", "hvc1"])

    thread_args = ["-threads", str(threads)] if (threads and not gpu_vendor) else []

    audio_label = f"{effective_audio_kbps}k" if has_audio else "none"
    res_label = (
        f"{source_height}p -> {target_height}p"
        if target_height < source_height
        else f"{source_height}p (original)"
    )
    thread_label = f" | Threads: {threads}" if thread_args else ""
    print(f"Input:  '{input_abs}' ({input_mb:.2f} MB, {duration:.1f}s)")
    print(f"Output: '{output_abs}' (target ~{target_mb} MB)")
    print(
        f"Encoder: {codec} | Resolution: {res_label} | "
        f"Video: {video_kbps}k | Audio: {audio_label} | Preset: {preset}{thread_label}\n"
    )

    temp_fd, temp_output = tempfile.mkstemp(suffix=".mp4", dir=dest_dir or ".")
    os.close(temp_fd)

    def _pass_cb(pass_idx: int, total_passes: int) -> Callable[[str, float], None] | None:
        outer_cb = progress_callback
        if outer_cb is None:
            return None

        def _cb(desc: str, frac: float):
            overall = ((pass_idx - 1) + frac) / total_passes
            pct = int(round(overall * 100))
            outer_cb(f"{desc} — {pct}%", overall)

        return _cb

    try:
        with tempfile.TemporaryDirectory() as work_dir:
            if gpu_vendor == "nvenc":
                gpu_args = [
                    "-preset", NVENC_PRESET_MAP[preset],
                    "-rc", "vbr",
                    "-multipass", "fullres",
                    "-b:v", f"{video_kbps}k",
                    "-maxrate", f"{int(video_kbps * 1.5)}k",
                    "-bufsize", f"{int(video_kbps * 2)}k",
                ]
            elif gpu_vendor == "amf":
                gpu_args = [
                    "-quality", AMF_QUALITY_MAP[preset],
                    "-rc", "vbr_peak",
                    "-b:v", f"{video_kbps}k",
                    "-maxrate", f"{int(video_kbps * 1.5)}k",
                    "-bufsize", f"{int(video_kbps * 2)}k",
                ]
            elif gpu_vendor == "qsv":
                gpu_args = [
                    "-preset", preset,
                    "-b:v", f"{video_kbps}k",
                    "-maxrate", f"{int(video_kbps * 1.5)}k",
                    "-bufsize", f"{int(video_kbps * 2)}k",
                ]
            else:
                gpu_args = None

            if gpu_args is not None:
                run_ffmpeg_with_progress(
                    [
                        ffmpeg_bin, "-y", "-i", input_abs,
                        *scale_args,
                        "-c:v", codec, *compat_video_args,
                        *gpu_args,
                        *audio_args,
                        "-movflags", "+faststart",
                        temp_output,
                    ],
                    duration,
                    desc=f"GPU Encoding ({codec})",
                    cwd=work_dir,
                    progress_callback=_pass_cb(1, 1),
                )
            else:
                pass1_args = ["-x265-params", "pass=1"] if use_hevc else ["-pass", "1"]
                pass2_args = ["-x265-params", "pass=2"] if use_hevc else ["-pass", "2"]

                run_ffmpeg_with_progress(
                    [
                        ffmpeg_bin, "-y", "-i", input_abs,
                        *scale_args,
                        "-c:v", codec, *compat_video_args,
                        "-b:v", f"{video_kbps}k",
                        "-preset", preset,
                        *thread_args,
                        *pass1_args,
                        "-an", "-f", "mp4", os.devnull,
                    ],
                    duration,
                    desc="Pass 1/2 (Analyzing)",
                    cwd=work_dir,
                    progress_callback=_pass_cb(1, 2),
                )

                run_ffmpeg_with_progress(
                    [
                        ffmpeg_bin, "-y", "-i", input_abs,
                        *scale_args,
                        "-c:v", codec, *compat_video_args,
                        "-b:v", f"{video_kbps}k",
                        "-preset", preset,
                        *thread_args,
                        *pass2_args,
                        *audio_args,
                        "-movflags", "+faststart",
                        temp_output,
                    ],
                    duration,
                    desc="Pass 2/2 (Encoding)",
                    cwd=work_dir,
                    progress_callback=_pass_cb(2, 2),
                )

        os.replace(temp_output, output_abs)
    except BaseException:
        if os.path.exists(temp_output):
            os.remove(temp_output)
        raise

    final_mb = os.path.getsize(output_abs) / (1024 * 1024)
    print(f"\nDone! Saved to '{output_abs}' ({final_mb:.2f} MB)")
    return output_abs


def parse_args():
    parser = argparse.ArgumentParser(
        description="Compress a video to a target file size in MB."
    )
    parser.add_argument("input", help="Path to the input video file")
    parser.add_argument("target_mb", type=float, help="Target file size in MB")
    parser.add_argument(
        "-o", "--output",
        default=None,
        help="Optional custom output file path (default: compressed/<name>_compressed.mp4)",
    )
    parser.add_argument(
        "-d", "--output-dir",
        default="compressed",
        help="Auto-generated folder for compressed videos when -o is omitted (default: compressed)",
    )
    parser.add_argument(
        "-p", "--preset",
        default="medium",
        choices=list(NVENC_PRESET_MAP.keys()),
        help="Encoding speed/efficiency preset (default: medium)",
    )
    parser.add_argument(
        "-a", "--audio-kbps",
        type=int,
        default=None,
        help="Audio bitrate in kbps (default: auto 128k or 64k)",
    )
    parser.add_argument(
        "--gpu",
        action="store_true",
        help="Auto-detect and use hardware acceleration (NVIDIA NVENC, AMD AMF, or Intel QSV)",
    )
    parser.add_argument(
        "--hevc",
        action="store_true",
        help="Use H.265/HEVC for better compression efficiency",
    )
    parser.add_argument(
        "--max-height",
        type=int,
        default=None,
        help="Cap output video height in pixels (e.g. 1080, 720, 480); never upscales",
    )
    parser.add_argument(
        "--no-auto-scale",
        action="store_true",
        help="Disable automatic resolution downscaling when bitrate is low",
    )
    parser.add_argument(
        "-t", "--threads",
        type=int,
        default=None,
        help="Limit CPU threads during software encoding to reduce heat (e.g. 6 or 8)",
    )
    parser.add_argument(
        "-f", "--force",
        action="store_true",
        help="Re-encode even if the input file is already smaller than target_mb",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    try:
        compress_to_target_size(
            input_path=args.input,
            target_mb=args.target_mb,
            output_path=args.output,
            output_dir=args.output_dir,
            preset=args.preset,
            audio_kbps=args.audio_kbps,
            use_gpu=args.gpu,
            use_hevc=args.hevc,
            max_height=args.max_height,
            auto_scale=not args.no_auto_scale,
            threads=args.threads,
            force=args.force,
        )
    except KeyboardInterrupt:
        print("\nCancelled by user.", file=sys.stderr)
        sys.exit(130)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
