"""Load a version profile. Wire shape lives in JSON, not in Python constants."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .paths import profiles_dirs


class ProfileError(RuntimeError):
    pass


def _read(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data.get("app_version"):
        raise ProfileError(f"invalid profile {path}")
    data["_path"] = str(path)
    return data


def available_profiles() -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for folder in profiles_dirs():
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("sand-*.json")):
            try:
                data = _read(path)
            except (OSError, json.JSONDecodeError, ProfileError):
                continue
            found.setdefault(data["app_version"], data)
    return [found[k] for k in sorted(found)]


def _semver_tuple(ver: str) -> tuple[int, ...] | None:
    parts = ver.strip().split(".")
    if len(parts) < 2 or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def load_profile(version: str | None = None) -> dict[str, Any]:
    override = os.environ.get("OFFLOAD_PROFILE")
    if override:
        path = Path(override).expanduser()
        if path.is_file():
            return _read(path)
        version = override
    wanted = (version or "").strip()
    if not wanted:
        known = available_profiles()
        if len(known) == 1:
            return known[0]
        raise ProfileError(
            "no app version to load a profile for. "
            "Set OFFLOAD_CLIENT_VERSION or OFFLOAD_PROFILE."
        )
    for folder in profiles_dirs():
        path = folder / f"sand-{wanted}.json"
        if path.is_file():
            return _read(path)

    # Graceful fallback within the same major version (e.g. 1.7.1 -> 1.7.0) so minor app updates don't brick.
    wanted_ver = _semver_tuple(wanted)
    if wanted_ver and wanted_ver[0] >= 1 and not os.environ.get("OFFLOAD_STRICT_PROFILE"):
        same_major = [
            (_semver_tuple(p["app_version"]), p)
            for p in available_profiles()
            if (_semver_tuple(p["app_version"]) or (0,))[0] == wanted_ver[0]
        ]
        if same_major:
            same_major.sort(key=lambda pair: pair[0] or (0,))
            best = dict(same_major[-1][1])
            best["_fallback_for"] = wanted
            return best

    known = ", ".join(p["app_version"] for p in available_profiles()) or "none"
    raise ProfileError(
        f"no profile for app {wanted}. Have: {known}. "
        "Drop sand-{version}.json into a profiles dir or set OFFLOAD_PROFILE."
    )
