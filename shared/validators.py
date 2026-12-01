from __future__ import annotations

import math
import os
import re

_INVALID_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WIN_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def clean_path(raw: str | None) -> str:
    """Strips whitespace, surrounding quotes, and control/null characters from a path."""
    if not raw:
        return ""
    cleaned = raw.replace("\x00", "").strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def sanitize_filename(name: str, fallback: str = "output", max_len: int = 120) -> str:
    """Sanitizes a filename stem or folder leaf to be safe on Windows, macOS, and Linux."""
    cleaned = _INVALID_WIN_CHARS_RE.sub("_", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        return fallback
    if cleaned.upper() in _RESERVED_WIN_NAMES:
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
    norm_ext = ext.lower() if ext else (default_ext if default_ext.startswith(".") else f".{default_ext}")
    final_path = os.path.join(parent, f"{safe_stem}{norm_ext}")

    norm_final = os.path.normcase(final_path)
    for inp in input_paths:
        if inp and os.path.normcase(os.path.abspath(inp)) == norm_final:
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
    """Ensures dir_path (or its drive/parent) can be created and written to."""
    abs_dir = os.path.abspath(dir_path)
    drive, _ = os.path.splitdrive(abs_dir)
    if drive and not os.path.exists(drive + os.sep):
        raise ValueError(f"Drive '{drive}' does not exist or is not accessible.")
    try:
        os.makedirs(abs_dir, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"Cannot create output directory '{abs_dir}': {exc}") from exc
    if not os.path.isdir(abs_dir):
        raise ValueError(f"Output directory is not a valid folder: '{abs_dir}'.")
    if not os.access(abs_dir, os.W_OK):
        raise ValueError(f"Output directory is not writable: '{abs_dir}'.")
    return abs_dir
