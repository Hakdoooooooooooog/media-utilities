from __future__ import annotations

import contextlib
import html as html_mod
import io
import os
import re
import shutil
import subprocess
import tempfile
import threading
import zipfile
from collections.abc import Callable
from pathlib import Path

from shared.constants import EXTRACT_DPI_OPTIONS, EXTRACT_FORMATS, IMAGE_EXTS, PDF_MODES
from shared.job_runner import JobCancelledError, ProcessRegistry
from shared.logging_setup import get_logger
from shared.validators import sanitize_filename, validate_page_ranges_expr

logger = get_logger(__name__)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_HEX_COLOR_RE = re.compile(r"^[0-9A-Fa-f]{6}$")

SUPPORTED_PDF_IMAGE_EXTS = set(IMAGE_EXTS)
MAX_DOCX_IMAGES = 500
MAX_DOCX_IMAGE_BYTES = 100 * 1024 * 1024
MAX_DOCX_PAGES = 2000

__all__ = [
    "EXTRACT_DPI_OPTIONS",
    "EXTRACT_FORMATS",
    "PDF_MODES",
    "SUPPORTED_PDF_IMAGE_EXTS",
    "build_pdf_output_path",
    "docx_to_pdf",
    "format_page_ranges",
    "get_pdf_page_count",
    "images_to_pdf",
    "merge_pdfs",
    "parse_page_ranges",
    "pdf_to_docx",
    "pdf_to_images",
    "split_extract_pdf",
    "split_pdf_to_individual_pdfs",
]


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise JobCancelledError("PDF operation cancelled.")


def get_pdf_page_count(input_path: str) -> int:
    """Returns the number of pages in a PDF file."""
    from pypdf import PdfReader

    reader = PdfReader(os.path.abspath(input_path))
    return len(reader.pages)


def format_page_ranges(indices: list[int]) -> str:
    """Compresses sorted 0-based page indices into a compact 1-based range string."""
    unique = sorted({i for i in indices if i >= 0})
    if not unique:
        return ""
    ranges: list[str] = []
    start = prev = unique[0]
    for idx in unique[1:]:
        if idx == prev + 1:
            prev = idx
        else:
            ranges.append(f"{start + 1}-{prev + 1}" if start != prev else str(start + 1))
            start = prev = idx
    ranges.append(f"{start + 1}-{prev + 1}" if start != prev else str(start + 1))
    return ", ".join(ranges)


def parse_page_ranges(range_expr: str, total_pages: int) -> list[int]:
    """Parses 1-based ranges like '1-3, 5, 8-10' into sorted unique 0-based indices."""
    return validate_page_ranges_expr(range_expr, total_pages)


def _sanitize_range_tag(page_ranges: str | None) -> str:
    if not page_ranges:
        return ""
    cleaned = page_ranges.strip().replace(" ", "").replace(",", "_")
    safe = "".join(ch for ch in cleaned if ch.isdigit() or ch in ("-", "_"))
    return f"_p{safe[:40]}" if safe else ""


def build_pdf_output_path(
    mode: str,
    input_paths: list[str],
    output_path: str | None,
    output_dir: str,
    extract_format: str = "1 PDF",
    page_ranges: str | None = None,
) -> str:
    """Returns explicit output path or a distinct per-format folder/file default in <output_dir>/."""
    raw_stem = os.path.splitext(os.path.basename(input_paths[0]))[0] if input_paths else "document"
    first_stem = sanitize_filename(raw_stem, fallback="document")

    is_zip_out = mode == "Split / Extract Pages" and extract_format in ("Split PDFs", "PNG", "JPG")
    default_ext = ".zip" if is_zip_out else (".docx" if mode == "PDF to DOCX" else ".pdf")

    if output_path:
        base, ext = os.path.splitext(os.path.abspath(output_path))
        return f"{base}{ext.lower() or default_ext}"

    os.makedirs(output_dir, exist_ok=True)
    if is_zip_out:
        suffix_map = {"Split PDFs": "_split_pdfs", "PNG": "_png", "JPG": "_jpg"}
        return os.path.abspath(os.path.join(output_dir, f"{first_stem}{suffix_map[extract_format]}.zip"))

    if mode == "Merge PDFs":
        filename = f"{first_stem}_merged.pdf"
    elif mode == "Split / Extract Pages":
        range_tag = _sanitize_range_tag(page_ranges)
        filename = f"{first_stem}{range_tag or '_extracted'}.pdf"
    elif mode == "PDF to DOCX":
        filename = f"{first_stem}.docx"
    elif mode == "DOCX to PDF":
        filename = f"{first_stem}.pdf"
    else:
        filename = f"{first_stem}_images.pdf"

    return os.path.abspath(os.path.join(output_dir, filename))


def _atomic_write_pdf(writer, output_abs: str) -> None:
    dest_dir = os.path.dirname(output_abs) or "."
    os.makedirs(dest_dir, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(suffix=".pdf", dir=dest_dir)
    os.close(fd)
    try:
        with open(temp_path, "wb") as f:
            writer.write(f)
        os.replace(temp_path, output_abs)
    except BaseException:
        if os.path.exists(temp_path):
            with contextlib.suppress(OSError):
                os.remove(temp_path)
        raise


def merge_pdfs(
    input_paths: list[str],
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    """Merges multiple PDF files in order into a single PDF."""
    _check_cancelled(cancel_event)
    if len(input_paths) < 2:
        raise ValueError("Select at least 2 PDF files to merge.")

    abs_inputs = [os.path.abspath(p) for p in input_paths]
    for p in abs_inputs:
        if not os.path.isfile(p):
            raise FileNotFoundError(f"File not found: {p}")
        if os.path.splitext(p)[1].lower() != ".pdf":
            raise ValueError(f"Expected a .pdf file, got: '{os.path.basename(p)}'")

    output_abs = build_pdf_output_path("Merge PDFs", abs_inputs, output_path, output_dir)
    if any(os.path.normcase(p) == os.path.normcase(output_abs) for p in abs_inputs):
        raise ValueError("Output path cannot match any input file.")

    if os.path.exists(output_abs) and not force:
        raise FileExistsError(
            f"Output already exists: '{output_abs}'. Enable Overwrite to replace."
        )

    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    total = len(abs_inputs)
    total_pages = 0

    for idx, pdf_path in enumerate(abs_inputs, start=1):
        _check_cancelled(cancel_event)
        if progress_callback is not None:
            progress_callback(
                f"Reading {idx}/{total}: {os.path.basename(pdf_path)}", (idx - 1) / total * 0.85
            )
        reader = PdfReader(pdf_path)
        for page in reader.pages:
            _check_cancelled(cancel_event)
            writer.add_page(page)
            total_pages += 1

    _check_cancelled(cancel_event)
    if progress_callback is not None:
        progress_callback("Writing merged PDF...", 0.9)

    _atomic_write_pdf(writer, output_abs)

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    logger.info("Merged %d PDFs (%d pages) -> '%s' (%.1f KB)", total, total_pages, output_abs, out_kb)
    return output_abs


def split_extract_pdf(
    input_path: str,
    page_ranges: str,
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    """Extracts specified 1-based page numbers/ranges into a single new PDF."""
    _check_cancelled(cancel_event)
    input_abs = os.path.abspath(input_path)
    if not os.path.isfile(input_abs):
        raise FileNotFoundError(f"PDF not found: {input_path}")
    if os.path.splitext(input_abs)[1].lower() != ".pdf":
        raise ValueError("Input must be a .pdf file.")

    output_abs = build_pdf_output_path(
        "Split / Extract Pages", [input_abs], output_path, output_dir, "1 PDF", page_ranges
    )
    if os.path.normcase(input_abs) == os.path.normcase(output_abs):
        raise ValueError("Output path cannot match the input file.")

    if os.path.exists(output_abs) and not force:
        raise FileExistsError(
            f"Output already exists: '{output_abs}'. Enable Overwrite to replace."
        )

    from pypdf import PdfReader, PdfWriter

    if progress_callback is not None:
        progress_callback("Reading PDF...", 0.2)

    reader = PdfReader(input_abs)
    selected_indices = parse_page_ranges(page_ranges, len(reader.pages))

    writer = PdfWriter()
    total_sel = len(selected_indices)
    for i, page_idx in enumerate(selected_indices, start=1):
        _check_cancelled(cancel_event)
        if progress_callback is not None:
            progress_callback(
                f"Extracting page {page_idx + 1} ({i}/{total_sel})...", 0.2 + 0.65 * (i / total_sel)
            )
        writer.add_page(reader.pages[page_idx])

    _check_cancelled(cancel_event)
    if progress_callback is not None:
        progress_callback("Writing extracted PDF...", 0.9)

    _atomic_write_pdf(writer, output_abs)

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    logger.info("Extracted %d page(s) -> '%s' (%.1f KB)", total_sel, output_abs, out_kb)
    return output_abs


def split_pdf_to_individual_pdfs(
    input_path: str,
    page_ranges: str,
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    """Splits each selected 1-based page into its own PDF packaged inside a single .zip archive."""
    _check_cancelled(cancel_event)
    input_abs = os.path.abspath(input_path)
    if not os.path.isfile(input_abs):
        raise FileNotFoundError(f"PDF not found: {input_path}")
    if os.path.splitext(input_abs)[1].lower() != ".pdf":
        raise ValueError("Input must be a .pdf file.")

    output_abs = build_pdf_output_path(
        "Split / Extract Pages", [input_abs], output_path, output_dir, "Split PDFs"
    )
    if os.path.exists(output_abs) and not force:
        raise FileExistsError(
            f"Output already exists: '{output_abs}'. Enable Overwrite to replace."
        )

    from pypdf import PdfReader, PdfWriter

    if progress_callback is not None:
        progress_callback("Reading PDF...", 0.1)

    reader = PdfReader(input_abs)
    total_pages = len(reader.pages)
    selected_indices = parse_page_ranges(page_ranges, total_pages)
    pad = max(2, len(str(total_pages)))
    total_sel = len(selected_indices)

    dest_dir = os.path.dirname(output_abs) or "."
    os.makedirs(dest_dir, exist_ok=True)
    fd, temp_zip = tempfile.mkstemp(suffix=".zip", dir=dest_dir)
    os.close(fd)
    try:
        with zipfile.ZipFile(temp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for i, page_idx in enumerate(selected_indices, start=1):
                _check_cancelled(cancel_event)
                page_num = page_idx + 1
                if progress_callback is not None:
                    progress_callback(
                        f"Splitting page {page_num} ({i}/{total_sel})...",
                        0.1 + 0.85 * (i / total_sel),
                    )
                writer = PdfWriter()
                writer.add_page(reader.pages[page_idx])
                buf = io.BytesIO()
                writer.write(buf)
                zf.writestr(f"page_{page_num:0{pad}d}.pdf", buf.getvalue())
        os.replace(temp_zip, output_abs)
    except BaseException:
        if os.path.exists(temp_zip):
            with contextlib.suppress(OSError):
                os.remove(temp_zip)
        raise

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    logger.info("Split %d page(s) into ZIP -> '%s' (%.1f KB)", total_sel, output_abs, out_kb)
    return output_abs


def pdf_to_images(
    input_path: str,
    page_ranges: str,
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    image_format: str = "PNG",
    dpi: int = 200,
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    """Renders selected 1-based PDF pages to PNG or JPG images packaged inside a single .zip archive."""
    _check_cancelled(cancel_event)
    input_abs = os.path.abspath(input_path)
    if not os.path.isfile(input_abs):
        raise FileNotFoundError(f"PDF not found: {input_path}")
    if os.path.splitext(input_abs)[1].lower() != ".pdf":
        raise ValueError("Input must be a .pdf file.")

    fmt_upper = image_format.strip().upper()
    if fmt_upper not in ("PNG", "JPG", "JPEG"):
        raise ValueError(f"Unsupported image format '{image_format}'. Choose PNG or JPG.")
    ext = ".jpg" if fmt_upper in ("JPG", "JPEG") else ".png"
    pil_fmt = "JPEG" if ext == ".jpg" else "PNG"
    extract_fmt = "JPG" if ext == ".jpg" else "PNG"

    output_abs = build_pdf_output_path(
        "Split / Extract Pages", [input_abs], output_path, output_dir, extract_fmt
    )
    if os.path.exists(output_abs) and not force:
        raise FileExistsError(
            f"Output already exists: '{output_abs}'. Enable Overwrite to replace."
        )

    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise RuntimeError(
            "PDF-to-Image extraction requires 'pypdfium2'. Install with: uv pip install pypdfium2"
        ) from exc

    if progress_callback is not None:
        progress_callback("Opening PDF...", 0.1)

    dest_dir = os.path.dirname(output_abs) or "."
    os.makedirs(dest_dir, exist_ok=True)
    fd, temp_zip = tempfile.mkstemp(suffix=".zip", dir=dest_dir)
    os.close(fd)

    doc = pdfium.PdfDocument(input_abs)
    try:
        total_pages = len(doc)
        selected_indices = parse_page_ranges(page_ranges, total_pages)
        pad = max(2, len(str(total_pages)))
        scale = min(max(float(dpi), 72.0), 600.0) / 72.0
        total_sel = len(selected_indices)

        with zipfile.ZipFile(temp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for i, page_idx in enumerate(selected_indices, start=1):
                _check_cancelled(cancel_event)
                page_num = page_idx + 1
                if progress_callback is not None:
                    progress_callback(
                        f"Rendering page {page_num} ({i}/{total_sel})...",
                        0.1 + 0.85 * ((i - 1) / total_sel),
                    )
                page = doc[page_idx]
                bitmap = page.render(scale=scale)  # type: ignore[arg-type]
                pil_img = bitmap.to_pil()
                try:
                    buf = io.BytesIO()
                    if pil_fmt == "JPEG":
                        rgb = pil_img.convert("RGB")
                        try:
                            rgb.save(buf, format="JPEG", quality=92)
                        finally:
                            rgb.close()
                    else:
                        pil_img.save(buf, format="PNG")
                    zf.writestr(f"page_{page_num:0{pad}d}{ext}", buf.getvalue())
                finally:
                    pil_img.close()
                    bitmap.close()
                    page.close()
        os.replace(temp_zip, output_abs)
    except BaseException:
        if os.path.exists(temp_zip):
            with contextlib.suppress(OSError):
                os.remove(temp_zip)
        raise
    finally:
        doc.close()

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    logger.info(
        "Rendered %d page(s) as %s (%d DPI) -> '%s' (%.1f KB)",
        total_sel,
        fmt_upper,
        dpi,
        output_abs,
        out_kb,
    )
    return output_abs


def pdf_to_docx(
    input_path: str,
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    """Converts a digital PDF file into an editable Word (.docx) document using pdf2docx."""
    _check_cancelled(cancel_event)
    input_abs = os.path.abspath(input_path)
    if not os.path.isfile(input_abs):
        raise FileNotFoundError(f"PDF not found: {input_path}")
    if os.path.splitext(input_abs)[1].lower() != ".pdf":
        raise ValueError("Input must be a .pdf file.")

    output_abs = build_pdf_output_path("PDF to DOCX", [input_abs], output_path, output_dir)
    if os.path.exists(output_abs) and not force:
        raise FileExistsError(
            f"Output already exists: '{output_abs}'. Enable Overwrite to replace."
        )

    try:
        from pdf2docx import Converter
    except ImportError as exc:
        raise RuntimeError(
            "PDF to DOCX requires 'pdf2docx'. Install with: uv pip install pdf2docx"
        ) from exc

    dest_dir = os.path.dirname(output_abs) or "."
    os.makedirs(dest_dir, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(suffix=".docx", dir=dest_dir)
    os.close(fd)

    if progress_callback is not None:
        progress_callback("Converting PDF to DOCX...", 0.25)

    cv = Converter(input_abs)
    try:
        _check_cancelled(cancel_event)
        cv.convert(temp_path)
        _check_cancelled(cancel_event)
    except BaseException:
        if os.path.exists(temp_path):
            with contextlib.suppress(OSError):
                os.remove(temp_path)
        raise
    finally:
        cv.close()

    os.replace(temp_path, output_abs)

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    logger.info("Converted PDF to DOCX -> '%s' (%.1f KB)", output_abs, out_kb)
    return output_abs


def _find_libreoffice() -> str | None:
    for candidate in ("soffice", "libreoffice"):
        found = shutil.which(candidate)
        if found:
            return found
    if os.name == "nt":
        for root in (os.environ.get("PROGRAMFILES", ""), os.environ.get("PROGRAMFILES(X86)", "")):
            if not root:
                continue
            exe = os.path.join(root, "LibreOffice", "program", "soffice.exe")
            if os.path.isfile(exe):
                return exe
    return None


def _convert_docx_via_word_com(input_abs: str, output_abs: str, dest_dir: str) -> None:
    import pythoncom  # type: ignore[import-not-found]
    import win32com.client  # type: ignore[import-not-found]

    fd, temp_pdf = tempfile.mkstemp(suffix=".pdf", dir=dest_dir)
    os.close(fd)

    pythoncom.CoInitialize()
    word = None
    doc = None
    succeeded = False
    try:
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        # 3 = msoAutomationSecurityForceDisable: blocks macros in untrusted documents
        word.AutomationSecurity = 3
        doc = word.Documents.Open(
            input_abs,
            ConfirmConversions=False,
            ReadOnly=True,
            AddToRecentFiles=False,
        )
        doc.SaveAs(os.path.abspath(temp_pdf), FileFormat=17)  # 17 = wdFormatPDF
        succeeded = True
    finally:
        if doc is not None:
            try:
                doc.Close(False)
            except Exception as exc:
                logger.debug("Word doc.Close warning: %s", exc)
        if word is not None:
            try:
                word.Quit()
            except Exception as exc:
                logger.debug("Word word.Quit warning: %s", exc)
        with contextlib.suppress(Exception):
            pythoncom.CoUninitialize()

    if not succeeded:
        if os.path.exists(temp_pdf):
            with contextlib.suppress(OSError):
                os.remove(temp_pdf)
        raise RuntimeError("Word COM export did not complete.")

    try:
        os.replace(temp_pdf, output_abs)
    except BaseException:
        if os.path.exists(temp_pdf):
            with contextlib.suppress(OSError):
                os.remove(temp_pdf)
        raise


def _convert_docx_via_libreoffice(
    soffice: str,
    input_abs: str,
    output_abs: str,
    dest_dir: str,
    cancel_event: threading.Event | None,
    process_registry: ProcessRegistry | None,
) -> None:
    with tempfile.TemporaryDirectory(prefix="media_util_lo_") as tmp_dir:
        lo_profile = os.path.join(tmp_dir, "lo_profile")
        os.makedirs(lo_profile, exist_ok=True)
        profile_uri = Path(lo_profile).as_uri()

        proc = subprocess.Popen(
            [
                soffice,
                f"-env:UserInstallation={profile_uri}",
                "--headless",
                "--norestore",
                "--convert-to",
                "pdf",
                "--outdir",
                tmp_dir,
                input_abs,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=_NO_WINDOW,
        )
        if process_registry is not None:
            process_registry.register(proc)

        try:
            deadline = 120.0
            elapsed = 0.0
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    proc.terminate()
                    raise JobCancelledError("DOCX to PDF cancelled.")
                if elapsed >= deadline:
                    proc.kill()
                    raise RuntimeError("LibreOffice conversion timed out after 120s.")
                try:
                    proc.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    elapsed += 0.25
            stdout, stderr = proc.communicate(timeout=5)
        finally:
            if process_registry is not None:
                process_registry.unregister(proc)

        stem = os.path.splitext(os.path.basename(input_abs))[0]
        produced = os.path.join(tmp_dir, f"{stem}.pdf")
        if proc.returncode != 0 or not os.path.isfile(produced):
            raise RuntimeError(f"LibreOffice conversion failed: {(stderr or stdout).strip()}")

        fd, temp_pdf = tempfile.mkstemp(suffix=".pdf", dir=dest_dir)
        os.close(fd)
        try:
            shutil.copyfile(produced, temp_pdf)
            os.replace(temp_pdf, output_abs)
        except BaseException:
            if os.path.exists(temp_pdf):
                with contextlib.suppress(OSError):
                    os.remove(temp_pdf)
            raise


def docx_to_pdf(
    input_path: str,
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
    process_registry: ProcessRegistry | None = None,
) -> str:
    """Converts a Word (.docx) document to PDF via Microsoft Word COM (Windows), LibreOffice, or built-in renderer."""
    _check_cancelled(cancel_event)
    input_abs = os.path.abspath(input_path)
    if not os.path.isfile(input_abs):
        raise FileNotFoundError(f"DOCX not found: {input_path}")
    if os.path.splitext(input_abs)[1].lower() not in (".docx", ".doc"):
        raise ValueError("Input must be a .docx (or .doc) file.")

    output_abs = build_pdf_output_path("DOCX to PDF", [input_abs], output_path, output_dir)
    if os.path.exists(output_abs) and not force:
        raise FileExistsError(
            f"Output already exists: '{output_abs}'. Enable Overwrite to replace."
        )

    dest_dir = os.path.dirname(output_abs) or "."
    os.makedirs(dest_dir, exist_ok=True)

    if progress_callback is not None:
        progress_callback("Converting DOCX to PDF...", 0.25)

    # Strategy 1: Microsoft Word COM on Windows
    word_err: Exception | None = None
    if os.name == "nt":
        try:
            _convert_docx_via_word_com(input_abs, output_abs, dest_dir)
            if progress_callback is not None:
                progress_callback("Completed", 1.0)
            out_kb = os.path.getsize(output_abs) / 1024
            logger.info("Converted DOCX to PDF (Word) -> '%s' (%.1f KB)", output_abs, out_kb)
            return output_abs
        except Exception as exc:
            word_err = exc
            logger.debug("Word COM unavailable/failed, trying fallback: %s", exc)

    _check_cancelled(cancel_event)

    # Strategy 2: LibreOffice headless CLI fallback
    soffice = _find_libreoffice()
    if soffice:
        _convert_docx_via_libreoffice(
            soffice, input_abs, output_abs, dest_dir, cancel_event, process_registry
        )
        if progress_callback is not None:
            progress_callback("Completed", 1.0)
        out_kb = os.path.getsize(output_abs) / 1024
        logger.info("Converted DOCX to PDF (LibreOffice) -> '%s' (%.1f KB)", output_abs, out_kb)
        return output_abs

    _check_cancelled(cancel_event)

    # Strategy 3: Built-in offline fallback using python-docx + PyMuPDF Story
    if os.path.splitext(input_abs)[1].lower() == ".docx":
        try:
            _docx_to_pdf_builtin(input_abs, output_abs, progress_callback, cancel_event=cancel_event)
            out_kb = os.path.getsize(output_abs) / 1024
            logger.info(
                "Converted DOCX to PDF (built-in offline engine) -> '%s' (%.1f KB)",
                output_abs,
                out_kb,
            )
            return output_abs
        except JobCancelledError:
            raise
        except Exception as builtin_exc:
            raise RuntimeError(
                f"DOCX to PDF failed (Word/LibreOffice unavailable; built-in fallback error: {builtin_exc})."
            ) from builtin_exc

    hint = f" (Word COM error: {word_err})" if word_err else ""
    raise RuntimeError(
        "Legacy .doc conversion requires Microsoft Word or LibreOffice installed (save as .docx for built-in conversion)."
        + hint
    )


def _docx_to_pdf_builtin(
    input_abs: str,
    output_abs: str,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """Renders a .docx file to PDF offline using python-docx + PyMuPDF (fitz.Story)."""
    import docx
    import pymupdf  # Bundled with pdf2docx
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    _check_cancelled(cancel_event)
    if progress_callback is not None:
        progress_callback("Parsing DOCX (built-in engine)...", 0.35)

    doc = docx.Document(input_abs)
    dest_dir = os.path.dirname(output_abs) or "."
    os.makedirs(dest_dir, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="media_util_docx_") as img_dir:
        img_counter = 0
        total_img_bytes = 0

        def _extract_run_images(run) -> list[str]:
            nonlocal img_counter, total_img_bytes
            tags: list[str] = []
            blips = run._element.xpath(".//*[local-name()='blip']")
            for blip in blips:
                if img_counter >= MAX_DOCX_IMAGES:
                    break
                r_id = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
                if not r_id or r_id not in doc.part.related_parts:
                    continue
                part = doc.part.related_parts[r_id]
                ext = os.path.splitext(str(part.partname))[1].lower() or ".png"
                if ext not in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"):
                    continue
                blob = part.blob
                if total_img_bytes + len(blob) > MAX_DOCX_IMAGE_BYTES:
                    continue
                total_img_bytes += len(blob)
                img_counter += 1
                fname = f"img_{img_counter}{ext}"
                with open(os.path.join(img_dir, fname), "wb") as img_f:
                    img_f.write(blob)
                tags.append(f'<img src="{fname}" style="max-width:100%; height:auto;" />')
            return tags

        def _render_paragraph(p: Paragraph) -> str:
            style_name = (p.style.name if p.style and p.style.name else "").lower()
            align_map = {1: "center", 2: "right", 3: "justify"}
            align_val = int(p.alignment) if p.alignment is not None else 0
            align_css = f' style="text-align:{align_map[align_val]};"' if align_val in align_map else ""

            parts: list[str] = []
            for run in p.runs:
                parts.extend(_extract_run_images(run))
                txt = html_mod.escape(run.text or "").replace("\n", "<br/>")
                if not txt:
                    continue
                if run.bold:
                    txt = f"<b>{txt}</b>"
                if run.italic:
                    txt = f"<i>{txt}</i>"
                if run.underline:
                    txt = f"<u>{txt}</u>"
                if run.font and run.font.color and run.font.color.rgb:
                    hex_col = str(run.font.color.rgb).strip()
                    if _HEX_COLOR_RE.fullmatch(hex_col):
                        txt = f'<span style="color:#{hex_col};">{txt}</span>'
                parts.append(txt)

            inner = "".join(parts)
            if not inner.strip():
                return "<p>&nbsp;</p>"
            if "title" in style_name or "heading 1" in style_name:
                return f"<h1{align_css}>{inner}</h1>"
            if "heading 2" in style_name:
                return f"<h2{align_css}>{inner}</h2>"
            if "heading 3" in style_name or "heading 4" in style_name:
                return f"<h3{align_css}>{inner}</h3>"
            if "list bullet" in style_name:
                return f'<p class="li"{align_css}>&#8226;&nbsp; {inner}</p>'
            if "list number" in style_name:
                return f'<p class="li"{align_css}>{inner}</p>'
            return f"<p{align_css}>{inner}</p>"

        def _render_table(tbl: Table) -> str:
            rows_html: list[str] = ["<table>"]
            for r_idx, row in enumerate(tbl.rows):
                tag = "th" if r_idx == 0 else "td"
                cells = []
                for cell in row.cells:
                    cell_text = "<br/>".join(
                        html_mod.escape(p.text.strip()) for p in cell.paragraphs if p.text.strip()
                    ) or "&nbsp;"
                    cells.append(f"<{tag}>{cell_text}</{tag}>")
                rows_html.append("<tr>" + "".join(cells) + "</tr>")
            rows_html.append("</table>")
            return "".join(rows_html)

        body_blocks: list[str] = []
        for child in doc.element.body.iterchildren():
            _check_cancelled(cancel_event)
            if isinstance(child, CT_P):
                body_blocks.append(_render_paragraph(Paragraph(child, doc)))
            elif isinstance(child, CT_Tbl):
                body_blocks.append(_render_table(Table(child, doc)))

        html_doc = "<html><body>" + "\n".join(body_blocks or ["<p></p>"]) + "</body></html>"
        css = """
            body { font-family: sans-serif; font-size: 11pt; line-height: 1.45; color: #111111; }
            h1 { font-size: 18pt; margin: 12pt 0 6pt 0; }
            h2 { font-size: 14pt; margin: 10pt 0 5pt 0; }
            h3 { font-size: 12pt; margin: 8pt 0 4pt 0; }
            p { margin: 0 0 6pt 0; }
            p.li { margin: 0 0 4pt 14pt; }
            table { border-collapse: collapse; width: 100%; margin: 8pt 0; font-size: 10pt; }
            th, td { border: 0.75pt solid #888888; padding: 4pt 6pt; text-align: left; vertical-align: top; }
            th { background-color: #efefef; font-weight: bold; }
        """

        if progress_callback is not None:
            progress_callback("Rendering PDF pages...", 0.7)

        mediabox = pymupdf.paper_rect("letter")
        where = mediabox + (54, 54, -54, -54)
        archive = pymupdf.Archive(img_dir)
        story = pymupdf.Story(html=html_doc, user_css=css, archive=archive)

        pdf_buf = io.BytesIO()
        writer = pymupdf.DocumentWriter(pdf_buf)
        more = 1
        pages_written = 0
        try:
            while more and pages_written < MAX_DOCX_PAGES:
                _check_cancelled(cancel_event)
                device = writer.begin_page(mediabox)
                more, _ = story.place(where)
                story.draw(device)
                writer.end_page()
                pages_written += 1
        finally:
            writer.close()
            del writer

        fd, temp_pdf = tempfile.mkstemp(suffix=".pdf", dir=dest_dir)
        os.close(fd)
        try:
            with open(temp_pdf, "wb") as f:
                f.write(pdf_buf.getvalue())
            os.replace(temp_pdf, output_abs)
        except BaseException:
            if os.path.exists(temp_pdf):
                with contextlib.suppress(OSError):
                    os.remove(temp_pdf)
            raise

    if progress_callback is not None:
        progress_callback("Completed", 1.0)


def images_to_pdf(
    image_paths: list[str],
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    """Converts one or more images into a multi-page PDF with O(1) streaming memory usage."""
    _check_cancelled(cancel_event)
    if not image_paths:
        raise ValueError("Select at least 1 image file.")

    abs_images = [os.path.abspath(p) for p in image_paths]
    for p in abs_images:
        if not os.path.isfile(p):
            raise FileNotFoundError(f"Image not found: {p}")
        ext = os.path.splitext(p)[1].lower()
        if ext not in SUPPORTED_PDF_IMAGE_EXTS:
            raise ValueError(f"Unsupported image format '{ext}' in '{os.path.basename(p)}'.")

    output_abs = build_pdf_output_path("Images to PDF", abs_images, output_path, output_dir)
    if os.path.exists(output_abs) and not force:
        raise FileExistsError(
            f"Output already exists: '{output_abs}'. Enable Overwrite to replace."
        )

    import pymupdf
    from PIL import Image, ImageOps

    dest_dir = os.path.dirname(output_abs) or "."
    os.makedirs(dest_dir, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(suffix=".pdf", dir=dest_dir)
    os.close(fd)

    total = len(abs_images)
    pdf_doc = pymupdf.open()
    try:
        for idx, img_path in enumerate(abs_images, start=1):
            _check_cancelled(cancel_event)
            if progress_callback is not None:
                progress_callback(
                    f"Processing image {idx}/{total}: {os.path.basename(img_path)}",
                    (idx - 1) / total * 0.85,
                )
            with Image.open(img_path) as raw_img:
                oriented = ImageOps.exif_transpose(raw_img)
                rgb_img: Image.Image | None = None
                try:
                    if oriented.mode in ("RGBA", "LA") or (
                        oriented.mode == "P" and "transparency" in oriented.info
                    ):
                        rgba = oriented.convert("RGBA")
                        try:
                            rgb_img = Image.new("RGB", rgba.size, (255, 255, 255))
                            rgb_img.paste(rgba, mask=rgba.split()[3])
                        finally:
                            rgba.close()
                    else:
                        rgb_img = oriented.convert("RGB")

                    w_pt = max(1.0, rgb_img.width * 72.0 / 150.0)
                    h_pt = max(1.0, rgb_img.height * 72.0 / 150.0)
                    buf = io.BytesIO()
                    rgb_img.save(buf, format="JPEG", quality=92)
                    page = pdf_doc.new_page(width=w_pt, height=h_pt)
                    page.insert_image(page.rect, stream=buf.getvalue())
                finally:
                    if rgb_img is not None:
                        rgb_img.close()
                    if oriented is not raw_img:
                        oriented.close()

        _check_cancelled(cancel_event)
        if progress_callback is not None:
            progress_callback("Saving PDF...", 0.9)

        pdf_doc.save(temp_path, deflate=True)
    except BaseException:
        pdf_doc.close()
        if os.path.exists(temp_path):
            with contextlib.suppress(OSError):
                os.remove(temp_path)
        raise
    else:
        pdf_doc.close()

    os.replace(temp_path, output_abs)

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    logger.info("Converted %d image(s) -> '%s' (%.1f KB)", total, output_abs, out_kb)
    return output_abs
