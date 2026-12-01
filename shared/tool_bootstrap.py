from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import threading
import zipfile
from collections.abc import Callable

from shared.constants import GITHUB_REPO
from shared.logging_setup import get_logger
from shared.paths import APP_PATHS
from shared.security import download_file_verified
from shared.version import get_app_version

logger = get_logger(__name__)

FFMPEG_PINNED_VERSION = "9.1"
FFMPEG_WIN_ZIP_URL = (
    f"https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-{FFMPEG_PINNED_VERSION}-essentials_build.zip"
)
FFMPEG_WIN_ZIP_SHA256 = "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd"
FFMPEG_ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "www.gyan.dev",
        "gyan.dev",
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
MAX_FFMPEG_ZIP_BYTES = 200 * 1024 * 1024
MAX_FFMPEG_BIN_BYTES = 300 * 1024 * 1024


def _extract_ffmpeg_binaries(zip_path: str, tmp_dir: str) -> dict[str, str]:
    extracted: dict[str, str] = {}
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                continue
            base = os.path.basename(info.filename).lower()
            if base not in ("ffmpeg.exe", "ffprobe.exe"):
                continue
            out_tmp = os.path.join(tmp_dir, base)
            written = 0
            with zf.open(info, "r") as src, open(out_tmp, "wb") as dst:
                while True:
                    chunk = src.read(256 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_FFMPEG_BIN_BYTES:
                        raise ValueError(f"Extracted '{base}' exceeds size limit.")
                    dst.write(chunk)
            extracted[base] = out_tmp

    if set(extracted.keys()) != {"ffmpeg.exe", "ffprobe.exe"}:
        raise RuntimeError("Downloaded FFmpeg archive did not contain both ffmpeg.exe and ffprobe.exe.")
    return extracted


def download_windows_ffmpeg(
    dest_dir: str = APP_PATHS.ffmpeg_dir,
    progress_cb: Callable[[str, float], None] | None = None,
    log_cb: Callable[[str, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[str, str]:
    """Downloads pinned Gyan.dev static Windows FFmpeg build, verifies SHA-256, and installs atomically."""
    if os.name != "nt":
        raise RuntimeError(
            "Automatic FFmpeg download is configured for Windows. "
            "On macOS/Linux, install via 'brew install ffmpeg' or 'sudo apt install ffmpeg'."
        )

    os.makedirs(dest_dir, exist_ok=True)
    ffmpeg_dst = os.path.join(dest_dir, "ffmpeg.exe")
    ffprobe_dst = os.path.join(dest_dir, "ffprobe.exe")

    msg = f"FFmpeg not found locally. Downloading pinned FFmpeg {FFMPEG_PINNED_VERSION}..."
    logger.info(msg)
    if log_cb:
        log_cb(msg, "INFO")
    if progress_cb:
        progress_cb("Downloading FFmpeg...", 0.02)

    headers = {"User-Agent": f"MediaUtilities/{get_app_version()} (+https://github.com/{GITHUB_REPO})"}

    with tempfile.TemporaryDirectory(prefix="media_util_ffmpeg_") as tmp_dir:
        zip_path = os.path.join(tmp_dir, "ffmpeg-essentials.zip")

        def _dl_prog(dl_msg: str, frac: float) -> None:
            if progress_cb:
                progress_cb(dl_msg, min(max(frac, 0.0), 1.0) * 0.85)

        download_file_verified(
            FFMPEG_WIN_ZIP_URL,
            zip_path,
            allowed_hosts=FFMPEG_ALLOWED_HOSTS,
            max_bytes=MAX_FFMPEG_ZIP_BYTES,
            timeout=60,
            expected_sha256=FFMPEG_WIN_ZIP_SHA256,
            headers=headers,
            cancel_event=cancel_event,
            progress_cb=_dl_prog,
            label="Downloading FFmpeg",
        )

        if progress_cb:
            progress_cb("Extracting ffmpeg.exe & ffprobe.exe...", 0.90)

        extracted = _extract_ffmpeg_binaries(zip_path, tmp_dir)

        staged: list[tuple[str, str]] = []
        try:
            for name, target in (("ffmpeg.exe", ffmpeg_dst), ("ffprobe.exe", ffprobe_dst)):
                tmp_target = f"{target}.tmp.{os.getpid()}"
                shutil.copyfile(extracted[name], tmp_target)
                staged.append((tmp_target, target))
            for tmp_target, target in staged:
                os.replace(tmp_target, target)
        except BaseException:
            for tmp_target, _ in staged:
                if os.path.exists(tmp_target):
                    with contextlib.suppress(OSError):
                        os.remove(tmp_target)
            raise

    if progress_cb:
        progress_cb("FFmpeg ready", 1.0)
    ok_msg = f"Installed verified FFmpeg {FFMPEG_PINNED_VERSION} to {dest_dir}"
    logger.info(ok_msg)
    if log_cb:
        log_cb(ok_msg, "OK")

    return ffmpeg_dst, ffprobe_dst
