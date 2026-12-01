from __future__ import annotations

import hashlib
import io
import os
import urllib.request
import zipfile

import pytest

from shared.security import (
    SafeRedirectHandler,
    download_file_verified,
    extract_zip_safely,
    parse_sha256_text,
    resolve_system_binary,
    validate_https_url,
)

ALLOWED = frozenset({"github.com", "objects.githubusercontent.com"})


def test_validate_https_url_enforcement() -> None:
    assert validate_https_url("https://github.com/org/repo", ALLOWED) == "https://github.com/org/repo"
    for bad in (
        "http://github.com/org/repo",
        "file:///C:/Windows/win.ini",
        "https://user:pass@github.com/org/repo",
        "https://evil.example.com/payload.zip",
    ):
        with pytest.raises(ValueError):
            validate_https_url(bad, ALLOWED)


def test_safe_redirect_handler_blocks_untrusted_redirect() -> None:
    handler = SafeRedirectHandler(ALLOWED)
    req = urllib.request.Request("https://github.com/latest")
    with pytest.raises(ValueError, match="untrusted download host"):
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.com/x.zip")
    with pytest.raises(ValueError, match="non-HTTPS"):
        handler.redirect_request(req, None, 302, "Found", {}, "http://github.com/x.zip")


def test_parse_sha256_text_strict() -> None:
    digest = "a" * 64
    other = "b" * 64
    assert parse_sha256_text(f"{digest}  MediaUtilities-win64.zip\n", "MediaUtilities-win64.zip") == digest
    assert (
        parse_sha256_text(f"{other}  other.zip\n{digest}  MediaUtilities-win64.zip\n", "MediaUtilities-win64.zip")
        == digest
    )
    for bad in ("", "   \n", "not-a-hash  file.zip", f"{'z' * 64}  file.zip"):
        with pytest.raises(ValueError):
            parse_sha256_text(bad)


def test_extract_zip_safely_blocks_traversal_symlink_and_bomb(tmp_path) -> None:
    # 1. Zip Slip path traversal
    slip_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(slip_zip, "w") as zf:
        zf.writestr("../escape.txt", "evil")
    with pytest.raises(ValueError, match="path traversal"):
        extract_zip_safely(str(slip_zip), str(tmp_path / "out1"))

    # 2. Symlink entry
    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        info = zipfile.ZipInfo("link.txt")
        info.external_attr = (0o120777) << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(ValueError, match="symlink"):
        extract_zip_safely(str(sym_zip), str(tmp_path / "out2"))

    # 3. Uncompressed byte cap (zip bomb defense)
    bomb_zip = tmp_path / "bomb.zip"
    with zipfile.ZipFile(bomb_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.bin", b"A" * 4096)
    with pytest.raises(ValueError, match="exceeds limit"):
        extract_zip_safely(str(bomb_zip), str(tmp_path / "out3"), max_uncompressed_bytes=1024)

    # 4. Valid extraction
    ok_zip = tmp_path / "ok.zip"
    with zipfile.ZipFile(ok_zip, "w") as zf:
        zf.writestr("app/hello.txt", "world")
    extracted = extract_zip_safely(str(ok_zip), str(tmp_path / "out4"))
    assert len(extracted) == 1
    assert os.path.isfile(extracted[0])


def test_download_file_verified_checks_hash_and_cleans_tmp(monkeypatch, tmp_path) -> None:
    payload = b"verified binary payload"
    good_sha = hashlib.sha256(payload).hexdigest()
    bad_sha = "0" * 64

    class _FakeResp(io.BytesIO):
        headers = {"Content-Length": str(len(payload))}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    monkeypatch.setattr("shared.security.open_https_url", lambda *a, **k: _FakeResp(payload))

    dest = tmp_path / "artifact.bin"
    with pytest.raises(ValueError, match="SHA-256"):
        download_file_verified(
            "https://github.com/a/b",
            str(dest),
            allowed_hosts=ALLOWED,
            max_bytes=1024,
            expected_sha256=bad_sha,
        )
    assert not dest.exists()
    assert not list(tmp_path.glob("*.tmp*"))

    out = download_file_verified(
        "https://github.com/a/b",
        str(dest),
        allowed_hosts=ALLOWED,
        max_bytes=1024,
        expected_sha256=good_sha,
    )
    assert out == os.path.abspath(str(dest))
    assert dest.read_bytes() == payload


def test_resolve_system_binary() -> None:
    if os.name == "nt":
        ps = resolve_system_binary("powershell.exe")
        assert ps.lower().endswith("powershell.exe") and os.path.isfile(ps)
