from __future__ import annotations

import os
import sys
import tempfile
from dataclasses import dataclass

APP_DIR_NAME = "MediaUtilities"
POSIX_APP_DIR_NAME = "media-utilities"


def get_install_base_dir() -> str:
    """Returns the executable directory when frozen, or the project root when running from source."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def is_dir_writable_probe(dir_path: str) -> bool:
    """Tests real write permission on dir_path via temp file creation (accurate with Windows NTFS ACLs)."""
    abs_dir = os.path.abspath(dir_path)
    if not os.path.isdir(abs_dir):
        return False
    try:
        with tempfile.NamedTemporaryFile(dir=abs_dir, prefix=".mu_probe_", delete=True):
            return True
    except OSError:
        return False


def get_user_app_data_dir() -> str:
    """Returns the per-user writable application data directory for the current OS."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.abspath(os.path.join(base, APP_DIR_NAME))
    if sys.platform == "darwin":
        return os.path.abspath(os.path.expanduser(f"~/Library/Application Support/{APP_DIR_NAME}"))
    xdg = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.abspath(os.path.join(xdg, POSIX_APP_DIR_NAME))


def get_user_default_output_root() -> str:
    """Returns a user-writable default folder for media outputs when install_dir is read-only."""
    downloads = os.path.join(os.path.expanduser("~"), "Downloads")
    parent = downloads if os.path.isdir(downloads) else os.path.expanduser("~")
    return os.path.abspath(os.path.join(parent, APP_DIR_NAME))


@dataclass(frozen=True)
class AppPaths:
    install_dir: str
    data_dir: str
    config_file: str
    logs_dir: str
    tools_dir: str
    ffmpeg_dir: str
    model_cache_dir: str
    numba_cache_dir: str
    default_compress_dir: str
    default_bg_dir: str
    default_pdf_dir: str
    is_portable: bool


def resolve_app_paths(install_dir: str | None = None) -> AppPaths:
    """
    Smart portable-first path resolver:
    uses install_dir when writable; falls back to per-user app-data + Downloads when read-only.
    """
    base = os.path.abspath(install_dir or get_install_base_dir())
    portable = is_dir_writable_probe(base)

    if portable:
        data_dir = base
        out_root = base
    else:
        data_dir = get_user_app_data_dir()
        out_root = get_user_default_output_root()

    tools_dir = os.path.join(data_dir, "tools")
    return AppPaths(
        install_dir=base,
        data_dir=data_dir,
        config_file=os.path.join(data_dir, "config.json"),
        logs_dir=os.path.join(data_dir, "logs"),
        tools_dir=tools_dir,
        ffmpeg_dir=os.path.join(tools_dir, "ffmpeg"),
        model_cache_dir=os.path.join(data_dir, ".u2net"),
        numba_cache_dir=os.path.join(data_dir, ".numba_cache"),
        default_compress_dir=os.path.join(out_root, "compressed"),
        default_bg_dir=os.path.join(out_root, "bg_removed"),
        default_pdf_dir=os.path.join(out_root, "pdf_out"),
        is_portable=portable,
    )


APP_PATHS: AppPaths = resolve_app_paths()


def get_app_paths() -> AppPaths:
    return APP_PATHS
