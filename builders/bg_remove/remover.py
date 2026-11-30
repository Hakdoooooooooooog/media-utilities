from collections.abc import Callable
import io
import os
import tempfile
from typing import TYPE_CHECKING, Any

from shared.config_store import BASE_DIR

if TYPE_CHECKING:
    from PIL import Image
    from rembg.sessions.base import BaseSession

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff"}
BG_MODELS = ["u2netp", "u2net", "isnet-general-use"]
MODEL_CACHE_DIR = os.path.join(BASE_DIR, ".u2net")

_SESSION_CACHE: dict[str, "BaseSession"] = {}


def _get_session(model_name: str) -> "BaseSession":
    os.makedirs(MODEL_CACHE_DIR, exist_ok=True)
    os.environ["U2NET_HOME"] = MODEL_CACHE_DIR

    from rembg import new_session

    session = _SESSION_CACHE.get(model_name)
    if session is None:
        session = new_session(model_name)
        _SESSION_CACHE[model_name] = session
    return session


def _to_rgba_image(result: Any) -> "Image.Image":
    from PIL import Image

    if isinstance(result, Image.Image):
        return result.convert("RGBA")
    if isinstance(result, (bytes, bytearray)):
        with Image.open(io.BytesIO(result)) as img:
            return img.convert("RGBA")
    return Image.fromarray(result).convert("RGBA")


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

    if progress_callback is not None:
        progress_callback(f"Loading model ({model})...", 0.15)

    session = _get_session(model)

    from PIL import Image, ImageColor
    from rembg import remove

    if progress_callback is not None:
        progress_callback("Removing background...", 0.5)

    with Image.open(input_abs) as src_img:
        rgba_src = src_img.convert("RGBA")
        raw_cutout = remove(
            rgba_src,
            session=session,
            alpha_matting=alpha_matting,
        )
        cutout = _to_rgba_image(raw_cutout)

        if bg_color and bg_color.strip().lower() not in ("", "none", "transparent"):
            if progress_callback is not None:
                progress_callback("Compositing background...", 0.8)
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