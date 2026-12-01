from __future__ import annotations

import os

import pytest

from shared.validators import (
    clean_path,
    dedupe_and_filter_files,
    sanitize_filename,
    sanitize_output_dir_path,
    sanitize_output_file_path,
    validate_page_ranges_expr,
    validate_positive_float,
    validate_writable_dir,
)


def test_clean_path_strips_quotes_and_control_chars() -> None:
    assert clean_path('  "C:\\temp\\a\x00\n\t\rfile.mp4"  ') == "C:\\temp\\afile.mp4"
    assert clean_path("'sample.pdf'") == "sample.pdf"
    assert clean_path(None) == ""


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("CON", "_CON"),
        ("CON.txt", "_CON.txt"),
        ("nul.pdf", "_nul.pdf"),
        ("COM1.log", "_COM1.log"),
        ("hello:world*?.mp4", "hello_world__.mp4"),
        ("   ...   ", "output"),
    ],
)
def test_sanitize_filename_reserved_and_invalid_chars(raw: str, expected: str) -> None:
    assert sanitize_filename(raw) == expected


def test_sanitize_filename_reserved_after_truncation() -> None:
    assert sanitize_filename("CON extra", max_len=3) == "_CO" or sanitize_filename("CON   ", max_len=3) == "_CON"[:3]


def test_sanitize_output_file_path_collision_and_extensions(tmp_path) -> None:
    src = tmp_path / "video.mp4"
    src.write_bytes(b"123")
    with pytest.raises(ValueError, match="same as an input"):
        sanitize_output_file_path(str(src), ".mp4", [str(src)])

    with pytest.raises(ValueError, match="Unsupported output extension"):
        sanitize_output_file_path(str(tmp_path / "out.exe"), ".mp4", [str(src)], allowed_exts={".mp4"})

    cleaned = sanitize_output_file_path(str(tmp_path / "out.pdf:stream"), ".pdf", [], allowed_exts={".pdf"})
    assert cleaned is not None and cleaned.endswith(".pdf")


def test_sanitize_output_dir_path(tmp_path) -> None:
    f = tmp_path / "existing.txt"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="existing file"):
        sanitize_output_dir_path(str(f))

    out = sanitize_output_dir_path(str(tmp_path / "bad:leaf*"))
    assert out == os.path.join(str(tmp_path), "bad_leaf_")


def test_validate_writable_dir_does_not_create_missing_folder(tmp_path) -> None:
    target = tmp_path / "not_created_yet" / "nested"
    validated = validate_writable_dir(str(target))
    assert validated == os.path.abspath(str(target))
    assert not target.exists()


def test_dedupe_and_filter_files(tmp_path) -> None:
    a = tmp_path / "a.png"
    b = tmp_path / "b.png"
    empty = tmp_path / "empty.png"
    bad = tmp_path / "bad.txt"
    a.write_bytes(b"12")
    b.write_bytes(b"34")
    empty.write_bytes(b"")
    bad.write_text("hi", encoding="utf-8")

    accepted, dupes, invalid = dedupe_and_filter_files(
        [str(a), str(a), str(b), str(empty), str(bad), str(tmp_path / "missing.png")],
        existing_paths=[str(b)],
        allowed_exts={".png"},
    )
    assert accepted == [os.path.abspath(str(a))]
    assert dupes == 2
    assert invalid == 3


def test_validate_positive_float() -> None:
    assert validate_positive_float("25.5") == 25.5
    for bad in ("abc", "nan", "inf", "0", "-5", "200000"):
        with pytest.raises(ValueError):
            validate_positive_float(bad)


def test_validate_page_ranges_expr() -> None:
    assert validate_page_ranges_expr("1-3, 5, 2", 10) == [0, 1, 2, 4]
    with pytest.raises(ValueError):
        validate_page_ranges_expr("", 5)
    with pytest.raises(ValueError):
        validate_page_ranges_expr("1-11", 10)
    with pytest.raises(ValueError):
        validate_page_ranges_expr("1-3", 60_000, max_pages=50_000)
