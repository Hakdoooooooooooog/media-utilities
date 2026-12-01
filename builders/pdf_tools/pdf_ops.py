from collections.abc import Callable
import os
import shutil
import subprocess
import tempfile

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

SUPPORTED_PDF_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff"}
PDF_MODES = [
    "Merge PDFs",
    "Split / Extract Pages",
    "Images to PDF",
    "PDF to DOCX",
    "DOCX to PDF",
]
EXTRACT_FORMATS = ["1 PDF", "Split PDFs", "PNG", "JPG"]
EXTRACT_DPI_OPTIONS = ["150", "200", "300"]


def get_pdf_page_count(input_path: str) -> int:
    """Returns the number of pages in a PDF file."""
    from pypdf import PdfReader

    reader = PdfReader(os.path.abspath(input_path))
    return len(reader.pages)


def format_page_ranges(indices: list[int]) -> str:
    """Compresses sorted 0-based page indices into a compact 1-based range string."""
    unique = sorted(set(i for i in indices if i >= 0))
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
    if total_pages <= 0:
        raise ValueError("PDF has 0 pages.")

    cleaned = range_expr.strip()
    if not cleaned:
        raise ValueError("Enter page numbers or ranges (e.g., 1-3, 5).")

    indices: list[int] = []
    seen: set[int] = set()

    for token in cleaned.split(","):
        part = token.strip()
        if not part:
            continue
        if "-" in part:
            bounds = part.split("-")
            if len(bounds) != 2 or not bounds[0].strip().isdigit() or not bounds[1].strip().isdigit():
                raise ValueError(f"Invalid page range: '{part}'.")
            start_p = int(bounds[0].strip())
            end_p = int(bounds[1].strip())
            if start_p < 1 or end_p > total_pages or start_p > end_p:
                raise ValueError(
                    f"Page range '{part}' is out of bounds (valid: 1-{total_pages})."
                )
            for p in range(start_p - 1, end_p):
                if p not in seen:
                    seen.add(p)
                    indices.append(p)
        else:
            if not part.isdigit():
                raise ValueError(f"Invalid page number: '{part}'.")
            page_num = int(part)
            if page_num < 1 or page_num > total_pages:
                raise ValueError(
                    f"Page {page_num} is out of bounds (valid: 1-{total_pages})."
                )
            idx = page_num - 1
            if idx not in seen:
                seen.add(idx)
                indices.append(idx)

    if not indices:
        raise ValueError("No valid pages selected.")
    return indices


def _sanitize_range_tag(page_ranges: str | None) -> str:
    if not page_ranges:
        return ""
    cleaned = page_ranges.strip().replace(" ", "").replace(",", "_")
    safe = "".join(ch for ch in cleaned if ch.isdigit() or ch in ("-", "_"))
    return f"_p{safe}" if safe else ""


def build_pdf_output_path(
    mode: str,
    input_paths: list[str],
    output_path: str | None,
    output_dir: str,
    extract_format: str = "1 PDF",
    page_ranges: str | None = None,
) -> str:
    """Returns explicit output path or a distinct per-format folder/file default in <output_dir>/."""
    first_stem = os.path.splitext(os.path.basename(input_paths[0]))[0] if input_paths else "document"

    if mode == "Split / Extract Pages" and extract_format in ("Split PDFs", "PNG", "JPG"):
        if output_path:
            return os.path.abspath(output_path)
        suffix_map = {"Split PDFs": "_split_pdfs", "PNG": "_png", "JPG": "_jpg"}
        return os.path.abspath(os.path.join(output_dir, f"{first_stem}{suffix_map[extract_format]}"))

    default_ext = ".docx" if mode == "PDF to DOCX" else ".pdf"
    if output_path:
        base, ext = os.path.splitext(os.path.abspath(output_path))
        return f"{base}{ext.lower() or default_ext}"

    os.makedirs(output_dir, exist_ok=True)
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
            os.remove(temp_path)
        raise


def merge_pdfs(
    input_paths: list[str],
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
) -> str:
    """Merges multiple PDF files in order into a single PDF."""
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
        if progress_callback is not None:
            progress_callback(f"Reading {idx}/{total}: {os.path.basename(pdf_path)}", (idx - 1) / total * 0.85)
        reader = PdfReader(pdf_path)
        for page in reader.pages:
            writer.add_page(page)
            total_pages += 1

    if progress_callback is not None:
        progress_callback("Writing merged PDF...", 0.9)

    _atomic_write_pdf(writer, output_abs)

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    print(f"Merged {total} PDFs ({total_pages} pages) -> '{output_abs}' ({out_kb:.1f} KB)")
    return output_abs


def split_extract_pdf(
    input_path: str,
    page_ranges: str,
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
) -> str:
    """Extracts specified 1-based page numbers/ranges into a single new PDF."""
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
        if progress_callback is not None:
            progress_callback(f"Extracting page {page_idx + 1} ({i}/{total_sel})...", 0.2 + 0.65 * (i / total_sel))
        writer.add_page(reader.pages[page_idx])

    if progress_callback is not None:
        progress_callback("Writing extracted PDF...", 0.9)

    _atomic_write_pdf(writer, output_abs)

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    print(f"Extracted {total_sel} page(s) -> '{output_abs}' ({out_kb:.1f} KB)")
    return output_abs


def split_pdf_to_individual_pdfs(
    input_path: str,
    page_ranges: str,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
) -> list[str]:
    """Splits each selected 1-based page into its own standalone PDF inside output_dir."""
    input_abs = os.path.abspath(input_path)
    if not os.path.isfile(input_abs):
        raise FileNotFoundError(f"PDF not found: {input_path}")
    if os.path.splitext(input_abs)[1].lower() != ".pdf":
        raise ValueError("Input must be a .pdf file.")

    from pypdf import PdfReader, PdfWriter

    if progress_callback is not None:
        progress_callback("Reading PDF...", 0.1)

    reader = PdfReader(input_abs)
    total_pages = len(reader.pages)
    selected_indices = parse_page_ranges(page_ranges, total_pages)
    pad = max(2, len(str(total_pages)))

    dest_dir = os.path.abspath(output_dir)
    os.makedirs(dest_dir, exist_ok=True)
    saved_paths: list[str] = []
    total_sel = len(selected_indices)

    for i, page_idx in enumerate(selected_indices, start=1):
        page_num = page_idx + 1
        out_file = os.path.join(dest_dir, f"page_{page_num:0{pad}d}.pdf")
        if os.path.exists(out_file) and not force:
            raise FileExistsError(
                f"Output already exists: '{out_file}'. Enable Overwrite to replace."
            )

        if progress_callback is not None:
            progress_callback(f"Splitting page {page_num} ({i}/{total_sel})...", 0.1 + 0.85 * (i / total_sel))

        writer = PdfWriter()
        writer.add_page(reader.pages[page_idx])
        _atomic_write_pdf(writer, out_file)
        saved_paths.append(out_file)

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    print(f"Split {len(saved_paths)} page(s) into individual PDFs -> '{dest_dir}'")
    return saved_paths


def pdf_to_images(
    input_path: str,
    page_ranges: str,
    output_dir: str = "pdf_out",
    image_format: str = "PNG",
    dpi: int = 200,
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
) -> list[str]:
    """Renders selected 1-based PDF pages to PNG or JPG images inside output_dir."""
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

    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise RuntimeError(
            "PDF-to-Image extraction requires 'pypdfium2'. Install with: uv pip install pypdfium2"
        ) from exc

    dest_dir = os.path.abspath(output_dir)
    os.makedirs(dest_dir, exist_ok=True)

    if progress_callback is not None:
        progress_callback("Opening PDF...", 0.1)

    doc = pdfium.PdfDocument(input_abs)
    saved_paths: list[str] = []
    try:
        total_pages = len(doc)
        selected_indices = parse_page_ranges(page_ranges, total_pages)
        pad = max(2, len(str(total_pages)))
        scale = max(float(dpi), 72.0) / 72.0
        total_sel = len(selected_indices)

        for i, page_idx in enumerate(selected_indices, start=1):
            page_num = page_idx + 1
            out_file = os.path.join(dest_dir, f"page_{page_num:0{pad}d}{ext}")
            if os.path.exists(out_file) and not force:
                raise FileExistsError(
                    f"Output already exists: '{out_file}'. Enable Overwrite to replace."
                )

            if progress_callback is not None:
                progress_callback(
                    f"Rendering page {page_num} ({i}/{total_sel})...",
                    0.1 + 0.85 * ((i - 1) / total_sel),
                )

            page = doc[page_idx]
            bitmap = page.render(scale=scale)  # type: ignore[arg-type]
            pil_img = bitmap.to_pil()
            try:
                fd, temp_path = tempfile.mkstemp(suffix=ext, dir=dest_dir)
                os.close(fd)
                try:
                    if pil_fmt == "JPEG":
                        pil_img.convert("RGB").save(temp_path, format="JPEG", quality=92)
                    else:
                        pil_img.save(temp_path, format="PNG")
                    os.replace(temp_path, out_file)
                except BaseException:
                    if os.path.exists(temp_path):
                        os.remove(temp_path)
                    raise
            finally:
                pil_img.close()
                bitmap.close()
                page.close()

            saved_paths.append(out_file)
    finally:
        doc.close()

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    print(f"Rendered {len(saved_paths)} page(s) as {fmt_upper} ({dpi} DPI) -> '{dest_dir}'")
    return saved_paths


def pdf_to_docx(
    input_path: str,
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
) -> str:
    """Converts a digital PDF file into an editable Word (.docx) document using pdf2docx."""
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
        cv.convert(temp_path)
    except BaseException:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        raise
    finally:
        cv.close()

    os.replace(temp_path, output_abs)

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    print(f"Converted PDF to DOCX -> '{output_abs}' ({out_kb:.1f} KB)")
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


def docx_to_pdf(
    input_path: str,
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
) -> str:
    """Converts a Word (.docx) document to PDF via Microsoft Word COM (Windows) or LibreOffice."""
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

    # Strategy 1: Microsoft Word COM on Windows (exact layout fidelity, no extra heavy runtime)
    word_err: Exception | None = None
    if os.name == "nt":
        try:
            import pythoncom  # type: ignore[import-not-found]
            import win32com.client  # type: ignore[import-not-found]

            pythoncom.CoInitialize()
            word = None
            doc = None
            try:
                word = win32com.client.DispatchEx("Word.Application")
                word.Visible = False
                word.DisplayAlerts = 0
                doc = word.Documents.Open(input_abs, ReadOnly=True)
                fd, temp_pdf = tempfile.mkstemp(suffix=".pdf", dir=dest_dir)
                os.close(fd)
                try:
                    doc.SaveAs(os.path.abspath(temp_pdf), FileFormat=17)  # 17 = wdFormatPDF
                    os.replace(temp_pdf, output_abs)
                except BaseException:
                    if os.path.exists(temp_pdf):
                        os.remove(temp_pdf)
                    raise
            finally:
                if doc is not None:
                    doc.Close(False)
                if word is not None:
                    word.Quit()
                pythoncom.CoUninitialize()

            if progress_callback is not None:
                progress_callback("Completed", 1.0)
            out_kb = os.path.getsize(output_abs) / 1024
            print(f"Converted DOCX to PDF (Word) -> '{output_abs}' ({out_kb:.1f} KB)")
            return output_abs
        except Exception as exc:
            word_err = exc

    # Strategy 2: LibreOffice headless CLI fallback
    soffice = _find_libreoffice()
    if soffice:
        with tempfile.TemporaryDirectory(prefix="media_util_lo_") as tmp_dir:
            res = subprocess.run(
                [soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp_dir, input_abs],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=_NO_WINDOW,
            )
            stem = os.path.splitext(os.path.basename(input_abs))[0]
            produced = os.path.join(tmp_dir, f"{stem}.pdf")
            if res.returncode != 0 or not os.path.isfile(produced):
                raise RuntimeError(f"LibreOffice conversion failed: {res.stderr.strip() or res.stdout.strip()}")
            shutil.move(produced, output_abs)

        if progress_callback is not None:
            progress_callback("Completed", 1.0)
        out_kb = os.path.getsize(output_abs) / 1024
        print(f"Converted DOCX to PDF (LibreOffice) -> '{output_abs}' ({out_kb:.1f} KB)")
        return output_abs

    hint = f" (Word COM error: {word_err})" if word_err else ""
    raise RuntimeError(
        "DOCX to PDF requires either Microsoft Word (with pywin32) or LibreOffice installed." + hint
    )


def images_to_pdf(
    image_paths: list[str],
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
) -> str:
    """Converts one or more images into a multi-page PDF."""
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

    from PIL import Image, ImageOps

    rgb_pages: list[Image.Image] = []
    total = len(abs_images)

    try:
        for idx, img_path in enumerate(abs_images, start=1):
            if progress_callback is not None:
                progress_callback(
                    f"Processing image {idx}/{total}: {os.path.basename(img_path)}",
                    (idx - 1) / total * 0.85,
                )
            with Image.open(img_path) as raw_img:
                oriented = ImageOps.exif_transpose(raw_img)
                if oriented.mode in ("RGBA", "LA") or (
                    oriented.mode == "P" and "transparency" in oriented.info
                ):
                    rgba = oriented.convert("RGBA")
                    white_bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    white_bg.paste(rgba, mask=rgba.split()[3])
                    rgb_pages.append(white_bg)
                else:
                    rgb_pages.append(oriented.convert("RGB"))

        if progress_callback is not None:
            progress_callback("Saving PDF...", 0.9)

        dest_dir = os.path.dirname(output_abs) or "."
        os.makedirs(dest_dir, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(suffix=".pdf", dir=dest_dir)
        os.close(fd)
        try:
            first_page, *rest_pages = rgb_pages
            first_page.save(
                temp_path,
                format="PDF",
                resolution=150.0,
                save_all=True,
                append_images=rest_pages,
            )
            os.replace(temp_path, output_abs)
        except BaseException:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise
    finally:
        for im in rgb_pages:
            im.close()

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    print(f"Converted {total} image(s) -> '{output_abs}' ({out_kb:.1f} KB)")
    return output_abs
