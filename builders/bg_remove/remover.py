from __future__ import annotations

import contextlib
import ctypes
import gc
import math
import os
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from shared.constants import BG_MODELS, GITHUB_ALLOWED_HOSTS, GITHUB_REPO, IMAGE_EXTS
from shared.job_runner import JobCancelledError
from shared.logging_setup import get_logger
from shared.paths import APP_PATHS
from shared.security import download_file_verified, verify_file_digest

if TYPE_CHECKING:
    from PIL import Image

logger = get_logger(__name__)

SUPPORTED_IMAGE_EXTS = set(IMAGE_EXTS)
MODEL_CACHE_DIR = APP_PATHS.model_cache_dir
NUMBA_CACHE_DIR = APP_PATHS.numba_cache_dir
MAX_MODEL_BYTES = 250 * 1024 * 1024
MAX_SESSION_CACHE = 1
MAX_MATTING_PIXELS = 1_500_000


@dataclass(frozen=True)
class BgRuntimeProfile:
    matting_pixel_budget: int
    max_ichol_nnz: int
    ort_threads: int
    blas_threads: int
    allow_ichol: bool


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def get_available_memory_mb() -> int | None:
    """Returns usable free RAM/commit budget in MB on the current host, or None if unavailable."""
    if os.name == "nt":
        try:
            stat = _MemoryStatusEx(dwLength=ctypes.sizeof(_MemoryStatusEx))
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                usable = min(int(stat.ullAvailPhys), int(stat.ullAvailPageFile))
                if usable > 0:
                    return max(1, usable // (1024 * 1024))
        except Exception:
            return None
        return None

    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    kb = int(line.split()[1])
                    return max(1, kb // 1024)
    except OSError:
        pass

    if hasattr(os, "sysconf"):
        try:
            pages = int(os.sysconf("SC_AVPHYS_PAGES"))
            page_size = int(os.sysconf("SC_PAGE_SIZE"))
            if pages > 0 and page_size > 0:
                return max(1, (pages * page_size) // (1024 * 1024))
        except (ValueError, OSError):
            pass
    return None


def _compute_bg_runtime_profile(
    avail_mb: int | None = None, cpu_count: int | None = None
) -> BgRuntimeProfile:
    """Derives ONNX thread counts and PyMatting memory limits from live host capability."""
    cpus = max(1, cpu_count if cpu_count is not None else (os.cpu_count() or 4))
    free_mb = get_available_memory_mb() if avail_mb is None else avail_mb

    if free_mb is None:
        return BgRuntimeProfile(
            matting_pixel_budget=MAX_MATTING_PIXELS,
            max_ichol_nnz=12_000_000,
            ort_threads=min(4, cpus),
            blas_threads=min(4, cpus),
            allow_ichol=True,
        )
    if free_mb >= 6144:
        return BgRuntimeProfile(
            matting_pixel_budget=2_500_000,
            max_ichol_nnz=25_000_000,
            ort_threads=min(8, cpus),
            blas_threads=min(6, cpus),
            allow_ichol=True,
        )
    if free_mb >= 2560:
        return BgRuntimeProfile(
            matting_pixel_budget=MAX_MATTING_PIXELS,
            max_ichol_nnz=12_000_000,
            ort_threads=min(4, cpus),
            blas_threads=min(4, cpus),
            allow_ichol=True,
        )
    if free_mb >= 1024:
        return BgRuntimeProfile(
            matting_pixel_budget=900_000,
            max_ichol_nnz=4_000_000,
            ort_threads=min(2, cpus),
            blas_threads=min(2, cpus),
            allow_ichol=True,
        )
    return BgRuntimeProfile(
        matting_pixel_budget=500_000,
        max_ichol_nnz=0,
        ort_threads=1,
        blas_threads=1,
        allow_ichol=False,
    )

_MODEL_SPECS: dict[str, dict[str, Any]] = {
    "u2netp": {
        "url": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx",
        "sha256": "309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8",
        "md5": "8e83ca70e441ab06c318d82300c84806",
        "size": (320, 320),
        "mean": (0.485, 0.456, 0.406),
        "std": (0.229, 0.224, 0.225),
    },
    "u2net": {
        "url": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net.onnx",
        "sha256": "8d10d2f3bb75ae3b6d527c77944fc5e7dcd94b29809d47a739a7a728a912b491",
        "md5": "60024c5c889badc19c04ad937298a77b",
        "size": (320, 320),
        "mean": (0.485, 0.456, 0.406),
        "std": (0.229, 0.224, 0.225),
    },
    "isnet-general-use": {
        "url": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/isnet-general-use.onnx",
        "sha256": "60920e99c45464f2ba57bee2ad08c919a52bbf852739e96947fbb4358c0d964a",
        "md5": "fc16ebd8b0c10d971d3513d564d01e29",
        "size": (1024, 1024),
        "mean": (0.5, 0.5, 0.5),
        "std": (1.0, 1.0, 1.0),
    },
    "birefnet-general-lite": {
        "url": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/BiRefNet-general-bb_swin_v1_tiny-epoch_232.onnx",
        "sha256": "5600024376f572a557870a5eb0afb1e5961636bef4e1e22132025467d0f03333",
        "md5": "4fab47adc4ff364be1713e97b7e66334",
        "size": (1024, 1024),
        "mean": (0.485, 0.456, 0.406),
        "std": (0.229, 0.224, 0.225),
        "apply_sigmoid": True,
    },
}

_CACHE_LOCK = threading.Lock()
_ORT_SESSION_CACHE: OrderedDict[str, Any] = OrderedDict()


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise JobCancelledError("Background removal cancelled.")


def _cache_put(cache: OrderedDict[str, Any], key: str, value: Any) -> None:
    cache[key] = value
    cache.move_to_end(key)
    evicted = False
    while len(cache) > MAX_SESSION_CACHE:
        cache.popitem(last=False)
        evicted = True
    if evicted:
        gc.collect()


def _resolve_model_path(
    model_name: str,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    """Finds a verified .onnx weight file or downloads it with mandatory SHA-256 verification."""
    _check_cancelled(cancel_event)
    os.makedirs(MODEL_CACHE_DIR, exist_ok=True)
    spec = _MODEL_SPECS[model_name]
    candidates = [
        os.path.join(MODEL_CACHE_DIR, f"{model_name}.onnx"),
        os.path.join(MODEL_CACHE_DIR, "models", model_name, f"{model_name}.onnx"),
    ]
    for path in candidates:
        if os.path.isfile(path) and os.path.getsize(path) > 1024:
            try:
                verify_file_digest(path, expected_sha256=spec["sha256"], expected_md5=spec["md5"])
                return path
            except ValueError:
                logger.warning("Cached model '%s' failed checksum; re-downloading.", path)

    dest_path = candidates[0]
    logger.info("Downloading verified model '%s'...", model_name)
    if progress_callback is not None:
        progress_callback(f"Downloading {model_name}...", 0.05)

    def _dl_prog(msg: str, frac: float) -> None:
        if progress_callback is not None:
            progress_callback(msg, 0.05 + min(max(frac, 0.0), 1.0) * 0.35)

    download_file_verified(
        spec["url"],
        dest_path,
        allowed_hosts=GITHUB_ALLOWED_HOSTS,
        max_bytes=MAX_MODEL_BYTES,
        timeout=60,
        expected_sha256=spec["sha256"],
        expected_md5=spec["md5"],
        headers={"User-Agent": f"MediaUtilities/1.0 (+https://github.com/{GITHUB_REPO})"},
        cancel_event=cancel_event,
        progress_cb=_dl_prog,
        label=f"Downloading {model_name}",
    )
    return dest_path


def _get_ort_session(
    model_name: str,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
):
    """Loads an ONNX Runtime session directly (bypasses slow rembg/pymatting/numba import)."""
    with _CACHE_LOCK:
        session = _ORT_SESSION_CACHE.get(model_name)
        if session is not None:
            _ORT_SESSION_CACHE.move_to_end(model_name)
            return session

    model_path = _resolve_model_path(model_name, progress_callback, cancel_event=cancel_event)
    _check_cancelled(cancel_event)
    if progress_callback is not None:
        progress_callback(f"Loading model ({model_name})...", 0.45)

    import onnxruntime as ort

    profile = _compute_bg_runtime_profile()
    logger.debug(
        "ONNX runtime profile for '%s': threads=%d, matting_budget=%d px",
        model_name,
        profile.ort_threads,
        profile.matting_pixel_budget,
    )
    sess_opts = ort.SessionOptions()
    sess_opts.log_severity_level = 3
    # Prevent ONNX Runtime BFCArena from holding gigabytes of virtual commit between runs.
    sess_opts.enable_cpu_mem_arena = False
    sess_opts.intra_op_num_threads = profile.ort_threads
    sess_opts.inter_op_num_threads = 1
    providers = ["CPUExecutionProvider"]
    session = ort.InferenceSession(model_path, sess_options=sess_opts, providers=providers)
    with _CACHE_LOCK:
        _cache_put(_ORT_SESSION_CACHE, model_name, session)
    return session


def _predict_mask_from_oriented(
    oriented: Image.Image,
    model_name: str,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Runs single-session ONNX inference and returns an L-mode alpha mask at oriented.size."""
    profile = _compute_bg_runtime_profile()
    os.environ.setdefault("OPENBLAS_NUM_THREADS", str(profile.blas_threads))
    import numpy as np
    from PIL import Image

    session = _get_ort_session(model_name, progress_callback, cancel_event=cancel_event)
    _check_cancelled(cancel_event)
    spec = _MODEL_SPECS[model_name]

    if progress_callback is not None:
        progress_callback("Removing background...", 0.65)

    rgb = oriented.convert("RGB").resize(spec["size"], Image.Resampling.LANCZOS)
    try:
        arr = np.asarray(rgb, dtype=np.float32)
        max_val = float(np.max(arr))
        if max_val > 0.0:
            arr /= max_val

        mean = np.array(spec["mean"], dtype=np.float32)
        std = np.array(spec["std"], dtype=np.float32)
        arr = (arr - mean) / std
        inp = arr.transpose((2, 0, 1))[np.newaxis, :, :, :].astype(np.float32)
    finally:
        rgb.close()

    input_name = session.get_inputs()[0].name
    try:
        ort_outs = session.run(None, {input_name: inp})
    except Exception as exc:
        msg = str(exc)
        if "AllocateRawInternal" in msg or "Failed to allocate memory" in msg or isinstance(exc, MemoryError):
            with _CACHE_LOCK:
                _ORT_SESSION_CACHE.clear()
            gc.collect()
            raise MemoryError(
                f"Not enough free memory to run '{model_name}'. "
                "Close unused apps or use a lighter model ('u2netp' or 'isnet-general-use')."
            ) from exc
        raise
    _check_cancelled(cancel_event)

    pred = np.asarray(ort_outs[0], dtype=np.float32)[:, 0, :, :]
    if spec.get("apply_sigmoid"):
        pred = 1.0 / (1.0 + np.exp(-np.clip(pred, -60.0, 60.0)))
    ma = float(np.max(pred))
    mi = float(np.min(pred))
    denom = ma - mi
    pred = (pred - mi) / denom if denom > 1e-8 else np.zeros_like(pred)
    mask_arr = np.clip(pred * 255.0, 0, 255).astype(np.uint8).squeeze()

    raw_mask = Image.fromarray(mask_arr, mode="L")
    try:
        if raw_mask.size == oriented.size:
            res = raw_mask
            raw_mask = None  # transfer ownership
            return res
        return raw_mask.resize(oriented.size, Image.Resampling.LANCZOS)
    finally:
        if raw_mask is not None:
            raw_mask.close()


def _predict_cutout_fast(
    src_img: Image.Image,
    model_name: str,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Fast direct ONNX inference (typically <1.5s cold start, no numba/pymatting JIT)."""
    from PIL import Image, ImageOps

    oriented = ImageOps.exif_transpose(src_img)
    rgba_src = oriented.convert("RGBA")
    mask: Image.Image | None = None
    try:
        mask = _predict_mask_from_oriented(
            oriented, model_name, progress_callback, cancel_event=cancel_event
        )
        cutout = Image.new("RGBA", rgba_src.size, (0, 0, 0, 0))
        cutout.paste(rgba_src, (0, 0), mask)
        return cutout
    finally:
        if mask is not None:
            mask.close()
        rgba_src.close()
        if oriented is not src_img:
            oriented.close()


def _bounded_ichol(
    matrix: Any, *, max_nnz_cap: int = 12_000_000, allow_ichol: bool = True
) -> Any:
    """Runs PyMatting ichol with host-adapted max_nnz to avoid 3.72 GiB over-allocation."""
    from pymatting.preconditioner.ichol import ichol
    from pymatting.preconditioner.jacobi import jacobi

    if not allow_ichol or max_nnz_cap <= 0:
        return jacobi(matrix)

    bounded_nnz = min(max_nnz_cap, max(500_000, int(matrix.nnz) * 25))
    try:
        return ichol(matrix, max_nnz=bounded_nnz)
    except (ValueError, MemoryError):
        return jacobi(matrix)


def _run_pymatting_alpha(
    work_rgba: Image.Image,
    work_mask: Image.Image,
    erode_size: int,
    profile: BgRuntimeProfile | None = None,
) -> Image.Image:
    """Applies PyMatting closed-form matting using the host-adapted ichol preconditioner."""
    active_profile = profile or _compute_bg_runtime_profile()
    os.environ.setdefault("OPENBLAS_NUM_THREADS", str(active_profile.blas_threads))
    import numpy as np
    from PIL import Image
    from pymatting.alpha.estimate_alpha_cf import estimate_alpha_cf
    from pymatting.foreground.estimate_foreground_ml import estimate_foreground_ml
    from pymatting.util.util import stack_images
    from scipy.ndimage import binary_erosion

    rgb_work = work_rgba.convert("RGB")
    try:
        img_array = np.asarray(rgb_work)
        mask_array = np.asarray(work_mask)

        is_foreground = mask_array > 240
        is_background = mask_array < 10
        if erode_size > 0:
            structure = np.ones((erode_size, erode_size), dtype=np.uint8)
            is_foreground = binary_erosion(is_foreground, structure=structure)
            is_background = binary_erosion(is_background, structure=structure, border_value=1)

        if not np.any(is_foreground) or not np.any(is_background):
            out = work_rgba.copy()
            out.putalpha(work_mask)
            return out

        trimap = np.full(mask_array.shape, dtype=np.uint8, fill_value=128)
        trimap[is_foreground] = 255
        trimap[is_background] = 0

        img_norm = img_array / 255.0
        trimap_norm = trimap / 255.0
        def _precond(matrix: Any) -> Any:
            return _bounded_ichol(
                matrix,
                max_nnz_cap=active_profile.max_ichol_nnz,
                allow_ichol=active_profile.allow_ichol,
            )

        alpha = estimate_alpha_cf(img_norm, trimap_norm, preconditioner=_precond)
        foreground = estimate_foreground_ml(img_norm, alpha)
        stacked = np.clip(stack_images(foreground, alpha) * 255, 0, 255).astype(np.uint8)
        return Image.fromarray(stacked, mode="RGBA")
    finally:
        rgb_work.close()


def _predict_cutout_alpha_matting(
    src_img: Image.Image,
    model_name: str,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Runs single-session ONNX mask + memory-bounded PyMatting refinement with OOM fallback."""
    from PIL import Image, ImageOps

    os.makedirs(MODEL_CACHE_DIR, exist_ok=True)
    os.makedirs(NUMBA_CACHE_DIR, exist_ok=True)
    os.environ["U2NET_HOME"] = MODEL_CACHE_DIR
    os.environ["NUMBA_CACHE_DIR"] = NUMBA_CACHE_DIR

    oriented = ImageOps.exif_transpose(src_img)
    rgba_src = oriented.convert("RGBA")
    base_mask: Image.Image | None = None
    matted_rgba: Image.Image | None = None
    try:
        base_mask = _predict_mask_from_oriented(
            oriented, model_name, progress_callback, cancel_event=cancel_event
        )
        _check_cancelled(cancel_event)
        if progress_callback is not None:
            progress_callback("Refining edges with alpha matting (first run may take ~1 min)...", 0.8)

        profile = _compute_bg_runtime_profile()
        orig_w, orig_h = rgba_src.size
        total_pixels = max(1, orig_w * orig_h)
        max_px = profile.matting_pixel_budget
        budgets = list(dict.fromkeys([min(total_pixels, max_px), min(total_pixels, max_px // 2)]))

        used_scaled = False
        for budget in budgets:
            _check_cancelled(cancel_event)
            work_rgba: Image.Image = rgba_src
            work_mask: Image.Image = base_mask
            erode_size = 10
            if total_pixels > budget:
                scale = math.sqrt(budget / total_pixels)
                target_w = max(1, min(orig_w, int(orig_w * scale)))
                target_h = max(1, min(orig_h, int(orig_h * scale)))
                work_rgba = rgba_src.resize((target_w, target_h), Image.Resampling.LANCZOS)
                work_mask = base_mask.resize((target_w, target_h), Image.Resampling.LANCZOS)
                erode_size = max(3, min(10, round(10 * scale)))
                used_scaled = True
            else:
                used_scaled = False

            try:
                matted_rgba = _run_pymatting_alpha(work_rgba, work_mask, erode_size, profile)
                break
            except MemoryError as exc:
                logger.warning(
                    "Alpha matting exceeded memory at pixel budget %d (%s); %s",
                    budget,
                    exc,
                    "retrying at lower resolution." if budget != budgets[-1] else "falling back to ONNX mask.",
                )
            finally:
                if work_rgba is not rgba_src:
                    work_rgba.close()
                if work_mask is not base_mask:
                    work_mask.close()

        _check_cancelled(cancel_event)
        if matted_rgba is None:
            if progress_callback is not None:
                progress_callback("Low memory for alpha matting; using ONNX cutout...", 0.9)
            cutout = Image.new("RGBA", rgba_src.size, (0, 0, 0, 0))
            cutout.paste(rgba_src, (0, 0), base_mask)
            return cutout

        if not used_scaled or matted_rgba.size == rgba_src.size:
            result = matted_rgba
            matted_rgba = None
            return result

        alpha_mask = matted_rgba.getchannel("A").resize(rgba_src.size, Image.Resampling.LANCZOS)
        try:
            full_cutout = Image.new("RGBA", rgba_src.size, (0, 0, 0, 0))
            full_cutout.paste(rgba_src, (0, 0), alpha_mask)
            return full_cutout
        finally:
            alpha_mask.close()
    finally:
        if matted_rgba is not None:
            matted_rgba.close()
        if base_mask is not None:
            base_mask.close()
        rgba_src.close()
        if oriented is not src_img:
            oriented.close()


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


def _save_image_for_ext(final_img: Image.Image, temp_path: str, out_ext: str) -> None:
    ext = out_ext.lower()
    if ext in (".jpg", ".jpeg"):
        rgb = final_img.convert("RGB")
        try:
            rgb.save(temp_path, format="JPEG", quality=95)
        finally:
            rgb.close()
    elif ext == ".webp":
        final_img.save(temp_path, format="WEBP", quality=92)
    elif ext == ".bmp":
        rgb = final_img.convert("RGB")
        try:
            rgb.save(temp_path, format="BMP")
        finally:
            rgb.close()
    elif ext in (".tif", ".tiff"):
        final_img.save(temp_path, format="TIFF")
    else:
        final_img.save(temp_path, format="PNG")


def remove_image_background(
    input_path: str,
    output_path: str | None = None,
    output_dir: str = "bg_removed",
    model: str = "u2netp",
    alpha_matting: bool = False,
    bg_color: str | None = None,
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    """Removes the background from an image and saves the result atomically."""
    _check_cancelled(cancel_event)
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
            cutout = _predict_cutout_alpha_matting(
                src_img, model, progress_callback, cancel_event=cancel_event
            )
        else:
            cutout = _predict_cutout_fast(
                src_img, model, progress_callback, cancel_event=cancel_event
            )

    _check_cancelled(cancel_event)
    final_img: Image.Image = cutout
    try:
        if bg_color and bg_color.strip().lower() not in ("", "none", "transparent"):
            if progress_callback is not None:
                progress_callback("Compositing background...", 0.85)
            rgb = ImageColor.getrgb(bg_color.strip())[:3]
            backdrop = Image.new("RGBA", cutout.size, (*rgb, 255))
            try:
                final_img = Image.alpha_composite(backdrop, cutout)
            finally:
                backdrop.close()

        out_ext = os.path.splitext(output_abs)[1].lower() or ".png"
        fd, temp_path = tempfile.mkstemp(suffix=out_ext, dir=dest_dir or ".")
        os.close(fd)
        try:
            _save_image_for_ext(final_img, temp_path, out_ext)
            os.replace(temp_path, output_abs)
        except BaseException:
            if os.path.exists(temp_path):
                with contextlib.suppress(OSError):
                    os.remove(temp_path)
            raise
    finally:
        if final_img is not cutout:
            final_img.close()
        cutout.close()

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    logger.info("Saved cutout: '%s' (%.1f KB)", output_abs, out_kb)
    return output_abs
