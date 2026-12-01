from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime

from PIL import Image, ImageGrab

from shared.constants import DOCX_EXTS, IMAGE_EXTS, PDF_EXTS, VIDEO_EXTS
from shared.logging_setup import get_logger
from shared.security import resolve_system_binary
from shared.validators import clean_path

logger = get_logger(__name__)

CLIP_DIR = os.path.join(tempfile.gettempdir(), "media_utilities_clip")
_SESSION_CLIP_FILES: set[str] = set()
_SESSION_CLIP_LOCK = threading.Lock()


def classify_paths(paths: list[str]) -> tuple[list[str], list[str], list[str], list[str]]:
    videos: list[str] = []
    images: list[str] = []
    pdfs: list[str] = []
    docxs: list[str] = []
    seen: set[str] = set()

    for raw in paths:
        p = clean_path(raw)
        if not p or not os.path.isfile(p):
            continue
        try:
            if os.path.getsize(p) <= 0:
                continue
        except OSError:
            continue
        abs_p = os.path.abspath(p)
        norm = os.path.normcase(abs_p)
        if norm in seen:
            continue
        seen.add(norm)
        ext = os.path.splitext(abs_p)[1].lower()
        if ext in VIDEO_EXTS:
            videos.append(abs_p)
        elif ext in IMAGE_EXTS:
            images.append(abs_p)
        elif ext in PDF_EXTS:
            pdfs.append(abs_p)
        elif ext in DOCX_EXTS:
            docxs.append(abs_p)
    return videos, images, pdfs, docxs


def _fallback_split_drop_items(raw_data: str) -> list[str]:
    """Splits braced or whitespace-delimited drop items safely when Tcl splitlist fails."""
    items: list[str] = []
    buf: list[str] = []
    in_braces = False
    for ch in raw_data:
        if ch == "{" and not in_braces:
            if buf:
                token = "".join(buf).strip()
                if token:
                    items.append(token)
                buf.clear()
            in_braces = True
        elif ch == "}" and in_braces:
            token = "".join(buf).strip()
            if token:
                items.append(token)
            buf.clear()
            in_braces = False
        elif ch.isspace() and not in_braces:
            if buf:
                token = "".join(buf).strip()
                if token:
                    items.append(token)
                buf.clear()
        else:
            buf.append(ch)
    if buf:
        token = "".join(buf).strip()
        if token:
            items.append(token)
    return items


def _decode_drop_uri(item: str) -> str:
    p = clean_path(item)
    if p.startswith("{") and p.endswith("}"):
        p = p[1:-1]
    if p.lower().startswith("file://"):
        parsed = urllib.parse.urlparse(p)
        path_part = urllib.parse.unquote(parsed.path or "")
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            p = f"//{parsed.netloc}{path_part}"
        else:
            if os.name == "nt" and len(path_part) >= 3 and path_part[0] == "/" and path_part[2] == ":":
                path_part = path_part[1:]
            p = path_part
    return clean_path(p)


def parse_drop_paths(tk_root, raw_data: str) -> list[str]:
    """Parses tkinterdnd2 drop event data (handles braced paths, unmatched braces, and file:// URIs)."""
    if not raw_data:
        return []
    try:
        items = list(tk_root.tk.splitlist(raw_data))
    except Exception as exc:
        logger.debug("Tcl splitlist fallback used for drop payload: %s", exc)
        items = _fallback_split_drop_items(raw_data)

    cleaned: list[str] = []
    for item in items:
        p = _decode_drop_uri(str(item))
        if p and os.path.isfile(p):
            cleaned.append(os.path.abspath(p))
    return cleaned


def cleanup_clipboard_temp_files(max_age_hours: float = 24.0, remove_session: bool = False) -> None:
    """Removes session clipboard PNGs and/or stale clipboard images older than max_age_hours."""
    if remove_session:
        with _SESSION_CLIP_LOCK:
            to_remove = list(_SESSION_CLIP_FILES)
            _SESSION_CLIP_FILES.clear()
        for path in to_remove:
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass

    if not os.path.isdir(CLIP_DIR):
        return
    cutoff = time.time() - max(0.0, max_age_hours) * 3600.0
    try:
        for entry in os.scandir(CLIP_DIR):
            if not entry.is_file() or not entry.name.startswith("clipboard_"):
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    os.remove(entry.path)
            except OSError:
                pass
    except OSError:
        pass


def grab_clipboard_files() -> tuple[list[str], str | None]:
    """Returns (file_paths, note) from clipboard files or a copied bitmap image."""
    try:
        payload = ImageGrab.grabclipboard()
    except Exception as exc:
        logger.debug("Clipboard read unavailable: %s", exc)
        return [], None

    if isinstance(payload, list):
        files = [
            os.path.abspath(clean_path(p))
            for p in payload
            if isinstance(p, str) and clean_path(p) and os.path.isfile(clean_path(p))
        ]
        return files, f"Pasted {len(files)} file(s) from clipboard" if files else None

    if isinstance(payload, Image.Image):
        os.makedirs(CLIP_DIR, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        tmp_path = os.path.join(CLIP_DIR, f"clipboard_{stamp}_{os.getpid()}.png")
        try:
            payload.save(tmp_path, format="PNG")
        finally:
            payload.close()
        with _SESSION_CLIP_LOCK:
            _SESSION_CLIP_FILES.add(tmp_path)
        return [tmp_path], "Pasted image from clipboard"

    return [], None


def copy_image_to_clipboard(image_path: str) -> tuple[bool, str]:
    """Copies an image file to the system clipboard safely without script-string interpolation."""
    abs_path = os.path.abspath(clean_path(image_path))
    if not abs_path or not os.path.isfile(abs_path):
        return False, "Output image not found."

    if os.name == "nt":
        ps_bin = resolve_system_binary("powershell.exe")
        ps_cmd = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "$img = $null; "
            "try { "
            "$img = [System.Drawing.Image]::FromFile($env:CLIP_IMG_PATH); "
            "[System.Windows.Forms.Clipboard]::SetImage($img) "
            "} finally { "
            "if ($img -ne $null) { $img.Dispose() } "
            "}"
        )
        env = dict(os.environ)
        env["CLIP_IMG_PATH"] = abs_path
        try:
            res = subprocess.run(
                [ps_bin, "-NoProfile", "-STA", "-Command", ps_cmd],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return False, "Clipboard copy timed out."
        if res.returncode == 0:
            return True, "Copied output image to clipboard."
        return False, (res.stderr.strip() or "PowerShell clipboard copy failed.")

    if sys.platform == "darwin":
        script = (
            "on run argv\n"
            "set the clipboard to (read (POSIX file (item 1 of argv)) as «class PNGf»)\n"
            "end run"
        )
        try:
            res = subprocess.run(
                ["osascript", "-e", script, abs_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
            )
        except subprocess.TimeoutExpired:
            return False, "Clipboard copy timed out."
        return (
            res.returncode == 0,
            ("Copied output image to clipboard." if res.returncode == 0 else res.stderr.strip()),
        )

    for cmd in (["wl-copy", "--type", "image/png"], ["xclip", "-selection", "clipboard", "-t", "image/png"]):
        try:
            with open(abs_path, "rb") as f:
                res = subprocess.run(cmd, stdin=f, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            if res.returncode == 0:
                return True, "Copied output image to clipboard."
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
    return False, "Install wl-copy or xclip to copy images on Linux."


def reveal_in_file_manager(file_path: str | None, fallback_dir: str) -> tuple[bool, str]:
    """Highlights an output file or opens an existing directory without creating arbitrary paths."""
    cleaned_target = clean_path(file_path) if file_path else ""
    cleaned_fallback = clean_path(fallback_dir)

    if cleaned_target and os.path.isfile(cleaned_target):
        abs_file = os.path.abspath(cleaned_target)
        try:
            if os.name == "nt":
                explorer = resolve_system_binary("explorer.exe")
                if '"' in abs_file:
                    raise OSError("Unsupported quote character in file path.")
                # Explorer expects `/select,` unquoted immediately before the quoted target path.
                subprocess.Popen(f'"{explorer}" /select,"{abs_file}"', executable=explorer)
                return True, f"Revealed '{os.path.basename(abs_file)}'."
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-R", abs_file])
                return True, f"Revealed '{os.path.basename(abs_file)}'."
            folder = os.path.dirname(abs_file)
        except OSError as exc:
            logger.warning("Failed to reveal '%s': %s", abs_file, exc)
            return False, f"Could not open file manager: {exc}"
    elif cleaned_target and os.path.isdir(cleaned_target):
        folder = os.path.abspath(cleaned_target)
    else:
        abs_target = os.path.abspath(cleaned_target) if cleaned_target else ""
        abs_fallback = os.path.abspath(cleaned_fallback) if cleaned_fallback else ""
        is_distinct_file_target = bool(
            abs_target
            and os.path.splitext(abs_target)[1]
            and (not abs_fallback or os.path.normcase(abs_target) != os.path.normcase(abs_fallback))
        )
        candidate = os.path.dirname(abs_target) if is_distinct_file_target else ""
        if candidate and os.path.isdir(candidate):
            folder = candidate
        elif abs_fallback and os.path.isdir(abs_fallback):
            folder = abs_fallback
        else:
            return False, "Output folder does not exist yet."

    if not os.path.isdir(folder):
        return False, "Output folder does not exist."

    try:
        if os.name == "nt":
            os.startfile(folder)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", folder])
        else:
            subprocess.Popen(["xdg-open", folder])
        return True, f"Opened '{folder}'."
    except OSError as exc:
        logger.warning("Failed to open folder '%s': %s", folder, exc)
        return False, f"Could not open folder: {exc}"
