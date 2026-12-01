from __future__ import annotations

from collections.abc import Callable
import os
import shutil
import tempfile
import urllib.request
import zipfile

from shared.config_store import FFMPEG_DIR

FFMPEG_WIN_ZIP_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"


def download_windows_ffmpeg(
    dest_dir: str = FFMPEG_DIR,
    progress_cb: Callable[[str, float], None] | None = None,
    log_cb: Callable[[str, str], None] | None = None,
) -> tuple[str, str]:
    """Downloads Gyan.dev static Windows FFmpeg essentials and extracts ffmpeg.exe + ffprobe.exe."""
    if os.name != "nt":
        raise RuntimeError(
            "Automatic FFmpeg download is configured for Windows. "
            "On macOS/Linux, install via 'brew install ffmpeg' or 'sudo apt install ffmpeg'."
        )

    os.makedirs(dest_dir, exist_ok=True)
    ffmpeg_dst = os.path.join(dest_dir, "ffmpeg.exe")
    ffprobe_dst = os.path.join(dest_dir, "ffprobe.exe")

    if log_cb:
        log_cb("FFmpeg not found locally. Downloading Windows essentials build...", "INFO")
    if progress_cb:
        progress_cb("Downloading FFmpeg...", 0.02)

    req = urllib.request.Request(
        FFMPEG_WIN_ZIP_URL,
        headers={"User-Agent": "MediaUtilities/1.0 (+https://github.com/Hakdoooooooooooog/media-utilities)"},
    )

    with tempfile.TemporaryDirectory(prefix="media_util_ffmpeg_") as tmp_dir:
        zip_path = os.path.join(tmp_dir, "ffmpeg-essentials.zip")
        with urllib.request.urlopen(req, timeout=60) as resp, open(zip_path, "wb") as out_f:
            total_bytes = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            chunk_size = 256 * 1024
            while True:
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                out_f.write(chunk)
                downloaded += len(chunk)
                if progress_cb and total_bytes > 0:
                    mb_done = downloaded / (1024 * 1024)
                    mb_tot = total_bytes / (1024 * 1024)
                    frac = min(downloaded / total_bytes, 1.0) * 0.85
                    progress_cb(f"Downloading FFmpeg ({mb_done:.1f} / {mb_tot:.1f} MB)...", frac)

        if progress_cb:
            progress_cb("Extracting ffmpeg.exe & ffprobe.exe...", 0.90)

        found_bins: set[str] = set()
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.namelist():
                base = os.path.basename(member).lower()
                if base not in ("ffmpeg.exe", "ffprobe.exe"):
                    continue
                target = ffmpeg_dst if base == "ffmpeg.exe" else ffprobe_dst
                tmp_target = f"{target}.tmp"
                with zf.open(member) as src, open(tmp_target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.replace(tmp_target, target)
                found_bins.add(base)

    if found_bins != {"ffmpeg.exe", "ffprobe.exe"}:
        raise RuntimeError("Downloaded FFmpeg archive did not contain both ffmpeg.exe and ffprobe.exe.")

    if progress_cb:
        progress_cb("FFmpeg ready", 1.0)
    if log_cb:
        log_cb(f"Installed FFmpeg & FFprobe to {dest_dir}", "OK")

    return ffmpeg_dst, ffprobe_dst
