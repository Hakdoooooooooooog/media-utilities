from collections.abc import Callable
import os
import shutil
import subprocess
import tempfile
import zipfile

from shared.validators import sanitize_filename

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
    output_path: str | None = None,
    output_dir: str = "pdf_out",
    force: bool = False,
    progress_callback: Callable[[str, float], None] | None = None,
) -> str:
    """Splits each selected 1-based page into its own PDF packaged inside a single .zip archive."""
    import io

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
            os.remove(temp_zip)
        raise

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    print(f"Split {total_sel} page(s) into ZIP -> '{output_abs}' ({out_kb:.1f} KB)")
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
) -> str:
    """Renders selected 1-based PDF pages to PNG or JPG images packaged inside a single .zip archive."""
    import io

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
        scale = max(float(dpi), 72.0) / 72.0
        total_sel = len(selected_indices)

        with zipfile.ZipFile(temp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for i, page_idx in enumerate(selected_indices, start=1):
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
                        pil_img.convert("RGB").save(buf, format="JPEG", quality=92)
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
            os.remove(temp_zip)
        raise
    finally:
        doc.close()

    if progress_callback is not None:
        progress_callback("Completed", 1.0)

    out_kb = os.path.getsize(output_abs) / 1024
    print(f"Rendered {total_sel} page(s) as {fmt_upper} ({dpi} DPI) -> '{output_abs}' ({out_kb:.1f} KB)")
    return output_abs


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

    # Strategy 3: Built-in offline fallback using python-docx + PyMuPDF Story (no Word/LibreOffice needed)
    if os.path.splitext(input_abs)[1].lower() == ".docx":
        try:
            _docx_to_pdf_builtin(input_abs, output_abs, progress_callback)
            out_kb = os.path.getsize(output_abs) / 1024
            print(
                f"Converted DOCX to PDF (built-in offline engine) -> '{output_abs}' ({out_kb:.1f} KB)"
            )
            return output_abs
        except Exception as builtin_exc:
            raise RuntimeError(
                f"DOCX to PDF failed (Word/LibreOffice unavailable; built-in fallback error: {builtin_exc})."
            ) from builtin_exc

    hint = f" (Word COM error: {word_err})" if word_err else ""
    raise RuntimeError(
        "Legacy .doc conversion requires Microsoft Word or LibreOffice installed (save as .docx for built-in conversion)." + hint
    )


def _docx_to_pdf_builtin(
    input_abs: str,
    output_abs: str,
    progress_callback: Callable[[str, float], None] | None = None,
) -> None:
    """Renders a .docx file to PDF offline using python-docx + PyMuPDF (fitz.Story)."""
    import html as html_mod
    import docx
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    import io
    import pymupdf  # Bundled with pdf2docx

    if progress_callback is not None:
        progress_callback("Parsing DOCX (built-in engine)...", 0.35)

    doc = docx.Document(input_abs)
    dest_dir = os.path.dirname(output_abs) or "."
    os.makedirs(dest_dir, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="media_util_docx_") as img_dir:
        img_counter = 0

        def _extract_run_images(run) -> list[str]:
            nonlocal img_counter
            tags: list[str] = []
            blips = run._element.xpath(".//*[local-name()='blip']")
            for blip in blips:
                r_id = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
                if not r_id or r_id not in doc.part.related_parts:
                    continue
                part = doc.part.related_parts[r_id]
                ext = os.path.splitext(str(part.partname))[1].lower() or ".png"
                if ext not in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"):
                    continue
                img_counter += 1
                fname = f"img_{img_counter}{ext}"
                with open(os.path.join(img_dir, fname), "wb") as img_f:
                    img_f.write(part.blob)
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
                    txt = f'<span style="color:#{run.font.color.rgb};">{txt}</span>'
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
        while more:
            device = writer.begin_page(mediabox)
            more, _ = story.place(where)
            story.draw(device)
            writer.end_page()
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