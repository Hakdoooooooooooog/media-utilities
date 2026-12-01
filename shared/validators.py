from __future__ import annotations

import math
import os
import re

from shared.paths import is_dir_writable_probe

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f]")
_INVALID_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WIN_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def clean_path(raw: str | None) -> str:
    """Strips whitespace, surrounding quotes, and all ASCII control characters from a path."""
    if not raw:
        return ""
    cleaned = _CONTROL_CHARS_RE.sub("", str(raw)).strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def sanitize_filename(name: str, fallback: str = "output", max_len: int = 120) -> str:
    """Sanitizes a filename stem or folder leaf to be safe on Windows, macOS, and Linux."""
    cleaned = _INVALID_WIN_CHARS_RE.sub("_", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        return fallback
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    if not cleaned:
        return fallback
    base_stem = cleaned.split(".", 1)[0].strip().upper()
    if base_stem in _RESERVED_WIN_NAMES:
        cleaned = f"_{cleaned}"
        if len(cleaned) > max_len:
            cleaned = cleaned[:max_len].rstrip(" .")
    return cleaned or fallback


def dedupe_and_filter_files(
    new_paths: list[str],
    existing_paths: list[str] | tuple[str, ...] = (),
    allowed_exts: set[str] | None = None,
) -> tuple[list[str], int, int]:
    """
    Validates, normalizes, and deduplicates file paths.
    Returns (accepted_paths, skipped_duplicates, skipped_invalid).
    """
    seen = {os.path.normcase(os.path.abspath(p)) for p in existing_paths if p}
    accepted: list[str] = []
    skipped_dupes = 0
    skipped_invalid = 0

    for raw in new_paths:
        p = clean_path(raw)
        if not p or not os.path.isfile(p):
            skipped_invalid += 1
            continue
        try:
            if os.path.getsize(p) <= 0:
                skipped_invalid += 1
                continue
        except OSError:
            skipped_invalid += 1
            continue

        ext = os.path.splitext(p)[1].lower()
        if allowed_exts is not None and ext not in allowed_exts:
            skipped_invalid += 1
            continue

        abs_p = os.path.abspath(p)
        norm = os.path.normcase(abs_p)
        if norm in seen:
            skipped_dupes += 1
            continue

        seen.add(norm)
        accepted.append(abs_p)

    return accepted, skipped_dupes, skipped_invalid


def validate_positive_float(
    raw: str, label: str = "Value", min_val: float = 0.01, max_val: float = 100_000.0
) -> float:
    """Parses a finite positive float within [min_val, max_val]."""
    text = (raw or "").strip()
    try:
        val = float(text)
    except ValueError as exc:
        raise ValueError(f"{label} must be a valid number.") from exc
    if not math.isfinite(val):
        raise ValueError(f"{label} must be a finite number.")
    if val < min_val:
        raise ValueError(f"{label} must be at least {min_val:g}.")
    if val > max_val:
        raise ValueError(f"{label} cannot exceed {max_val:g}.")
    return val


def sanitize_output_file_path(
    raw: str | None,
    default_ext: str,
    input_paths: list[str] | tuple[str, ...] = (),
    allowed_exts: set[str] | None = None,
) -> str | None:
    """Cleans and validates a user-provided output file path; returns None if empty."""
    cleaned = clean_path(raw)
    if not cleaned:
        return None
    if os.path.isdir(cleaned):
        raise ValueError("Output path points to an existing folder; specify a file path instead.")

    abs_p = os.path.abspath(cleaned)
    parent = os.path.dirname(abs_p)
    base = os.path.basename(abs_p)
    stem, ext = os.path.splitext(base)
    safe_stem = sanitize_filename(stem, fallback="output")

    norm_default = default_ext.lower() if default_ext.startswith(".") else f".{default_ext.lower()}"
    if ext:
        base_ext = ext.split(":", 1)[0]
        clean_ext = "." + _INVALID_WIN_CHARS_RE.sub("", base_ext.lstrip(".")).strip().lower()
        norm_ext = clean_ext if len(clean_ext) > 1 else norm_default
    else:
        norm_ext = norm_default

    if allowed_exts is not None and norm_ext not in allowed_exts:
        raise ValueError(f"Unsupported output extension '{norm_ext}'.")

    final_path = os.path.join(parent, f"{safe_stem}{norm_ext}")
    real_final = os.path.normcase(os.path.realpath(final_path))
    for inp in input_paths:
        if inp and os.path.normcase(os.path.realpath(inp)) == real_final:
            raise ValueError("Output file path cannot be the same as an input file.")
    return final_path


def sanitize_output_dir_path(raw: str | None) -> str | None:
    """Cleans and validates a user-provided output folder path; returns None if empty."""
    cleaned = clean_path(raw)
    if not cleaned:
        return None
    if os.path.isfile(cleaned):
        raise ValueError("Output folder path points to an existing file; choose a folder instead.")
    abs_p = os.path.abspath(cleaned)
    parent = os.path.dirname(abs_p)
    leaf = os.path.basename(abs_p)
    if leaf:
        abs_p = os.path.join(parent, sanitize_filename(leaf, fallback="output"))
    return abs_p


def validate_writable_dir(dir_path: str) -> str:
    """
    Validates that dir_path (or its nearest existing ancestor) is writable without creating
    missing directories prematurely.
    """
    abs_dir = os.path.abspath(dir_path)
    drive, _ = os.path.splitdrive(abs_dir)
    if drive and not os.path.exists(drive + os.sep):
        raise ValueError(f"Drive '{drive}' does not exist or is not accessible.")
    if os.path.isfile(abs_dir):
        raise ValueError(f"Output directory is not a valid folder: '{abs_dir}'.")

    probe_target = abs_dir
    while not os.path.exists(probe_target):
        parent = os.path.dirname(probe_target)
        if not parent or parent == probe_target:
            break
        probe_target = parent

    if not os.path.isdir(probe_target):
        raise ValueError(f"Output directory parent is not a valid folder: '{probe_target}'.")
    if not is_dir_writable_probe(probe_target):
        raise ValueError(f"Output directory is not writable: '{abs_dir}'.")
    return abs_dir


def ensure_writable_dir(dir_path: str) -> str:
    """Validates, creates if missing, and verifies writability of dir_path."""
    abs_dir = validate_writable_dir(dir_path)
    try:
        os.makedirs(abs_dir, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"Cannot create output directory '{abs_dir}': {exc}") from exc
    if not is_dir_writable_probe(abs_dir):
        raise ValueError(f"Output directory is not writable: '{abs_dir}'.")
    return abs_dir


def validate_page_ranges_expr(range_expr: str, total_pages: int, max_pages: int = 50_000) -> list[int]:
    """Parses 1-based page ranges (e.g. '1-3, 5') into sorted unique 0-based indices with bounds checks."""
    if total_pages <= 0:
        raise ValueError("PDF has 0 pages.")
    if total_pages > max_pages:
        raise ValueError(f"PDF page count ({total_pages}) exceeds supported limit ({max_pages}).")

    cleaned = (range_expr or "").strip()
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
                raise ValueError(f"Page range '{part}' is out of bounds (valid: 1-{total_pages}).")
            for p in range(start_p - 1, end_p):
                if p not in seen:
                    seen.add(p)
                    indices.append(p)
        else:
            if not part.isdigit():
                raise ValueError(f"Invalid page number: '{part}'.")
            page_num = int(part)
            if page_num < 1 or page_num > total_pages:
                raise ValueError(f"Page {page_num} is out of bounds (valid: 1-{total_pages}).")
            idx = page_num - 1
            if idx not in seen:
                seen.add(idx)
                indices.append(idx)

    if not indices:
        raise ValueError("No valid pages selected.")
    return indices
