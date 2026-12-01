from __future__ import annotations

import io
import json
import threading

import pytest

from shared.updater_core import (
    ReleaseInfo,
    build_combined_history_markdown,
    download_and_apply_windows_update,
    fetch_release_history,
    format_release_date,
    select_windows_release_assets,
)
from shared.version import is_newer_version, parse_semver


def test_semver_prerelease_precedence() -> None:
    assert parse_semver("v1.2.0-beta.1") < parse_semver("1.2.0")
    assert parse_semver("v0.0.0-dev") < parse_semver("v0.0.1")
    assert is_newer_version("v1.2.0", "1.2.0-beta.1") is True
    assert is_newer_version("v1.2.0-rc.1", "1.2.0") is False


def test_select_windows_release_assets_ignores_darwin() -> None:
    assets = [
        {
            "name": "MediaUtilities-darwin-arm64.zip",
            "browser_download_url": "https://github.com/Hakdoooooooooooog/media-utilities/releases/download/v1.1.0/MediaUtilities-darwin-arm64.zip",
        },
        {
            "name": "MediaUtilities-darwin-arm64.zip.sha256",
            "browser_download_url": "https://github.com/Hakdoooooooooooog/media-utilities/releases/download/v1.1.0/MediaUtilities-darwin-arm64.zip.sha256",
        },
        {
            "name": "MediaUtilities-win64.zip",
            "browser_download_url": "https://github.com/Hakdoooooooooooog/media-utilities/releases/download/v1.1.0/MediaUtilities-win64.zip",
        },
        {
            "name": "MediaUtilities-win64.zip.sha256",
            "browser_download_url": "https://github.com/Hakdoooooooooooog/media-utilities/releases/download/v1.1.0/MediaUtilities-win64.zip.sha256",
        },
    ]
    zip_url, sha_url = select_windows_release_assets(assets)
    assert zip_url is not None and zip_url.endswith("MediaUtilities-win64.zip")
    assert sha_url is not None and sha_url.endswith("MediaUtilities-win64.zip.sha256")


def test_select_windows_release_assets_ignores_untrusted_host() -> None:
    assets = [
        {
            "name": "MediaUtilities-win64.zip",
            "browser_download_url": "https://evil.example.com/MediaUtilities-win64.zip",
        }
    ]
    zip_url, sha_url = select_windows_release_assets(assets)
    assert zip_url is None and sha_url is None


def test_download_update_fails_closed_when_sha256_missing() -> None:
    rel = ReleaseInfo(
        version="2.0.0",
        tag_name="v2.0.0",
        name="v2.0.0",
        notes="notes",
        html_url="https://github.com/Hakdoooooooooooog/media-utilities/releases/tag/v2.0.0",
        zip_url="https://github.com/Hakdoooooooooooog/media-utilities/releases/download/v2.0.0/MediaUtilities-win64.zip",
        sha256_url=None,
    )
    with pytest.raises(RuntimeError, match="missing a required .sha256"):
        download_and_apply_windows_update(
            rel,
            progress_cb=lambda _m, _f: None,
            on_ready_to_exit=lambda: None,
            cancel_event=threading.Event(),
        )


def test_format_release_date() -> None:
    assert format_release_date("2026-11-28T10:15:00Z") == "2026-11-28"
    assert format_release_date("") == ""
    assert format_release_date("invalid") == ""


def test_fetch_release_history_filters_drafts(monkeypatch) -> None:
    payload = [
        {
            "tag_name": "v1.2.0-draft",
            "name": "Draft",
            "draft": True,
            "prerelease": False,
            "published_at": "2026-12-01T00:00:00Z",
            "body": "hidden",
            "html_url": "https://github.com/Hakdoooooooooooog/media-utilities/releases/tag/v1.2.0-draft",
            "assets": [],
        },
        {
            "tag_name": "v1.1.0",
            "name": "Media Utilities v1.1.0",
            "draft": False,
            "prerelease": False,
            "published_at": "2026-11-20T12:00:00Z",
            "body": "- Added VP9",
            "html_url": "https://github.com/Hakdoooooooooooog/media-utilities/releases/tag/v1.1.0",
            "assets": [],
        },
        {
            "tag_name": "v1.0.0-beta.1",
            "name": "Beta",
            "draft": False,
            "prerelease": True,
            "published_at": "2026-11-01T09:00:00Z",
            "body": "- Beta build",
            "html_url": "https://github.com/Hakdoooooooooooog/media-utilities/releases/tag/v1.0.0-beta.1",
            "assets": [],
        },
    ]

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    monkeypatch.setattr(
        "shared.updater_core.open_https_url",
        lambda *_a, **_k: _FakeResp(json.dumps(payload).encode("utf-8")),
    )

    history = fetch_release_history(limit=10)
    assert [r.tag_name for r in history] == ["v1.1.0", "v1.0.0-beta.1"]
    assert history[0].published_at == "2026-11-20T12:00:00Z"
    assert history[1].prerelease is True


def test_build_combined_history_markdown_markers() -> None:
    releases = [
        ReleaseInfo(
            version="1.2.0",
            tag_name="v1.2.0",
            name="v1.2.0",
            notes="- New feature",
            html_url="https://github.com/Hakdoooooooooooog/media-utilities/releases/tag/v1.2.0",
            zip_url=None,
            sha256_url=None,
            published_at="2026-12-01T00:00:00Z",
        ),
        ReleaseInfo(
            version="1.1.0",
            tag_name="v1.1.0",
            name="v1.1.0",
            notes="- Earlier fix",
            html_url="https://github.com/Hakdoooooooooooog/media-utilities/releases/tag/v1.1.0",
            zip_url=None,
            sha256_url=None,
            published_at="2026-11-15T00:00:00Z",
        ),
    ]
    md = build_combined_history_markdown(releases, current_version="1.1.0")
    assert "# v1.2.0  •  2026-12-01  •  Latest" in md
    assert "# v1.1.0  •  2026-11-15  •  Current" in md
    assert "---" in md
    assert "- New feature" in md
    assert "- Earlier fix" in md
