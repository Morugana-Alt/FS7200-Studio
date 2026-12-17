# SPDX-License-Identifier: GPL-3.0-or-later
"""Portable-aware runtime paths for FS7200 Studio.

- In a frozen portable PyInstaller build (``sys.frozen`` is True), every writable
  directory (calibration cache, preferences, ICC profiles, temp work, default scans)
  lives next to ``FS7200 Studio.exe``, and bundled ArgyllCMS tools are resolved from
  the internal bundle directory — zero writes to C: or host user profile.
- When running directly from source, all writable directories default to local folders
  inside the repository (``./data/`` and ``./scans/``) and can be overridden via
  environment variables (``FS7200_DATA_DIR``, ``PYOPTICFILM_CACHE_DIR``,
  ``FS7200_PROFILES_DIR``, ``FS7200_WORK_TMP_DIR``, ``FS7200_EXPORT_DIR``,
  ``FS7200_BROWSE_DIR``, ``FS7200_ARGYLL_DIR`` / ``ARGYLL_DIR``).
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

IS_FROZEN: bool = bool(getattr(sys, "frozen", False))
_EXE_SUFFIX: str = ".exe" if os.name == "nt" else ""


def _env_path(name: str, fallback: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser() if raw else fallback


def _discover_argyll_dir(candidates: tuple[Path, ...]) -> Path:
    scanin_name = f"scanin{_EXE_SUFFIX}"
    for cand in candidates:
        if (cand / "bin" / scanin_name).exists():
            return cand
    found = shutil.which("scanin")
    if found:
        bin_dir = Path(found).resolve().parent
        if bin_dir.name.lower() == "bin" and (bin_dir.parent / "ref").exists():
            return bin_dir.parent
    return candidates[0]


if IS_FROZEN:
    APP_DIR: Path = Path(sys.executable).resolve().parent
    BUNDLE_DIR: Path = Path(getattr(sys, "_MEIPASS", APP_DIR)).resolve()
    DATA_DIR: Path = _env_path("FS7200_DATA_DIR", APP_DIR / "data")
    DEFAULT_CACHE_DIR: Path = _env_path("PYOPTICFILM_CACHE_DIR", DATA_DIR / "cache")
    PROFILES_DIR: Path = _env_path("FS7200_PROFILES_DIR", DATA_DIR / "profiles")
    WORK_TMP_DIR: Path = _env_path("FS7200_WORK_TMP_DIR", DATA_DIR / "tmp" / "it8_work")
    DEFAULT_EXPORT_DIR: Path = _env_path("FS7200_EXPORT_DIR", APP_DIR / "scans")
    DEFAULT_BROWSE_DIR: Path = _env_path("FS7200_BROWSE_DIR", APP_DIR)

    _argyll_candidates = (
        BUNDLE_DIR / "argyll",
        APP_DIR / "argyll",
        APP_DIR / "tools" / "argyll",
    )
    ARGYLL_DIR: Path = _discover_argyll_dir(_argyll_candidates)
else:
    APP_DIR = Path(__file__).resolve().parent.parent
    BUNDLE_DIR = APP_DIR
    DATA_DIR = _env_path("FS7200_DATA_DIR", APP_DIR / "data")
    DEFAULT_CACHE_DIR = _env_path("PYOPTICFILM_CACHE_DIR", DATA_DIR / "cache")
    PROFILES_DIR = _env_path("FS7200_PROFILES_DIR", DATA_DIR / "profiles")
    WORK_TMP_DIR = _env_path("FS7200_WORK_TMP_DIR", DATA_DIR / "tmp" / "it8_work")
    DEFAULT_EXPORT_DIR = _env_path("FS7200_EXPORT_DIR", APP_DIR / "scans")
    DEFAULT_BROWSE_DIR = _env_path("FS7200_BROWSE_DIR", APP_DIR)

    _argyll_env = os.environ.get("FS7200_ARGYLL_DIR") or os.environ.get("ARGYLL_DIR")
    _src_candidates: list[Path] = []
    if _argyll_env and _argyll_env.strip():
        _src_candidates.append(Path(_argyll_env.strip()).expanduser())
    _src_candidates.extend(
        [
            APP_DIR / "tools" / "argyll",
            APP_DIR.parent / "tools" / "argyll",
        ]
    )
    ARGYLL_DIR = _discover_argyll_dir(tuple(_src_candidates))

os.environ.setdefault("PYOPTICFILM_CACHE_DIR", str(DEFAULT_CACHE_DIR))


def get_cache_dir() -> Path:
    """Return active calibration & preference cache dir (respects PYOPTICFILM_CACHE_DIR)."""
    return Path(os.environ.get("PYOPTICFILM_CACHE_DIR", str(DEFAULT_CACHE_DIR)))
