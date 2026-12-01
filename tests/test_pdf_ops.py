from __future__ import annotations

import os
import threading
import zipfile

import pytest
from PIL import Image

from builders.pdf_tools.pdf_ops import (
    format_page_ranges,
    get_pdf_page_count,
    images_to_pdf,
    merge_pdfs,
    parse_page_ranges,
    split_extract_pdf,
    split_pdf_to_individual_pdfs,
)
from shared.job_runner import JobCancelledError
from shared.panels.pdf_panel import merge_checkbox_selection_with_tail


def test_merge_checkbox_selection_preserves_pages_beyond_40() -> None:
    checks = [True, False] + [False] * 38  # 40 checkboxes, only page 1 checked
    merged = merge_checkbox_selection_with_tail(checks, "1-3, 41, 45-46", total_pages=50)
    assert merged == [0, 40, 44, 45]
    assert format_page_ranges(merged) == "1, 41, 45-46"


def test_images_to_pdf_merge_and_split_end_to_end(tmp_path) -> None:
    img1 = tmp_path / "img1.png"
    img2 = tmp_path / "img2.png"
    Image.new("RGBA", (64, 64), (255, 0, 0, 128)).save(img1)
    Image.new("RGB", (64, 64), (0, 255, 0)).save(img2)

    out_pdf1 = images_to_pdf([str(img1), str(img2)], output_dir=str(tmp_path / "out"), force=True)
    assert os.path.isfile(out_pdf1)
    assert get_pdf_page_count(out_pdf1) == 2

    out_pdf2 = images_to_pdf([str(img2)], output_path=str(tmp_path / "out2.pdf"), force=True)
    merged = merge_pdfs([out_pdf1, out_pdf2], output_dir=str(tmp_path / "out"), force=True)
    assert get_pdf_page_count(merged) == 3

    extracted = split_extract_pdf(merged, "1, 3", output_dir=str(tmp_path / "out"), force=True)
    assert get_pdf_page_count(extracted) == 2

    zip_out = split_pdf_to_individual_pdfs(merged, "1-2", output_dir=str(tmp_path / "out"), force=True)
    with zipfile.ZipFile(zip_out, "r") as zf:
        assert len(zf.namelist()) == 2


def test_pdf_ops_respects_cancel_event(tmp_path) -> None:
    img = tmp_path / "a.png"
    Image.new("RGB", (16, 16), (0, 0, 0)).save(img)
    ev = threading.Event()
    ev.set()
    with pytest.raises(JobCancelledError):
        images_to_pdf([str(img)], output_dir=str(tmp_path), cancel_event=ev)
    assert parse_page_ranges("1", 1) == [0]
