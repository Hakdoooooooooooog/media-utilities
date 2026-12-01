from __future__ import annotations

from datetime import datetime
import os
import subprocess
import sys
import tempfile

from PIL import Image, ImageGrab

from shared.validators import clean_path

VIDEO_EXTS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v",
    ".flv", ".wmv", ".ts", ".m2ts", ".mts", ".mpg", ".mpeg", ".3gp", ".ogv",
}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}
PDF_EXTS = {".pdf"}
DOCX_EXTS = {".docx", ".doc"}

CLIP_DIR = os.path.join(tempfile.gettempdir(), "media_utilities_clip")


def classify_paths(paths: list[str]) -> tuple[list[str], list[str], list[str], list[str]]:
    videos, images, pdfs, docxs = [], [], [], []
    seen: set[str] = set()
    for raw in paths:
        p = clean_path(raw)
        if not p or not os.path.isfile(p):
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


def parse_drop_paths(tk_root, raw_data: str) -> list[str]:
    """Parse tkinterdnd2 drop event data (handles braced paths with spaces)."""
    if not raw_data:
        return []
    try:
        items = list(tk_root.tk.splitlist(raw_data))
    except Exception:
        items = [raw_data]
    cleaned: list[str] = []
    for item in items:
        p = str(item).strip()
        if p.startswith("{") and p.endswith("}"):
            p = p[1:-1]
        if p.startswith("file://"):
            p = p[7:]
            if os.name == "nt" and p.startswith("/"):
                p = p[1:]
        if p and os.path.isfile(p):
            cleaned.append(os.path.abspath(p))
    return cleaned


def grab_clipboard_files() -> tuple[list[str], str | None]:
    """Return (file_paths, note) from clipboard files or a copied bitmap image."""
    try:
        payload = ImageGrab.grabclipboard()
    except Exception:
        return [], None

    if isinstance(payload, list):
        files = [os.path.abspath(p) for p in payload if isinstance(p, str) and os.path.isfile(p)]
        return files, f"Pasted {len(files)} file(s) from clipboard" if files else None

    if isinstance(payload, Image.Image):
        os.makedirs(CLIP_DIR, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        tmp_path = os.path.join(CLIP_DIR, f"clipboard_{stamp}.png")
        payload.save(tmp_path, format="PNG")
        payload.close()
        return [tmp_path], "Pasted image from clipboard"

    return [], None


def copy_image_to_clipboard(image_path: str) -> tuple[bool, str]:
    """Copy an image file to the system clipboard without extra pip packages."""
    abs_path = os.path.abspath(image_path)
    if not os.path.isfile(abs_path):
        return False, "Output image not found."

    if os.name == "nt":
        escaped = abs_path.replace("'", "''")
        ps_cmd = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            f"$img = [System.Drawing.Image]::FromFile('{escaped}'); "
            "[System.Windows.Forms.Clipboard]::SetImage($img); "
            "$img.Dispose()"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps_cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0:
            return True, "Copied output image to clipboard."
        return False, (res.stderr.strip() or "PowerShell clipboard copy failed.")

    if sys.platform == "darwin":
        script = f'set the clipboard to (read (POSIX file "{abs_path}") as «class PNGf»)'
        res = subprocess.run(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        return (res.returncode == 0), ("Copied output image to clipboard." if res.returncode == 0 else res.stderr.strip())

    for cmd in (["wl-copy", "--type", "image/png"], ["xclip", "-selection", "clipboard", "-t", "image/png"]):
        try:
            with open(abs_path, "rb") as f:
                res = subprocess.run(cmd, stdin=f, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if res.returncode == 0:
                return True, "Copied output image to clipboard."
        except FileNotFoundError:
            continue
    return False, "Install wl-copy or xclip to copy images on Linux."


def reveal_in_file_manager(file_path: str | None, fallback_dir: str) -> None:
    """Highlight the exact output file in Explorer/Finder, or open fallback_dir."""
    if file_path and os.path.isfile(file_path):
        abs_file = os.path.abspath(file_path)
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", abs_file])
            return
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", abs_file])
            return
        folder = os.path.dirname(abs_file)
    else:
        folder = os.path.dirname(os.path.abspath(file_path)) if file_path else os.path.abspath(fallback_dir)

    os.makedirs(folder, exist_ok=True)
    if os.name == "nt":
        os.startfile(folder)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", folder])
    else:
        subprocess.Popen(["xdg-open", folder])
