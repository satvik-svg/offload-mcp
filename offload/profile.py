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
    known = ", ".join(p["app_version"] for p in available_profiles()) or "none"
    raise ProfileError(
        f"no profile for app {wanted}. Have: {known}. "
        "Drop sand-{version}.json into a profiles dir or set OFFLOAD_PROFILE."
    )
