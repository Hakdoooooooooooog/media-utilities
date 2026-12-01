# Media Utilities

A local desktop utility suite built with Python and CustomTkinter for target-size MP4 video compression, offline image background removal, and PDF document/image operations.

## Features

- **Modular Desktop GUI (`gui.py` + `shared/`):**
  - Switch between **Compress Video**, **Remove BG**, and **PDF Tools** from the **MODE** dropdown (click to open, `Up` / `Down` + `Enter` to pick, `Esc` to close).
  - Compact, text-only file details (size, duration, resolution, page count) instead of thumbnail previews.
  - Drag and drop files onto the window (`tkinterdnd2`), paste files or images from the clipboard (`Ctrl+V`), or pass file paths on the command line (including via `SendTo_MediaUtilities.bat`).
  - Keyboard shortcuts: `Ctrl+Enter` to run, `Esc` to cancel an active job, `Ctrl+V` to paste, `Ctrl+L` to open the Activity Log modal.
  - Persistent user settings and profiles (`Save`, `New`, `Duplicate`, `Rename`, `Delete`) with live `Saved` / `● Modified` status and auto-save to `config.json`.
  - Background worker threading with live progress bar, completion/error theme states, **Reveal Output** in the file manager, hover tooltips, and a popout Activity Log (`Copy All` / `Clear`).
- **Target-Size MP4 Compression (`builders/compress_video/compress.py`):**
  - Compresses videos to a specific target file size (MB) with a 5% container overhead buffer.
  - Supports CPU (`libx264`, `libx265`) and automatic hardware encoder detection (`NVENC`, `AMF`, `QSV`).
  - Live bitrate and resolution estimation before encoding, with optional max-height cap, auto-downscaling, and CPU thread limits.
  - Outputs to `compressed/<name>_compressed.mp4` by default.
- **Local Image Background Removal (`builders/bg_remove/remover.py`):**
  - Removes backgrounds locally using `rembg` and `Pillow` with lazy model loading for fast application startup.
  - Supports batch queues, **Copy Result** / **Auto-Copy Result** to the clipboard, `u2netp`, `u2net`, and `isnet-general-use` models, optional alpha matting, and transparent or solid-color backdrops (`Transparent`, `White`, `Black`, `Green`).
  - Caches downloaded `.onnx` model weights inside the project folder (`.u2net/`) rather than the user home directory.
  - Outputs atomically to `bg_removed/<name>_nobg.png` by default.
- **PDF Tools (`builders/pdf_tools/pdf_ops.py`):**
  - **Merge PDFs:** Combine multiple PDF files in custom order (`Up` / `Down`) into a single PDF.
  - **Split / Extract Pages:** Extract specific 1-based pages or ranges (e.g., `1-3, 5, 8-10`) into a new PDF.
  - **Images to PDF:** Convert one or more images (`.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`, `.tiff`) into a multi-page PDF with EXIF orientation correction and alpha flattening.
  - Outputs atomically to `pdf_out/` by default.

## Project Structure

```text
utilities/
├── .u2net/                         # Project-local ONNX model cache (auto-created, gitignored)
├── bg_removed/                     # Default output directory for background-removed images
├── compressed/                     # Default output directory for compressed MP4 videos
├── pdf_out/                        # Default output directory for generated PDFs
├── builders/
│   ├── bg_remove/
│   │   ├── __init__.py
│   │   └── remover.py              # Image background removal worker & session cache
│   ├── compress_video/
│   │   ├── __init__.py
│   │   └── compress.py             # Target-size MP4 compressor & FFmpeg probing
│   └── pdf_tools/
│       ├── __init__.py
│       └── pdf_ops.py              # PDF merge, page range extraction & image-to-PDF
├── shared/
│   ├── panels/
│   │   ├── __init__.py
│   │   ├── bg_panel.py             # Remove BG UI panel
│   │   ├── compress_panel.py       # Compress Video UI panel
│   │   └── pdf_panel.py            # PDF Tools UI panel
│   ├── __init__.py
│   ├── config_store.py             # Persistent settings & profile management (config.json)
│   ├── dropdown_select.py          # SelectDropdown (single-select) & CheckDropdown (multi-select)
│   ├── job_footer.py               # Run/Cancel/Reveal Output/Logs controls & popout log modal
│   ├── profile_bar.py              # Profile selector & CRUD actions
│   ├── quick_io.py                 # Drag-and-drop parsing, clipboard IO & file manager reveal
│   ├── tool_bootstrap.py           # Windows FFmpeg/FFprobe auto-download helper
│   ├── ui_helpers.py               # Hover tooltips & log stream
│   └── ui_styles.py                # Theme colors, tuple font specs & card helpers
├── .gitignore
├── build_exe.ps1                   # PyInstaller script for portable Windows .exe (-Zip optional)
├── config.json                     # Auto-generated user settings & profiles (gitignored)
├── gui.py                          # Main CustomTkinter application entry point
├── README.md
├── requirements.txt                # Python package dependencies
└── SendTo_MediaUtilities.bat       # Windows shell:sendto launcher
```

## Prerequisites

- **Python 3.11 – 3.14** with Tkinter (bundled with the python.org installers; on Linux install `python3-tk`)
- **FFmpeg & FFprobe** installed and available in your system `PATH` (required for video probing and compression). On Windows, if missing at startup, the app can auto-download them locally; otherwise install with `winget install Gyan.FFmpeg`, `brew install ffmpeg`, or `sudo apt install ffmpeg`
- [`uv`](https://docs.astral.sh/uv/) (recommended) or standard `pip`
- Internet access on first use of **Remove BG** (downloads the selected model into `.u2net/`)

## Setup & Installation

1. **Clone the repository and enter the project directory:**

   ```bash
   git clone https://github.com/Hakdoooooooooooog/media-utilities.git
   cd media-utilities
   ```

   _(If you already have the repo, just `cd` into the folder containing `gui.py`.)_

2. **Create and activate a virtual environment:**
   - **Using `uv` (recommended):**

     ```bash
     uv venv
     ```

   - **Using standard `python`:**

     ```bash
     python -m venv .venv
     ```

   Activate the virtual environment:
   - **Git Bash / UCRT64 (Windows):**

     ```bash
     source .venv/Scripts/activate
     ```

   - **Command Prompt (`cmd`):**

     ```cmd
     .venv\Scripts\activate
     ```

   - **PowerShell:**

     ```powershell
     .venv\Scripts\Activate.ps1
     ```

   - **macOS / Linux:**

     ```bash
     source .venv/bin/activate
     ```

3. **Install dependencies from `requirements.txt`:**

   ```bash
   uv pip install -r requirements.txt
   ```

   _(Or `pip install -r requirements.txt` if using standard `pip`.)_

4. **Verify FFmpeg is available:**

   ```bash
   ffmpeg -version
   ffprobe -version
   ```

5. **Launch the app** (activation is optional if you call the venv interpreter directly):

   ```bash
   python gui.py
   ```

   - **Windows, no activation:** `.venv\Scripts\python.exe gui.py`
   - **macOS / Linux, no activation:** `.venv/bin/python gui.py`

   On first launch, `config.json` is created automatically with a `Default` profile.

6. **Optional Windows integration & portable `.exe` build:**
   - **Send To menu:** Copy `SendTo_MediaUtilities.bat` (or a shortcut to it) into `shell:sendto` (update `REPO_DIR` if using a shortcut outside the repo) to send files directly from Explorer.
   - **Portable `.exe`:** From PowerShell, run `.\build_exe.ps1` (or `.\build_exe.ps1 -Zip`). From Git Bash / UCRT64, run `powershell -ExecutionPolicy Bypass -File ./build_exe.ps1` (add `-Zip` to also create `dist\MediaUtilities-win64.zip`).
   - **GitHub Actions CI/CD:** Pushing to `main` or opening a PR builds `MediaUtilities-win64.zip` + `.sha256` as a workflow artifact via [`.github/workflows/build-release.yml`](.github/workflows/build-release.yml). Pushing a `v*` tag (e.g. `git tag v1.0.0 && git push origin v1.0.0`) publishes them to a GitHub Release.

## Sample Usage

### 1. Launch the Unified GUI

Run `python gui.py` (see [Setup](#setup--installation) step 5).

#### Video Compression Workflow

1. Select **Compress Video** in the **MODE** dropdown.
2. Click **Browse** to pick an input video (`.mp4`, `.mkv`, `.mov`, `.avi`, `.webm`). The output defaults to `compressed/<name>_compressed.mp4`.
3. Enter a **Target Size (MB)** (e.g., `25` or `85`) and review the **Estimated Output** bitrate and resolution readout.
4. Expand **More Options** to configure **Preset** (`fast`, `medium`, `slow`), **Max Height** (`1080`, `720`, `480`), **CPU Threads**, **Use GPU**, **HEVC / H.265**, **Auto Downscale**, or **Force**.
5. Click **Compress**.

#### Background Removal Workflow

1. Select **Remove BG** in the **MODE** dropdown.
2. Click **Browse**, drop image(s) onto the window, or press `Ctrl+V` to queue images (`.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`, `.tiff`). The output defaults to `bg_removed/<name>_nobg.png`.
3. Select a **Model** (`u2netp` for fast cutouts, `u2net` or `isnet-general-use` for finer detail) and **Backdrop** (`Transparent`, `White`, `Black`, or `Green`).
4. Optionally enable **Alpha Matting**, **Auto-Copy Result** (clipboard), or **Force Overwrite**, or click **Copy Result** after processing.
5. Click **Remove BG**. Model weights download automatically into `.u2net/` on first run.

#### PDF Tools Workflow

1. Select **PDF Tools** in the **MODE** dropdown.
2. Choose an **Operation** (**Merge PDFs**, **Split / Extract Pages**, or **Images to PDF**).
3. Add files using the list buttons, reorder items with **Up** / **Down** (for merging or image-to-PDF), and enter **Pages to Extract** (e.g., `1-3, 5`) when splitting/extracting.
4. Click **Run PDF Tool** to save into `pdf_out/` (or a custom **Save As** path).

#### Profiles & Auto-Save

- Any setting change auto-saves to `config.json` and reloads on next launch.
- Use **Save**, **New**, **Duplicate**, **Rename**, and **Delete** in the **Profile** bar to manage reusable presets across tools. `Default` cannot be renamed or deleted.
- The status next to the profile menu shows `Saved` when settings match the profile and `● Modified` when they differ. Press **Save** to overwrite the profile.

### 2. Command-Line Usage (`compress.py`)

```bash
# Compress a video to ~25 MB using default CPU settings
python -m builders.compress_video.compress input.mp4 25

# Compress with GPU acceleration, HEVC, and a 720p cap
python -m builders.compress_video.compress input.mp4 50 --gpu --hevc --max-height 720

# Specify an explicit output file and overwrite if already smaller than target
python -m builders.compress_video.compress input.mp4 15 -o compressed/clip_15mb.mp4 --force
```

### 3. Python Module Usage

```python
from builders.bg_remove.remover import remove_image_background
from builders.compress_video.compress import compress_to_target_size
from builders.pdf_tools.pdf_ops import images_to_pdf, merge_pdfs, split_extract_pdf

# Compress a video to 50 MB
compress_to_target_size(
    input_path="sample.mp4",
    target_mb=50,
    preset="medium",
    use_gpu=True,
    use_hevc=True,
)

# Remove background with a transparent output
remove_image_background(
    input_path="portrait.jpg",
    model="u2netp",
    bg_color=None,
    force=True,
)

# Merge PDFs, extract page ranges, or convert images to PDF
merge_pdfs(["doc1.pdf", "doc2.pdf"], force=True)
split_extract_pdf("report.pdf", page_ranges="1-2, 5", force=True)
images_to_pdf(["scan1.png", "scan2.png"], force=True)
```
