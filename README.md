# Media Utilities

A fast, offline-first desktop utility suite built with Python and CustomTkinter for target-size video compression (`MP4`, `MKV`, `MOV`, `WEBM`), local image background removal, and PDF/DOCX document operations.

![Thumbnail](assets/Thumbnail_MediaUtilities.jpg)

[Download Latest Portable Windows Build (.exe)](https://www.google.com/search?q=https://github.com/Hakdoooooooooooog/media-utilities/releases/latest)

## Features

- **On-the-Fly Desktop GUI (`gui.py` + `shared/`):**
  - Switch between **Compress Video**, **Remove BG**, and **PDF Tools** from the header segmented tabs.
  - **Zero-Dialog Input:** Drag and drop files anywhere on the window (auto-switches to the matching tool), press `Ctrl+V` to paste screenshots or copied files from Explorer, or right-click files via **Send to → Media Utilities** (`SendTo_MediaUtilities.bat`).
  - **Keyboard Flow:** `Ctrl+Enter` to run, `Esc` to cancel, `Ctrl+L` to open the popout **Activity Log** modal, `Delete` / `Alt+Up` / `Alt+Down` to manage PDF/image queues.
  - **Sanitized Paths & Custom Output Folders:** Codebase-wide input/output validation (`shared/validators.py`) strips invalid filename characters, filters duplicate/unsupported inputs, checks folder writability before starting jobs, and remembers custom output directories cleanly across new files.
  - **One-Click Output Handoff:** **Reveal Output** highlights the exact generated file in Windows Explorer (or opens the output folder).
  - **Built-In Auto-Updater:** Displays the current version pill in the status bar, checks GitHub Releases on startup or on click, previews formatted Markdown release notes, verifies `.sha256` checksums, and updates portable Windows `.exe` builds in place while preserving `config.json`, `.u2net/`, `tools/`, and all outputs.
  - **Diff-Gated Auto-Save & Profiles:** Persists real configuration changes to `config.json` with reusable presets (`Save`, `New`, `Duplicate`, `Rename`, `Delete`) and a `400ms` JSON-diffed auto-save that ignores ephemeral UI actions (dropping files, clicking PDF page checkboxes, or changing filenames within the same folder).

- **Target-Size Video Compression (`builders/compress_video/compress.py`):**
  - Compresses single videos or multi-file batches (`.mp4`, `.mkv`, `.mov`, `.avi`, `.webm`, `.m4v`, `.flv`, `.wmv`, `.ts`, `.m2ts`, `.mts`, `.mpg`, `.mpeg`, `.3gp`, `.ogv`) to a target file size (MB) with a 5% container overhead buffer.
  - **Adaptive Target Presets & Warnings:** Quick-pick MB preset chips automatically scale to the loaded video's size (e.g., `100 / 250 / 500 / 1000 MB` for 1 GB+ recordings, `8 / 25 / 50 / 100 MB` for smaller clips), and an inline warning alerts you when a tight target or long CPU VP9 encode will take longer.
  - **Multi-Format Output & Advanced Controls:** Choose **Output Format** (`MP4`, `MKV`, `MOV`, or multi-tile VP9+Opus `WEBM`), **Preset**, **Max Height** (`Auto` down to `360p`), **Max FPS** (`Auto (cap 60)`, `Original`, `60`, `30`, `24`), **Audio Bitrate** (`Auto`, `192k`–`48k`, or `Mute` to allocate 100% of the target size to video), **CPU Threads**, and **CPU Utilization** (`Balanced`, `Max Speed`, `Eco / Cool` with Windows process priority management).
  - **Live Telemetry & Optimistic Progress:** Tracks frame-based Pass 1 progress (fixing `0%` stalls in VP9 analysis), weights Pass 1/Pass 2 realistically, and displays live encoding speed (`x`), ETA, and smooth optimistic progress during encoder warmup.
  - **Broad Cross-Platform Playback Hardening:** Automatically enforces even dimensions, square pixel aspect ratio (`setsar=1`), 8-bit `yuv420p` H.264 High profile (or `hvc1`-tagged HEVC), stereo 48 kHz AAC/Opus audio, `+faststart` streaming headers (MP4/MOV), and safe stream mapping that strips embedded cover art, subtitles, and QuickTime timecode tracks.
  - **Resilient Probing & Encoding:** Handles rotated mobile clips, headerless WebM/MKV durations (packet-count fallback), Unicode paths on Windows, and automatically falls back from GPU (`NVENC`, `AMF`, `QSV`) to 2-pass CPU (`libx264`/`libx265`) if a hardware encoder fails on an unusual input.
  - **Auto-Bootstrap on Windows:** Automatically downloads and extracts static `ffmpeg.exe` and `ffprobe.exe` into `tools/ffmpeg/` on first launch if FFmpeg is not installed.
  - Outputs to `compressed/<name>_compressed.<ext>` by default.

- **Local Image Background Removal (`builders/bg_remove/remover.py`):**
  - Runs `u2netp`, `u2net`, and `isnet-general-use` directly through `onnxruntime` for ~1–2s cold-start cutouts without eager `pymatting`/`numba` JIT delays.
  - Lazily loads `rembg` only when **Alpha Matting** is enabled (persisting Numba's JIT cache to `.numba_cache/`), and supports transparent or solid backdrops (`Transparent`, `White`, `Black`, `Green`).
  - Side-by-side **Input → Output** checkerboard preview, multi-image batch queueing, **Paste** from clipboard, and **Copy Result** / **Auto-Copy Result** to clipboard.
  - Caches `.onnx` weights locally in `.u2net/` and saves atomically to `bg_removed/<name>_nobg.png`.

- **PDF & Document Tools (`builders/pdf_tools/pdf_ops.py`):**
  - **Merge PDFs:** Combine multiple PDFs in custom order with a scrollable queue (`↑` / `↓` or `Alt+Up` / `Alt+Down`).
  - **Split / Extract Pages:** Auto-detects page counts, renders async per-page thumbnail cards synced two-way with checkboxes (`All`, `None`, `Odd`, `Even`) and a resizable, zoomable, pannable **Page Inspector** modal. Export selected pages as:
    - **1 PDF** (`<name>_p1-2.pdf`)
    - **Split PDFs** (single `.zip` archive `<name>_split_pdfs.zip` containing one PDF per page)
    - **PNG / JPG** (`150`, `200`, or `300 DPI` via `pypdfium2`, packaged into `<name>_png.zip` or `<name>_jpg.zip`)
  - **Images to PDF:** Visual horizontal thumbnail strip with page order (`Pg 1`, `Pg 2`, ...), single-click selection, `←` / `→` reordering, double-click or **Zoom** button for full-resolution inspection, EXIF orientation correction, and alpha flattening.
  - **PDF to DOCX:** Convert digital PDFs into editable Word documents (`.docx`) offline via `pdf2docx`.
  - **DOCX to PDF:** Convert `.docx` / `.doc` files into PDFs using Microsoft Word on Windows, LibreOffice, or the built-in offline `python-docx` + `PyMuPDF` renderer when neither is installed. Dropping a `.docx` file auto-routes straight to this mode.

## Project Structure

```text
media-utilities/
├── .github/workflows/
│   └── release.yml                 # Tag-driven Windows EXE build & Draft Release CI
├── .u2net/                         # Local ONNX model cache (auto-created, gitignored)
├── .numba_cache/                   # Optional Numba JIT cache for Alpha Matting (gitignored)
├── tools/ffmpeg/                   # Auto-downloaded Windows FFmpeg/FFprobe (gitignored)
├── bg_removed/                     # Default output directory for cutouts
├── compressed/                     # Default output directory for compressed videos
├── pdf_out/                        # Default output directory for PDF/DOCX/ZIP outputs
├── builders/
│   ├── bg_remove/
│   │   ├── __init__.py
│   │   └── remover.py              # Direct ONNX inference & lazy rembg alpha matting
│   ├── compress_video/
│   │   ├── __init__.py
│   │   └── compress.py             # Multi-format compressor (MP4/MKV/MOV/WEBM) + VP9 mt
│   └── pdf_tools/
│       ├── __init__.py
│       └── pdf_ops.py              # Merge, ZIP split/images, images->PDF, PDF<->DOCX
├── shared/
│   ├── panels/
│   │   ├── __init__.py
│   │   ├── bg_panel.py             # Remove BG panel (checkerboard preview & clipboard)
│   │   ├── compress_panel.py       # Compress Video panel (adaptive presets, formats & CPU)
│   │   └── pdf_panel.py            # PDF Tools panel (thumbnails, zoom & PDF<->DOCX)
│   ├── __init__.py
│   ├── config_store.py             # Frozen-safe paths & config.json profile store
│   ├── dropdown_select.py          # Custom dropdown widgets
│   ├── job_footer.py               # Inline action bar, slim status bar & Log modal
│   ├── pdf_preview_modal.py        # Zoomable, pannable PDF & Image Sequence Inspector
│   ├── profile_bar.py              # Slim preset toolbar & CRUD actions
│   ├── quick_io.py                 # Drag-and-drop parsing, clipboard I/O & Explorer reveal
│   ├── tool_bootstrap.py           # Automatic Windows FFmpeg/FFprobe downloader
│   ├── ui_helpers.py               # Hover tooltips & worker log stream
│   ├── ui_styles.py                # Dark slate theme tokens & card helpers
│   ├── updater.py                  # Auto-versioning, GitHub Release checker & self-updater
│   └── validators.py               # Path/filename sanitization & directory writability checks
├── build_exe.ps1                   # One-click PyInstaller build + ZIP + SHA-256 script
├── SendTo_MediaUtilities.bat       # Optional Windows Explorer "Send To" launcher
├── gui.py                          # Main CustomTkinter application entry point
├── requirements.txt                # Python package dependencies
└── README.md
```

## Quick Start (Portable Windows Build)

1. Download `MediaUtilities-win64.zip` from the [Latest Release](https://www.google.com/search?q=https://github.com/Hakdoooooooooooog/media-utilities/releases/latest).
2. Extract the archive to a permanent folder (keep `MediaUtilities.exe` and `_internal/` together).
3. Double-click **`MediaUtilities.exe`**.
   - FFmpeg/FFprobe downloads automatically into `tools/ffmpeg/` on first launch if not already installed.
   - ONNX cutout models download on demand into `.u2net/`.
   - Future updates can be installed directly from the version pill in the bottom-right status bar.

## Run from Source

### Prerequisites

- **Python 3.11 – 3.14** with Tkinter (`python3-tk` on Linux)
- [`uv`](https://docs.astral.sh/uv/) (recommended) or standard `pip`
- **FFmpeg & FFprobe** (auto-downloaded on Windows if missing; on macOS/Linux install via `brew install ffmpeg` or `sudo apt install ffmpeg`)
- **Microsoft Word** (Windows) or **LibreOffice** (optional — **DOCX to PDF** falls back to the built-in offline renderer automatically if neither is installed)

### Setup

```bash
git clone https://github.com/Hakdoooooooooooog/media-utilities.git
cd media-utilities

uv venv
# Windows (PowerShell): .venv\Scripts\Activate.ps1
# Windows (Git Bash):   source .venv/Scripts/activate
# macOS / Linux:        source .venv/bin/activate

uv pip install -r requirements.txt
python gui.py
```

_(Optional Windows Explorer integration: drop a shortcut to `SendTo_MediaUtilities.bat` into `shell:sendto` to send files directly from right-click → **Send to**.)_

## Building the Portable `.exe` & Releasing

### Local Windows Build

```powershell
Unblock-File .\build_exe.ps1
.\build_exe.ps1 -Zip
```

This automatically stamps `shared/_version.py` from the latest Git tag (or `-Version "x.y.z"`), builds `dist\MediaUtilities\MediaUtilities.exe`, and creates `dist\MediaUtilities-win64.zip` + `MediaUtilities-win64.zip.sha256`.

### Automated GitHub Release (CI/CD)

Push a semantic version tag and GitHub Actions (`.github/workflows/release.yml`) automatically stamps the version, builds the Windows `.exe` + ZIP + `.sha256`, and creates a **Draft Release** ready for review:

```bash
git tag -a v1.1.0 -m "Release v1.1.0"
git push origin v1.1.0
```

## CLI & Python Module Usage

### Command-Line Video Compression

```bash
# Compress a video to ~25 MB MP4 using Balanced CPU utilization
python -m builders.compress_video.compress input.mp4 25

# Compress to WebM (VP9 + Opus), cap at 30 fps and 720p, with muted audio
python -m builders.compress_video.compress input.mp4 15 --format webm --max-height 720 --max-fps 30 --mute

# Compress to MKV with GPU acceleration, HEVC, and Max Speed priority
python -m builders.compress_video.compress input.mp4 50 --format mkv --gpu --hevc --utilization "Max Speed"
```

### Python API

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

compress_to_target_size("sample.mp4", target_mb=25, output_format="mp4", max_fps=30, utilization="Balanced", use_gpu=True)
remove_image_background("portrait.jpg", model="u2netp", force=True)
merge_pdfs(["doc1.pdf", "doc2.pdf"], force=True)
split_extract_pdf("report.pdf", page_ranges="1-2, 5", force=True)
split_pdf_to_individual_pdfs("report.pdf", page_ranges="1-3", force=True)  # -> <name>_split_pdfs.zip
pdf_to_images("report.pdf", page_ranges="1-3", image_format="PNG", dpi=200, force=True)  # -> <name>_png.zip
images_to_pdf(["scan1.png", "scan2.png"], force=True)
pdf_to_docx("report.pdf", force=True)
docx_to_pdf("letter.docx", force=True)
```
