from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache

from shared.paths import APP_PATHS

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_SEMVER_RE = re.compile(
    r"^\s*[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?\s*$"
)


@dataclass(frozen=True)
class SemVer:
    major: int
    minor: int
    patch: int
    is_release: int
    prerelease: tuple[tuple[int, int | str], ...]

    def _sort_key(self) -> tuple:
        return (self.major, self.minor, self.patch, self.is_release, self.prerelease)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._sort_key() < other._sort_key()

    def __le__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._sort_key() <= other._sort_key()

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._sort_key() > other._sort_key()

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._sort_key() >= other._sort_key()


def parse_semver(tag: str) -> SemVer:
    """Parses a SemVer-like tag (e.g. 'v1.2.0-beta.1') with proper pre-release precedence."""
    raw = (tag or "").strip()
    m = _SEMVER_RE.match(raw)
    if m:
        major = int(m.group(1))
        minor = int(m.group(2) or 0)
        patch = int(m.group(3) or 0)
        pre_raw = m.group(4)
        if pre_raw:
            tokens: list[tuple[int, int | str]] = []
            for part in pre_raw.split("."):
                if part.isdigit():
                    tokens.append((0, int(part)))
                else:
                    tokens.append((1, part.lower()))
            return SemVer(major, minor, patch, 0, tuple(tokens))
        return SemVer(major, minor, patch, 1, ())

    nums = re.findall(r"\d+", raw)
    if nums:
        padded = [int(n) for n in nums[:3]] + [0] * (3 - len(nums[:3]))
        return SemVer(padded[0], padded[1], padded[2], 1, ())
    return SemVer(0, 0, 0, 0, ((1, "dev"),))


@lru_cache(maxsize=1)
def get_app_version() -> str:
    """Lazily resolves the application version from stamped build metadata or git tags."""
    try:
        from shared._version import APP_VERSION as stamped  # type: ignore[import-not-found]

        if stamped:
            return str(stamped).lstrip("vV")
    except Exception:
        pass

    if not getattr(sys, "frozen", False):
        try:
            res = subprocess.run(
                ["git", "describe", "--tags", "--abbrev=0"],
                cwd=APP_PATHS.install_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=3,
                creationflags=_NO_WINDOW,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip().lstrip("vV")
        except Exception:
            pass
    return "0.0.0-dev"


def is_newer_version(latest: str, current: str | None = None) -> bool:
    cur = get_app_version() if current is None else current
    return parse_semver(latest) > parse_semver(cur)
