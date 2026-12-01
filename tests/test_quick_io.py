from __future__ import annotations

import os
import time

from shared.quick_io import (
    classify_paths,
    cleanup_clipboard_temp_files,
    parse_drop_paths,
    reveal_in_file_manager,
)


class _DummyTk:
    @staticmethod
    def splitlist(_raw: str):
        raise RuntimeError("unmatched brace")


class _DummyRoot:
    tk = _DummyTk()


def test_parse_drop_paths_handles_file_uri_and_fallback(tmp_path) -> None:
    f1 = tmp_path / "my file.png"
    f2 = tmp_path / "doc.pdf"
    f1.write_bytes(b"png")
    f2.write_bytes(b"pdf")

    uri = f1.as_uri()
    payload = f"{{{uri}}} {{{f2}}}"
    parsed = parse_drop_paths(_DummyRoot(), payload)
    assert parsed == [os.path.abspath(str(f1)), os.path.abspath(str(f2))]


def test_classify_paths_includes_tif(tmp_path) -> None:
    tif = tmp_path / "scan.tif"
    mp4 = tmp_path / "clip.mp4"
    pdf = tmp_path / "doc.pdf"
    docx = tmp_path / "note.docx"
    for p in (tif, mp4, pdf, docx):
        p.write_bytes(b"data")

    videos, images, pdfs, docxs = classify_paths([str(tif), str(mp4), str(pdf), str(docx)])
    assert videos == [os.path.abspath(str(mp4))]
    assert images == [os.path.abspath(str(tif))]
    assert pdfs == [os.path.abspath(str(pdf))]
    assert docxs == [os.path.abspath(str(docx))]


def test_reveal_in_file_manager_missing_dir_does_not_create(monkeypatch, tmp_path) -> None:
    def _fail_launch(*_args, **_kwargs) -> None:
        raise AssertionError("File manager should not be launched for a missing directory")

    monkeypatch.setattr(os, "startfile", _fail_launch, raising=False)
    monkeypatch.setattr("shared.quick_io.subprocess.Popen", _fail_launch)

    missing = tmp_path / "never_created"
    ok, _msg = reveal_in_file_manager(str(missing), str(missing))
    assert ok is False
    assert not missing.exists()


def test_reveal_in_file_manager_missing_file_opens_existing_parent(monkeypatch, tmp_path) -> None:
    launched: list[str] = []

    def _capture_startfile(path: str) -> None:
        launched.append(os.path.abspath(path))

    def _capture_popen(cmd, *_args, **_kwargs) -> None:
        launched.append(os.path.abspath(cmd[-1]))

    monkeypatch.setattr(os, "startfile", _capture_startfile, raising=False)
    monkeypatch.setattr("shared.quick_io.subprocess.Popen", _capture_popen)

    missing_file = tmp_path / "output.pdf"
    fallback_dir = tmp_path / "missing_fallback"
    ok, _msg = reveal_in_file_manager(str(missing_file), str(fallback_dir))
    assert ok is True
    assert launched == [os.path.abspath(str(tmp_path))]


def test_reveal_in_file_manager_existing_file_with_spaces_windows(monkeypatch, tmp_path) -> None:
    calls: list[tuple[object, dict]] = []

    def _capture_popen(cmd, *args, **kwargs) -> None:
        calls.append((cmd, kwargs))

    explorer_bin = r"C:\Windows\explorer.exe"
    monkeypatch.setattr("shared.quick_io.os.name", "nt")
    monkeypatch.setattr("shared.quick_io.resolve_system_binary", lambda _name: explorer_bin)
    monkeypatch.setattr("shared.quick_io.subprocess.Popen", _capture_popen)

    out_dir = tmp_path / "My Folder"
    out_dir.mkdir()
    out_file = out_dir / "my result_nobg.png"
    out_file.write_bytes(b"png")

    ok, _msg = reveal_in_file_manager(str(out_file), str(tmp_path))
    assert ok is True
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert isinstance(cmd, str)
    assert f'/select,"{os.path.abspath(str(out_file))}"' in cmd
    assert '"/select,' not in cmd
    assert kwargs.get("executable") == explorer_bin


def test_cleanup_clipboard_temp_files(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("shared.quick_io.CLIP_DIR", str(tmp_path))
    old_file = tmp_path / "clipboard_old.png"
    fresh_file = tmp_path / "clipboard_fresh.png"
    old_file.write_bytes(b"1")
    fresh_file.write_bytes(b"2")
    past = time.time() - 48 * 3600
    os.utime(old_file, (past, past))

    cleanup_clipboard_temp_files(max_age_hours=24.0)
    assert not old_file.exists()
    assert fresh_file.exists()
