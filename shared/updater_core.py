from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

from shared.constants import GITHUB_ALLOWED_HOSTS, GITHUB_REPO
from shared.logging_setup import get_logger
from shared.paths import APP_PATHS
from shared.security import (
    download_file_verified,
    extract_zip_safely,
    open_https_url,
    parse_sha256_text,
    read_bounded_text,
    resolve_system_binary,
    validate_https_url,
)
from shared.version import get_app_version

logger = get_logger(__name__)

LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_LIST_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases"
_WIN_ASSET_RE = re.compile(r"(?:^|[-_.])(win|windows|win64|win32)(?:[-_.]|$)", re.IGNORECASE)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

MAX_API_JSON_BYTES = 2 * 1024 * 1024
MAX_SHA256_BYTES = 64 * 1024
MAX_UPDATE_ZIP_BYTES = 500 * 1024 * 1024
MAX_UPDATE_UNCOMPRESSED_BYTES = 1_500 * 1024 * 1024

_PS_UPDATER_SCRIPT = r"""param(
    [Parameter(Mandatory=$true)][int]$ParentPid,
    [Parameter(Mandatory=$true)][string]$SourceDir,
    [Parameter(Mandatory=$true)][string]$TargetDir,
    [Parameter(Mandatory=$true)][string]$ExePath,
    [Parameter(Mandatory=$true)][string]$StagingDir
)
$ErrorActionPreference = 'Stop'
try {
    Wait-Process -Id $ParentPid -Timeout 15 -ErrorAction SilentlyContinue
} catch {}
Start-Sleep -Milliseconds 300
& robocopy $SourceDir $TargetDir /E /R:5 /W:1 | Out-Null
$rc = $LASTEXITCODE
if ($rc -ge 8) {
    exit $rc
}
if (Test-Path -LiteralPath $ExePath) {
    Start-Process -FilePath $ExePath | Out-Null
}
if (Test-Path -LiteralPath $StagingDir) {
    $env:MU_CLEAN_DIR = $StagingDir
    $psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    Start-Process -FilePath $psExe -WindowStyle Hidden -ArgumentList @(
        '-NoProfile', '-Command',
        'Start-Sleep -Seconds 2; if ($env:MU_CLEAN_DIR -and (Test-Path -LiteralPath $env:MU_CLEAN_DIR)) { Remove-Item -LiteralPath $env:MU_CLEAN_DIR -Recurse -Force -ErrorAction SilentlyContinue }'
    ) | Out-Null
}
"""


@dataclass
class ReleaseInfo:
    version: str
    tag_name: str
    name: str
    notes: str
    html_url: str
    zip_url: str | None
    sha256_url: str | None
    published_at: str = ""
    prerelease: bool = False


def select_windows_release_assets(assets: list[dict]) -> tuple[str | None, str | None]:
    """Selects the Windows ZIP asset and its matching .sha256 sidecar using exact token matching."""
    zip_entries: list[tuple[str, str]] = []
    sha_entries: list[tuple[str, str]] = []

    for asset in assets:
        if not isinstance(asset, dict):
            continue
        raw_name = str(asset.get("name") or "").strip()
        raw_url = str(asset.get("browser_download_url") or "").strip()
        if not raw_name or not raw_url:
            continue
        try:
            safe_url = validate_https_url(raw_url, GITHUB_ALLOWED_HOSTS)
        except ValueError:
            logger.warning("Ignored untrusted release asset URL for '%s'", raw_name)
            continue

        low = raw_name.lower()
        if low.endswith(".zip"):
            zip_entries.append((raw_name, safe_url))
        elif low.endswith(".sha256"):
            sha_entries.append((raw_name, safe_url))

    chosen_zip_name: str | None = None
    chosen_zip_url: str | None = None
    for name, url in zip_entries:
        stem = name[:-4]
        if _WIN_ASSET_RE.search(stem):
            chosen_zip_name, chosen_zip_url = name, url
            break
    if chosen_zip_url is None and len(zip_entries) == 1:
        chosen_zip_name, chosen_zip_url = zip_entries[0]

    chosen_sha_url: str | None = None
    if chosen_zip_name:
        exact_sha = f"{chosen_zip_name}.sha256".lower()
        for name, url in sha_entries:
            if name.lower() == exact_sha:
                chosen_sha_url = url
                break
        if chosen_sha_url is None and len(sha_entries) == 1:
            chosen_sha_url = sha_entries[0][1]

    return chosen_zip_url, chosen_sha_url


def format_release_date(published_at: str) -> str:
    """Formats an ISO-8601 GitHub release timestamp into YYYY-MM-DD."""
    raw = (published_at or "").strip()
    if len(raw) >= 10 and raw[4] == "-" and raw[7] == "-" and raw[:4].isdigit():
        return raw[:10]
    return ""


def _parse_release_dict(data: dict) -> ReleaseInfo:
    tag = str(data.get("tag_name") or "").strip()
    version = tag.lstrip("vV") or "0.0.0"
    name = str(data.get("name") or tag or f"v{version}").strip()
    notes = str(data.get("body") or "No release notes provided.").strip()
    published_at = str(data.get("published_at") or data.get("created_at") or "").strip()
    prerelease = bool(data.get("prerelease", False))

    fallback_html = f"https://github.com/{GITHUB_REPO}/releases/latest"
    raw_html = str(data.get("html_url") or fallback_html).strip()
    try:
        html_url = validate_https_url(raw_html, GITHUB_ALLOWED_HOSTS)
    except ValueError:
        html_url = fallback_html

    assets = data.get("assets")
    zip_url, sha_url = select_windows_release_assets(assets if isinstance(assets, list) else [])

    return ReleaseInfo(
        version=version,
        tag_name=tag or f"v{version}",
        name=name,
        notes=notes,
        html_url=html_url,
        zip_url=zip_url,
        sha256_url=sha_url,
        published_at=published_at,
        prerelease=prerelease,
    )


def fetch_latest_release(timeout: int = 10) -> ReleaseInfo:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"MediaUtilities/{get_app_version()}",
    }
    with open_https_url(
        LATEST_RELEASE_API, allowed_hosts=GITHUB_ALLOWED_HOSTS, headers=headers, timeout=timeout
    ) as resp:
        payload = read_bounded_text(resp, max_bytes=MAX_API_JSON_BYTES)
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("Invalid GitHub release payload.")
    return _parse_release_dict(data)


def fetch_release_history(limit: int = 15, timeout: int = 10) -> list[ReleaseInfo]:
    """Fetches recent non-draft GitHub releases in reverse-chronological order."""
    clamped = max(1, min(int(limit), 30))
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"MediaUtilities/{get_app_version()}",
    }
    url = f"{RELEASES_LIST_API}?per_page={clamped}"
    with open_https_url(
        url, allowed_hosts=GITHUB_ALLOWED_HOSTS, headers=headers, timeout=timeout
    ) as resp:
        payload = read_bounded_text(resp, max_bytes=MAX_API_JSON_BYTES)
    data = json.loads(payload)
    if not isinstance(data, list):
        raise ValueError("Invalid GitHub releases list payload.")

    releases: list[ReleaseInfo] = []
    for item in data:
        if not isinstance(item, dict) or item.get("draft"):
            continue
        releases.append(_parse_release_dict(item))

    if not releases:
        return [fetch_latest_release(timeout=timeout)]
    return releases


def build_combined_history_markdown(releases: list[ReleaseInfo], current_version: str) -> str:
    """Renders multiple releases into a single chronological Markdown changelog."""
    if not releases:
        return "No release history available."

    cur_clean = (current_version or "").lstrip("vV")
    sections: list[str] = []
    for idx, rel in enumerate(releases):
        tags: list[str] = []
        if idx == 0:
            tags.append("Latest")
        if cur_clean and rel.version.lstrip("vV") == cur_clean:
            tags.append("Current")
        if rel.prerelease:
            tags.append("Pre-release")
        date_str = format_release_date(rel.published_at)
        meta_parts = [p for p in (date_str, ", ".join(tags)) if p]
        meta = f"  •  {'  •  '.join(meta_parts)}" if meta_parts else ""
        header = f"# {rel.tag_name}{meta}"
        subtitle = f"### {rel.name}" if rel.name and rel.name != rel.tag_name else ""
        body = rel.notes.strip() or "No release notes provided."
        block = "\n".join(part for part in (header, subtitle, "", body) if part is not None)
        sections.append(block)

    return "\n\n---\n\n".join(sections)


def download_and_apply_windows_update(
    release: ReleaseInfo,
    progress_cb: Callable[[str, float], None],
    on_ready_to_exit: Callable[[], object],
    cancel_event: threading.Event | None = None,
) -> None:
    if not release.zip_url:
        raise RuntimeError("No downloadable Windows ZIP asset was found on this release.")
    if not release.sha256_url:
        raise RuntimeError("Release is missing a required .sha256 checksum asset.")

    headers = {"User-Agent": f"MediaUtilities/{get_app_version()}"}
    progress_cb("Fetching SHA-256 checksum...", 0.03)
    with open_https_url(
        release.sha256_url, allowed_hosts=GITHUB_ALLOWED_HOSTS, headers=headers, timeout=20
    ) as resp:
        sha_text = read_bounded_text(resp, max_bytes=MAX_SHA256_BYTES)

    zip_filename = os.path.basename(urllib.parse.urlparse(release.zip_url).path) or None
    expected_hash = parse_sha256_text(sha_text, expected_filename=zip_filename)

    update_root = tempfile.mkdtemp(prefix="media_util_update_")
    zip_path = os.path.join(update_root, "update.zip")
    extract_dir = os.path.join(update_root, "extracted")
    os.makedirs(extract_dir, exist_ok=True)

    launched = False
    try:
        progress_cb(f"Downloading {release.tag_name}...", 0.05)

        def _dl_prog(msg: str, frac: float) -> None:
            progress_cb(msg, 0.05 + 0.72 * min(max(frac, 0.0), 1.0))

        download_file_verified(
            release.zip_url,
            zip_path,
            allowed_hosts=GITHUB_ALLOWED_HOSTS,
            max_bytes=MAX_UPDATE_ZIP_BYTES,
            timeout=120,
            expected_sha256=expected_hash,
            headers=headers,
            cancel_event=cancel_event,
            progress_cb=_dl_prog,
            label=f"Downloading {release.tag_name}",
        )

        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Update cancelled.")

        progress_cb("Extracting verified archive...", 0.84)
        extract_zip_safely(
            zip_path,
            extract_dir,
            max_files=5000,
            max_uncompressed_bytes=MAX_UPDATE_UNCOMPRESSED_BYTES,
        )

        source_root: str | None = None
        real_extract = os.path.realpath(extract_dir)
        for root, _dirs, files in os.walk(real_extract):
            if any(f.lower() == "mediautilities.exe" for f in files):
                real_root = os.path.realpath(root)
                if os.path.commonpath([real_extract, real_root]) == real_extract:
                    source_root = real_root
                    break
        if not source_root:
            raise RuntimeError("Extracted update archive did not contain MediaUtilities.exe.")

        target_dir = os.path.abspath(APP_PATHS.install_dir)
        exe_path = os.path.join(target_dir, "MediaUtilities.exe")
        ps1_path = os.path.join(update_root, "apply_update.ps1")
        with open(ps1_path, "w", encoding="utf-8") as f:
            f.write(_PS_UPDATER_SCRIPT)

        ps_bin = resolve_system_binary("powershell.exe")
        progress_cb("Restarting to apply update...", 1.0)
        subprocess.Popen(
            [
                ps_bin,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                ps1_path,
                "-ParentPid",
                str(os.getpid()),
                "-SourceDir",
                source_root,
                "-TargetDir",
                target_dir,
                "-ExePath",
                exe_path,
                "-StagingDir",
                update_root,
            ],
            creationflags=_NO_WINDOW,
            close_fds=True,
        )
        launched = True
        on_ready_to_exit()
    finally:
        if not launched:
            shutil.rmtree(update_root, ignore_errors=True)
