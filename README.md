# Media Utilities

Shrink videos to an exact file size, remove image backgrounds, and work with PDFs — all **100% offline** on your PC.

Built to replace bouncing between ad-heavy converter websites, arbitrary file size limits, and waiting on upload/download speeds. Your files never leave your computer.

![Thumbnail](assets/Thumbnail_MediaUtilities.webp)

[Download Latest Portable Windows Build (.exe)](https://github.com/Hakdoooooooooooog/media-utilities/releases/latest)

---

## What It Does

### Compress Video
* **Hit exact file size limits:** Drop a large recording and pick a target size (like `8 MB`, `25 MB`, `50 MB`, or `500 MB`) for Messenger, Discord, or email. Quick-pick buttons adjust automatically based on your video's size.
* **Flexible output & controls:** Export to **MP4**, **MKV**, **MOV**, or **WEBM**, cap resolution (`2160p` down to `360p`) or frame rate (`60` / `30` / `24 fps`), adjust or mute audio, and choose how much CPU power to use (**Balanced**, **Max Speed**, or **Eco / Cool**).
* **Broad device playback:** Outputs standard video and audio streams that play reliably across phones, browsers, Discord, and Windows.
* **Hardware acceleration:** Uses NVIDIA, AMD, or Intel GPU encoding when available and falls back to CPU automatically if needed.

### Remove Background
* **Local AI cutouts:** Remove backgrounds from photos or screenshots offline in seconds with `u2netp`, `u2net`, `isnet-general-use`, or `birefnet-general-lite`, plus optional **Alpha Matting** for finer edges.
* **Fast clipboard workflow:** Press `Ctrl+V` to paste a screenshot straight from your clipboard, preview the **Input → Output** result side by side, and copy the transparent PNG back out in one click.
* **Custom backdrops:** Save with a transparent background or a solid `White`, `Black`, or `Green` backdrop.

### PDF & Document Tools
* **Merge PDFs:** Combine multiple PDFs in any order.
* **Split & Extract Pages:** Pick pages visually from thumbnails (`All`, `None`, `Odd`, `Even`, or click to zoom) and save as a single PDF, a `.zip` of individual PDFs, or a `.zip` of `PNG` / `JPG` images.
* **Images to PDF:** Reorder images visually on a thumbnail strip, zoom to inspect, and pack them into one PDF.
* **PDF ↔ DOCX:** Convert PDFs to editable Word documents, or turn `.docx` files into PDFs (works offline even without Microsoft Word or LibreOffice installed).

---

## Quick Start (Windows)

No installer or setup wizard required:

1. Download `MediaUtilities-win64.zip` from the [Latest Release](https://www.google.com/search?q=https://github.com/Hakdoooooooooooog/media-utilities/releases/latest).
2. Extract the `.zip` into a folder (keep `MediaUtilities.exe` and `_internal/` together).
3. Double-click **`MediaUtilities.exe`**.

**Good to know:**
* **First-run downloads:** FFmpeg (for video) and AI cutout models download automatically the first time you use those tools and stay saved locally.
* **Portable by default:** Settings, caches, and outputs stay right next to `MediaUtilities.exe` (or automatically fall back to your Windows user folders if placed in a read-only directory).
* **Shortcuts & input:** Drag and drop files anywhere on the window (or pass file paths as CLI arguments), press `Ctrl+V` to paste, `Ctrl+Enter` to run, `Esc` to cancel, or `Ctrl+L` to view/filter/export logs.
* **Presets & output:** Save reusable presets (including **Revert**), and click **Reveal Output** after a job finishes to highlight the saved file in File Explorer.
* **Verified updates:** Click the version badge in the bottom-right corner anytime to check for newer releases—downloads are SHA-256 verified before updating in place.

---

## Run from Source (For Developers)

### Requirements
* **Python 3.11 – 3.14** with Tkinter (`python3-tk` on Linux)
* [`uv`](https://docs.astral.sh/uv/) (recommended)
* **FFmpeg & FFprobe** (auto-downloaded on Windows if missing; on macOS/Linux (**not yet supported**) install via `brew install ffmpeg` or `sudo apt install ffmpeg`)

### Setup

```bash
git clone https://github.com/Hakdoooooooooooog/media-utilities.git
cd media-utilities

uv sync --frozen --group dev
uv run python gui.py
```

### Lint & Tests

```bash
uv run ruff check .
uv run pytest -v
```

### Building the Portable `.exe`

```powershell
Unblock-File .\build_exe.ps1
.\build_exe.ps1 -Zip
```

This builds `dist\MediaUtilities\MediaUtilities.exe` along with `dist\MediaUtilities-win64.zip` and its `.sha256` checksum. Pushing a version tag (e.g. `v1.2.1`) triggers `.github/workflows/release.yml` to build and stage a Draft Release on GitHub automatically.

### CLI & Python Usage

```bash
# Compress a video to ~25 MB MP4
python -m builders.compress_video.compress input.mp4 25

# Compress to WebM (720p, 30 fps, muted)
python -m builders.compress_video.compress input.mp4 15 --format webm --max-height 720 --max-fps 30 --mute
```

```python
from builders.bg_remove.remover import remove_image_background
from builders.compress_video.compress import compress_to_target_size
from builders.pdf_tools.pdf_ops import (
    docx_to_pdf,
    images_to_pdf,
    merge_pdfs,
    pdf_to_docx,
    pdf_to_images,
    split_extract_pdf,
    split_pdf_to_individual_pdfs,
)

compress_to_target_size("sample.mp4", target_mb=25, use_gpu=True)
remove_image_background("portrait.jpg", model="u2netp", force=True)
merge_pdfs(["doc1.pdf", "doc2.pdf"], force=True)
split_extract_pdf("report.pdf", page_ranges="1-2, 5", force=True)
split_pdf_to_individual_pdfs("report.pdf", page_ranges="1-3", force=True)
pdf_to_images("report.pdf", page_ranges="1-3", image_format="PNG", dpi=200, force=True)
images_to_pdf(["scan1.png", "scan2.png"], force=True)
pdf_to_docx("report.pdf", force=True)
docx_to_pdf("letter.docx", force=True)
```

---

## Project Structure

```text
media-utilities/
├── .github/workflows/
│   ├── ci.yml                      # PR/push Ruff lint & Pytest checks
│   └── release.yml                 # Tag-driven Windows EXE build & Draft Release
├── assets/                         # App icon (.ico/.png) and README thumbnail (.webp)
├── builders/
│   ├── bg_remove/remover.py        # Background removal (ONNX / rembg)
│   ├── compress_video/compress.py  # Target-size video compression (FFmpeg)
│   └── pdf_tools/pdf_ops.py        # PDF merge, split, image export & DOCX conversion
├── shared/
│   ├── panels/
│   │   ├── base_panel.py           # Shared panel base & removable batch queue list
│   │   ├── bg_panel.py             # Remove BG panel (preview & clipboard)
│   │   ├── compress_panel.py       # Compress Video panel (presets, formats & CPU)
│   │   └── pdf_panel.py            # PDF Tools panel (thumbnails, zoom & PDF↔DOCX)
│   ├── config_store.py             # Saved settings & presets (config.json)
│   ├── constants.py                # Shared enums, codec maps & file extensions
│   ├── dialogs.py                  # Dark-themed modal dialogs
│   ├── job_footer.py               # Run/Cancel controls, progress bar & filterable logs
│   ├── job_runner.py               # Thread-safe background job runner & process cleanup
│   ├── logging_setup.py            # Rotating app.log & UI log queue
│   ├── paths.py                    # Portable-first storage & writability fallback
│   ├── pdf_preview_modal.py        # Zoomable page & image preview window
│   ├── profile_bar.py              # Preset selector, Revert & CRUD actions
│   ├── quick_io.py                 # Drag-and-drop, clipboard I/O & Explorer reveal
│   ├── security.py                 # Host allowlist, SHA-256 verification & safe ZIP extract
│   ├── tool_bootstrap.py           # Auto-downloads verified FFmpeg on Windows
│   ├── ui_helpers.py               # Hover tooltips & stream helpers
│   ├── ui_styles.py                # Dark slate theme tokens & card helpers
│   ├── updater.py                  # In-app update dialog & release notes viewer
│   ├── updater_core.py             # GitHub Release checker & verified self-updater
│   ├── validators.py               # Path/filename sanitization & directory checks
│   └── version.py                  # App version lookup & SemVer comparison
├── tests/                          # Pytest unit test suite
├── build_exe.ps1                   # Local PyInstaller build script
├── gui.py                          # Main desktop app
├── pyproject.toml                  # Project metadata, Ruff & Pytest config
├── requirements.txt                # Runtime dependencies
└── uv.lock                         # Locked dependency graph
```
