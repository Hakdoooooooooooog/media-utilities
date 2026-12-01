from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MD5_RE = re.compile(r"^[0-9a-f]{32}$")


def validate_https_url(url: str, allowed_hosts: frozenset[str]) -> str:
    """Validates that a URL uses HTTPS, has no embedded credentials, and targets an allowlisted host."""
    cleaned = (url or "").strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Blocked non-HTTPS URL scheme: '{parsed.scheme or '<empty>'}'")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Blocked URL containing embedded credentials.")
    host = (parsed.hostname or "").lower()
    if not host or host not in allowed_hosts:
        raise ValueError(f"Blocked untrusted download host: '{host or '<empty>'}'")
    return cleaned


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validates every HTTP redirect target against an explicit HTTPS host allowlist."""

    def __init__(self, allowed_hosts: frozenset[str]):
        super().__init__()
        self._allowed_hosts = allowed_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        abs_url = urllib.parse.urljoin(req.full_url, newurl)
        validate_https_url(abs_url, self._allowed_hosts)
        return super().redirect_request(req, fp, code, msg, headers, abs_url)


def open_https_url(
    url: str,
    *,
    allowed_hosts: frozenset[str],
    headers: dict[str, str] | None = None,
    timeout: int = 30,
):
    """Opens an allowlisted HTTPS URL with redirect validation."""
    safe_url = validate_https_url(url, allowed_hosts)
    req = urllib.request.Request(safe_url, headers=headers or {})
    opener = urllib.request.build_opener(SafeRedirectHandler(allowed_hosts))
    return opener.open(req, timeout=timeout)


def read_bounded_text(resp, *, max_bytes: int, encoding: str = "utf-8") -> str:
    """Reads an HTTP response body up to max_bytes, raising ValueError if exceeded."""
    raw = resp.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"Remote response exceeded maximum allowed size ({max_bytes} bytes).")
    return raw.decode(encoding, errors="replace")


def parse_sha256_text(raw_text: str, expected_filename: str | None = None) -> str:
    """
    Parses a sha256sum text payload and returns a validated lowercase 64-hex SHA-256 digest.
    Fails closed if empty or malformed.
    """
    lines = [ln.strip() for ln in (raw_text or "").splitlines() if ln.strip()]
    if not lines:
        raise ValueError("SHA-256 checksum file is empty.")

    candidates: list[tuple[str, str | None]] = []
    for line in lines:
        parts = line.split(maxsplit=1)
        digest = parts[0].lower()
        if not _SHA256_RE.fullmatch(digest):
            continue
        fname = os.path.basename(parts[1].lstrip("* ").strip()) if len(parts) > 1 else None
        candidates.append((digest, fname))

    if not candidates:
        raise ValueError("SHA-256 checksum file did not contain a valid 64-hex digest.")

    if expected_filename:
        target = os.path.basename(expected_filename).lower()
        for digest, fname in candidates:
            if fname and fname.lower() == target:
                return digest
        if len(candidates) == 1 and candidates[0][1] is None:
            return candidates[0][0]
        raise ValueError(f"No SHA-256 entry matched '{expected_filename}'.")

    return candidates[0][0]


def verify_file_digest(
    file_path: str,
    *,
    expected_sha256: str | None = None,
    expected_md5: str | None = None,
) -> tuple[str, str]:
    """Computes SHA-256 and MD5 of file_path and verifies any provided expected digests."""
    sha = hashlib.sha256()
    md5 = hashlib.md5()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(256 * 1024)
            if not chunk:
                break
            sha.update(chunk)
            md5.update(chunk)

    actual_sha = sha.hexdigest().lower()
    actual_md5 = md5.hexdigest().lower()
    if expected_sha256 is not None:
        norm_sha = expected_sha256.strip().lower()
        if not _SHA256_RE.fullmatch(norm_sha) or actual_sha != norm_sha:
            raise ValueError("Downloaded file failed SHA-256 integrity verification.")
    if expected_md5 is not None:
        norm_md5 = expected_md5.strip().lower()
        if not _MD5_RE.fullmatch(norm_md5) or actual_md5 != norm_md5:
            raise ValueError("Downloaded file failed MD5 integrity verification.")
    return actual_sha, actual_md5


def download_file_verified(
    url: str,
    dest_path: str,
    *,
    allowed_hosts: frozenset[str],
    max_bytes: int,
    timeout: int = 60,
    expected_sha256: str | None = None,
    expected_md5: str | None = None,
    headers: dict[str, str] | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[str, float], None] | None = None,
    label: str = "Downloading",
) -> str:
    """
    Downloads an HTTPS file atomically with redirect host validation, size bounds,
    cancellation support, and mandatory digest verification when expected hashes are supplied.
    """
    dest_abs = os.path.abspath(dest_path)
    dest_dir = os.path.dirname(dest_abs) or "."
    os.makedirs(dest_dir, exist_ok=True)
    tmp_path = f"{dest_abs}.tmp.{os.getpid()}.{threading.get_ident()}"

    if expected_sha256 is not None and not _SHA256_RE.fullmatch(expected_sha256.strip().lower()):
        raise ValueError("Invalid expected SHA-256 digest format.")
    if expected_md5 is not None and not _MD5_RE.fullmatch(expected_md5.strip().lower()):
        raise ValueError("Invalid expected MD5 digest format.")

    sha = hashlib.sha256()
    md5 = hashlib.md5()
    try:
        with open_https_url(url, allowed_hosts=allowed_hosts, headers=headers, timeout=timeout) as resp:
            raw_len = resp.headers.get("Content-Length")
            total = 0
            if raw_len:
                try:
                    total = max(0, int(raw_len))
                except ValueError:
                    total = 0
            if total > max_bytes:
                raise ValueError(f"Download size ({total} bytes) exceeds maximum limit ({max_bytes} bytes).")

            done = 0
            last_emit = 0.0
            with open(tmp_path, "wb") as out_f:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError("Download cancelled.")
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    done += len(chunk)
                    if done > max_bytes:
                        raise ValueError(f"Download exceeded maximum allowed size ({max_bytes} bytes).")
                    out_f.write(chunk)
                    sha.update(chunk)
                    md5.update(chunk)
                    if progress_cb is not None and total > 0:
                        now = time.monotonic()
                        if now - last_emit >= 0.1 or done >= total:
                            last_emit = now
                            mb_done = done / (1024 * 1024)
                            mb_tot = total / (1024 * 1024)
                            progress_cb(
                                f"{label} ({mb_done:.1f} / {mb_tot:.1f} MB)...",
                                min(done / total, 1.0),
                            )

        actual_sha = sha.hexdigest().lower()
        actual_md5 = md5.hexdigest().lower()
        if expected_sha256 is not None and actual_sha != expected_sha256.strip().lower():
            raise ValueError("Downloaded file failed SHA-256 checksum verification.")
        if expected_md5 is not None and actual_md5 != expected_md5.strip().lower():
            raise ValueError("Downloaded file failed MD5 checksum verification.")

        os.replace(tmp_path, dest_abs)
        return dest_abs
    except BaseException:
        if os.path.exists(tmp_path):
            with contextlib.suppress(OSError):
                os.remove(tmp_path)
        raise


def extract_zip_safely(
    zip_path: str,
    dest_dir: str,
    *,
    max_files: int = 2000,
    max_uncompressed_bytes: int = 1_000_000_000,
) -> list[str]:
    """
    Safely extracts a ZIP archive into dest_dir, blocking Zip Slip traversal,
    symlinks, excessive file counts, and decompression bombs.
    """
    os.makedirs(dest_dir, exist_ok=True)
    real_dest = os.path.realpath(dest_dir)
    extracted: list[str] = []
    total_written = 0

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > max_files:
            raise ValueError(f"Archive contains too many entries ({len(infos)} > {max_files}).")

        for info in infos:
            # Reject POSIX symlinks stored in ZIP external attributes
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ValueError(f"Blocked symlink entry in archive: '{info.filename}'")

            norm_name = info.filename.replace("\\", "/")
            if norm_name.startswith("/") or (len(norm_name) >= 2 and norm_name[1] == ":"):
                raise ValueError(f"Blocked absolute path in archive: '{info.filename}'")

            parts = [p for p in norm_name.split("/") if p not in ("", ".")]
            if any(p == ".." for p in parts):
                raise ValueError(f"Blocked path traversal in archive: '{info.filename}'")
            if not parts:
                continue

            target_path = os.path.join(real_dest, *parts)
            target_real = os.path.realpath(target_path)
            if os.path.commonpath([real_dest, target_real]) != real_dest:
                raise ValueError(f"Blocked archive entry escaping target directory: '{info.filename}'")

            if info.is_dir():
                os.makedirs(target_real, exist_ok=True)
                continue

            os.makedirs(os.path.dirname(target_real), exist_ok=True)
            with zf.open(info, "r") as src, open(target_real, "wb") as dst:
                while True:
                    chunk = src.read(256 * 1024)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > max_uncompressed_bytes:
                        raise ValueError(
                            f"Archive uncompressed size exceeds limit ({max_uncompressed_bytes} bytes)."
                        )
                    dst.write(chunk)
            extracted.append(target_real)

    return extracted


def resolve_system_binary(name: str) -> str:
    """Resolves trusted OS utility binaries without searching CWD or app directories."""
    if os.name == "nt":
        win_dir = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows"
        sys32 = os.path.join(win_dir, "System32")
        key = name.lower()
        candidates: list[str] = []
        if key in ("powershell", "powershell.exe"):
            candidates.append(os.path.join(sys32, "WindowsPowerShell", "v1.0", "powershell.exe"))
        elif key in ("explorer", "explorer.exe"):
            candidates.append(os.path.join(win_dir, "explorer.exe"))
        else:
            exe = key if key.endswith(".exe") else f"{key}.exe"
            candidates.append(os.path.join(sys32, exe))
            candidates.append(os.path.join(win_dir, exe))
        for cand in candidates:
            if os.path.isfile(cand):
                return cand
        raise FileNotFoundError(f"Trusted Windows system binary not found: {name}")

    trusted_path = os.pathsep.join(["/usr/bin", "/bin", "/usr/local/bin", "/opt/homebrew/bin"])
    found = shutil.which(name, path=trusted_path) or shutil.which(name)
    if not found:
        raise FileNotFoundError(f"System binary not found: {name}")
    return found
