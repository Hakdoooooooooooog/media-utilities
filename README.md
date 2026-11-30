# Media Utilities

A local desktop utility suite built with Python and CustomTkinter for target-size MP4 video compression and offline image background removal.

## Features

- **Unified Desktop GUI (`gui.py`):**
  - Switch seamlessly between **Compress Video** and **Remove BG** modes from a single interface.
  - Persistent user settings and custom profiles saved automatically to `config.json`.
  - Background worker threading with live progress bar, theme status states, hover tooltips, and an Activity Log.
- **Target-Size MP4 Compression (`builders/compress_video/compress.py`):**
  - Compresses videos to a specific target file size (MB) with a 5% container overhead buffer.
  - Supports CPU (`libx264`, `libx265`) and automatic hardware encoder detection (`NVENC`, `AMF`, `QSV`).
  - Live bitrate and resolution estimation before encoding, with optional max-height cap, auto-downscaling, and CPU thread limits.
  - Outputs to `compressed/<name>_compressed.mp4` by default.
- **Local Image Background Removal (`builders/bg_remove/remover.py`):**
  - Removes backgrounds locally using `rembg` and `Pillow` with lazy model loading for fast application startup.
  - Supports `u2netp`, `u2net`, and `isnet-general-use` models, optional alpha matting, and transparent or solid-color backdrops (`Transparent`, `White`, `Black`, `Green`).
  - Caches downloaded `.onnx` model weights inside the project folder (`.u2net/`) rather than the user home directory.
  - Outputs atomically to `bg_removed/<name>_nobg.png` by default.

## Project Structure

```text
utilities/
├── .u2net/                         # Project-local ONNX model cache (auto-created, gitignored)
├── bg_removed/                     # Default output directory for background-removed images
├── compressed/                     # Default output directory for compressed MP4 videos
├── builders/
│   ├── bg_remove/
│   │   ├── __init__.py
│   │   └── remover.py              # Image background removal worker & session cache
│   └── compress_video/
│       ├── __init__.py
│       └── compress.py             # Target-size MP4 compressor & FFmpeg probing
├── shared/
│   ├── __init__.py
│   ├── config_store.py             # Persistent settings & profile management (config.json)
│   └── ui_helpers.py               # Hover tooltips, log stream & theme constants
├── .gitignore
├── config.json                     # Auto-generated user settings & profiles (gitignored)
├── gui.py                          # Main CustomTkinter application entry point
├── README.md
└── requirements.txt                # Python package dependencies
```

## Prerequisites

- **Python 3.11 – 3.14** (or compatible `onnxruntime` environment)
- **FFmpeg & FFprobe** installed and available in your system `PATH` (required for video probing and compression)
- [`uv`](https://docs.astral.sh/uv/) (recommended) or standard `pip`

## Setup & Installation

1. **Navigate to the project directory:**

   ```bash
   cd utilities
   ```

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

## Sample Usage

### 1. Launch the Unified GUI

```bash
python gui.py
```

#### Video Compression Workflow

1. Select **Compress Video** in the top mode switcher.
2. Click **Browse** to pick an input video (`.mp4`, `.mkv`, `.mov`, `.avi`, `.webm`). The output defaults to `compressed/<name>_compressed.mp4`.
3. Enter a **Target Size (MB)** (e.g., `25` or `85`) and review the **Estimated Output** bitrate and resolution readout.
4. Expand **More Options** to configure **Preset** (`fast`, `medium`, `slow`), **Max Height** (`1080`, `720`, `480`), **CPU Threads**, **Use GPU**, **HEVC / H.265**, **Auto Downscale**, or **Force**.
5. Click **Compress**.

#### Background Removal Workflow

1. Select **Remove BG** in the top mode switcher.
2. Click **Browse** to select an image (`.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`, `.tiff`). The output defaults to `bg_removed/<name>_nobg.png`.
3. Select a **Model** (`u2netp` for fast cutouts, `u2net` or `isnet-general-use` for finer detail) and **Backdrop** (`Transparent`, `White`, `Black`, or `Green`).
4. Optionally enable **Alpha Matting** for hair/fur edge refinement or **Force Overwrite**.
5. Click **Remove BG**. Model weights download automatically into `.u2net/` on first run.

#### Profiles & Auto-Save

- Any setting change auto-saves to `config.json` and reloads on next launch.
- Use **Save**, **Save As**, and **Delete** in the **Profile** bar to manage reusable presets (e.g., `Discord 25MB`, `Product Cutout`).

---

### 2. Command-Line Usage (`compress.py`)

You can run the video compressor directly from the terminal without opening the GUI:

```bash
# Compress a video to ~25 MB using default CPU settings
python -m builders.compress_video.compress input.mp4 25

# Compress with GPU acceleration, HEVC, and a 720p cap
python -m builders.compress_video.compress input.mp4 50 --gpu --hevc --max-height 720

# Specify an explicit output file and overwrite if already smaller than target
python -m builders.compress_video.compress input.mp4 15 -o compressed/clip_15mb.mp4 --force
```

---

### 3. Python Module Usage

You can also import either utility directly in your own scripts:

```python
from builders.compress_video.compress import compress_to_target_size
from builders.bg_remove.remover import remove_image_background

# Compress a video to 50 MB
compressed_file = compress_to_target_size(
    input_path="sample.mp4",
    target_mb=50,
    preset="medium",
    use_gpu=True,
    use_hevc=True,
)

# Remove background with a transparent output
cutout_file = remove_image_background(
    input_path="portrait.jpg",
    model="u2netp",
    bg_color=None,  # None = Transparent; or "White", "#ffffff", etc.
    force=True,
)
```
