from __future__ import annotations

from collections.abc import Callable
import io
import os
import shutil
import tempfile
from typing import TYPE_CHECKING, Any
import urllib.request

from shared.config_store import BASE_DIR

if TYPE_CHECKING:
    from PIL import Image

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff"}
BG_MODELS = ["u2netp", "u2net", "isnet-general-use"]
MODEL_CACHE_DIR = os.path.join(BASE_DIR, ".u2net")
NUMBA_CACHE_DIR = os.path.join(BASE_DIR, ".numba_cache")

# Exact preprocessing specs matching rembg's U2Net / ISNet sessions
_MODEL_SPECS: dict[str, dict[str, Any]] = {
    "u2netp": {
        "url": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx",
        "size": (320, 320),
        "mean": (0.485, 0.456, 0.406),
        "std": (0.229, 0.224, 0.225),
    },
    "u2net": {
        "url": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net.onnx",
        "size": (320, 320),
        "mean": (0.485, 0.456, 0.406),
        "std": (0.229, 0.224, 0.225),
    },
    "isnet-general-use": {
        "url": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/isnet-general-use.onnx",
        "size": (1024, 1024),
        "mean": (0.5, 0.5, 0.5),
        "std": (1.0, 1.0, 1.0),
    },
}

_ORT_SESSION_CACHE: dict[str, Any] = {}
_REMBG_SESSION_CACHE: dict[str, Any] = {}


def _resolve_model_path(
    model_name: str, progress_callback: Callable[[str, float], None] | None = None
) -> str:
    """Finds an existing .onnx weight file or downloads it directly with live progress."""
    os.makedirs(MODEL_CACHE_DIR, exist_ok=True)
    candidates = [
        os.path.join(MODEL_CACHE_DIR, f"{model_name}.onnx"),
        os.path.join(MODEL_CACHE_DIR, "models", model_name, f"{model_name}.onnx"),
    ]
    for path in candidates:
        if os.path.isfile(path) and os.path.getsize(path) > 1024:
            return path

    dest_path = candidates[0]
    url = _MODEL_SPECS[model_name]["url"]
    print(f"Downloading model '{model_name}'...")
    if progress_callback is not None:
        progress_callback(f"Downloading {model_name}...", 0.05)

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "MediaUtilities/1.0 (+https://github.com/Hakdoooooooooooog/media-utilities)"},
    )
    tmp_path = f"{dest_path}.tmp"
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, open(tmp_path, "wb") as out_f:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out_f.write(chunk)
                done += len(chunk)
                if progress_callback is not None and total > 0:
                    mb_done = done / (1024 * 1024)
                    mb_tot = total / (1024 * 1024)
                    frac = 0.05 + min(done / total, 1.0) * 0.35
                    progress_callback(f"Downloading {model_name} ({mb_done:.1f}/{mb_tot:.1f} MB)...", frac)
        os.replace(tmp_path, dest_path)
    except BaseException:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise

    return dest_path


def _get_ort_session(
    model_name: str, progress_callback: Callable[[str, float], None] | None = None
):
    """Loads an ONNX Runtime session directly (bypasses slow rembg/pymatting/numba import)."""
    session = _ORT_SESSION_CACHE.get(model_name)
    if session is not None:
        return session

    model_path = _resolve_model_path(model_name, progress_callback)
    if progress_callback is not None:
        progress_callback(f"Loading model ({model_name})...", 0.45)

    import onnxruntime as ort

    sess_opts = ort.SessionOptions()
    sess_opts.log_severity_level = 3
    providers = ["CPUExecutionProvider"]
    session = ort.InferenceSession(model_path, sess_options=sess_opts, providers=providers)
    _ORT_SESSION_CACHE[model_name] = session
    return session


def _predict_cutout_fast(
    src_img: "Image.Image",
    model_name: str,
    progress_callback: Callable[[str, float], None] | None = None,
) -> "Image.Image":
    """Fast direct ONNX inference (typically <1.5s cold start, no numba/pymatting JIT)."""
    import numpy as np
    from PIL import Image, ImageOps

    session = _get_ort_session(model_name, progress_callback)
    spec = _MODEL_SPECS[model_name]

    if progress_callback is not None:
        progress_callback("Removing background...", 0.65)

    oriented = ImageOps.exif_transpose(src_img)
    rgba_src = oriented.convert("RGBA")
    rgb = oriented.convert("RGB").resize(spec["size"], Image.Resampling.LANCZOS)

    arr = np.asarray(rgb, dtype=np.float32)
    max_val = float(np.max(arr))
    if max_val > 0.0:
        arr /= max_val

    mean = np.array(spec["mean"], dtype=np.float32)
    std = np.array(spec["std"], dtype=np.float32)
    arr = (arr - mean) / std
    inp = arr.transpose((2, 0, 1))[np.newaxis, :, :, :].astype(np.float32)

    input_name = session.get_inputs()[0].name
    ort_outs = session.run(None, {input_name: inp})
    pred = np.asarray(ort_outs[0], dtype=np.float32)[:, 0, :, :]

    ma = float(np.max(pred))
    mi = float(np.min(pred))
    denom = ma - mi
    pred = (pred - mi) / denom if denom > 1e-8 else np.zeros_like(pred)
    mask_arr = np.clip(pred * 255.0, 0, 255).astype(np.uint8).squeeze()

    mask = Image.fromarray(mask_arr, mode="L").resize(rgba_src.size, Image.Resampling.LANCZOS)
    cutout = Image.new("RGBA", rgba_src.size, (0, 0, 0, 0))
    cutout.paste(rgba_src, (0, 0), mask)
    return cutout


def _predict_cutout_alpha_matting(
    src_img: "Image.Image",
    model_name: str,
    progress_callback: Callable[[str, float], None] | None = None,
) -> "Image.Image":
    """Fallback to rembg only when Alpha Matting is explicitly enabled (caches Numba JIT)."""
    os.makedirs(MODEL_CACHE_DIR, exist_ok=True)
    os.makedirs(NUMBA_CACHE_DIR, exist_ok=True)
    os.environ["U2NET_HOME"] = MODEL_CACHE_DIR
    os.environ["NUMBA_CACHE_DIR"] = NUMBA_CACHE_DIR

    if progress_callback is not None:
        progress_callback("Loading alpha matting engine (first run may take ~1 min)...", 0.2)

    from PIL import Image, ImageOps
    from rembg import new_session, remove

    session = _REMBG_SESSION_CACHE.get(model_name)
    if session is None:
        session = new_session(model_name)
        _REMBG_SESSION_CACHE[model_name] = session

    if progress_callback is not None:
        progress_callback("Refining edges with alpha matting...", 0.55)

    rgba_src = ImageOps.exif_transpose(src_img).convert("RGBA")
    raw_cutout = remove(rgba_src, session=session, alpha_matting=True)
    if isinstance(raw_cutout, Image.Image):
        return raw_cutout.convert("RGBA")
    if isinstance(raw_cutout, (bytes, bytearray)):
        with Image.open(io.BytesIO(raw_cutout)) as img:
            return img.convert("RGBA")
    return Image.fromarray(raw_cutout).convert("RGBA")


def build_bg_output_path(
    input_abs: str, output_path: str | None, output_dir: str
) -> str:
    """Returns explicit output PNG path or <output_dir>/<name>_nobg.png."""
    if output_path:
        base, ext = os.path.splitext(os.path.abspath(output_path))
        return f"{base}{ext.lower() or '.png'}"

    stem = os.path.splitext(os.path.basename(input_abs))[0]
    os.makedirs(output_dir, exist_ok=True)
    return os.path.abspath(os.path.join(output_dir, f"{stem}_nobg.png"))


def remove_image_background(
    input_path: str,
    output_path: str | None = None,
    output_dir: str = "bg_removed",
    model: str = "u2netp",
    alpha_matting: bool = False,
    bg_color: str | None = None,
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
) -> str:
    """Removes the background from an image and saves the result atomically."""
    input_abs = os.path.abspath(input_path)
    if not os.path.isfile(input_abs):
        raise FileNotFoundError(f"Input file not found: {input_path}")

    ext = os.path.splitext(input_abs)[1].lower()
    if ext not in SUPPORTED_IMAGE_EXTS:
        raise ValueError(f"Unsupported image format '{ext}'.")

    if model not in BG_MODELS:
        raise ValueError(f"Unknown model '{model}'. Choose from: {', '.join(BG_MODELS)}")

    output_abs = build_bg_output_path(input_abs, output_path, output_dir)
    if os.path.normcase(input_abs) == os.path.normcase(output_abs):
        raise ValueError("Output path cannot match the input path.")

    if os.path.exists(output_abs) and not force:
        raise FileExistsError(
            f"Output already exists: '{output_abs}'. Enable Force to overwrite."
        )

    dest_dir = os.path.dirname(output_abs)
    if dest_dir:
        os.makedirs(dest_dir, exist_ok=True)

    from PIL import Image, ImageColor

    with Image.open(input_abs) as src_img:
        if alpha_matting:
            cutout = _predict_cutout_alpha_matting(src_img, model, progress_callback)
        else:
            cutout = _predict_cutout_fast(src_img, model, progress_callback)

        if bg_color and bg_color.strip().lower() not in ("", "none", "transparent"):
            if progress_callback is not None:
                progress_callback("Compositing background...", 0.85)
            rgb = ImageColor.getrgb(bg_color.strip())
            backdrop = Image.new("RGBA", cutout.size, (*rgb, 255))
            final_img = Image.alpha_composite(backdrop, cutout)
        else:
            final_img = cutout

        out_ext = os.path.splitext(output_abs)[1].lower() or ".png"
        fd, temp_path = tempfile.mkstemp(suffix=out_ext, dir=dest_dir or ".")
        os.close(fd)
        try:
            if out_ext in (".jpg", ".jpeg"):
                final_img.convert("RGB").save(temp_path, quality=95)
            else:
                final_img.save(temp_path, format="PNG")
            os.replace(temp_path, output_abs)
        except BaseException:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    print(f"Saved: '{output_abs}' ({out_kb:.1f} KB)")
    return output_abs