"""Discover the Grok Bot app, secrets file, and token file on this machine."""

from __future__ import annotations

import os
from pathlib import Path

APP_BUNDLE = "Grok Bot.app"


def app_candidates() -> list[Path]:
    override = os.environ.get("OFFLOAD_APP") or os.environ.get("GROKBOT_APP")
    if override:
        return [Path(override).expanduser()]
    home = Path.home()
    return [
        Path("/Applications") / APP_BUNDLE,
        home / "Applications" / APP_BUNDLE,
    ]


def find_app() -> Path | None:
    for path in app_candidates():
        if (path / "Contents" / "Info.plist").is_file():
            return path
    return None


def secrets_path() -> Path:
    override = os.environ.get("OFFLOAD_SECRETS") or os.environ.get("GROKBOT_SECRETS")
    if override:
        return Path(override).expanduser()
    return Path.home() / "Library" / "Application Support" / "Grok Bot" / "sand-secrets.json"


def token_file() -> Path:
    override = os.environ.get("OFFLOAD_TOKEN_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "offload" / "token"


def profiles_dirs() -> list[Path]:
    dirs: list[Path] = []
    override = os.environ.get("OFFLOAD_PROFILES_DIR")
    if override:
        dirs.append(Path(override).expanduser())
    dirs.append(Path(__file__).resolve().parent / "profiles")
    dirs.append(Path.home() / ".config" / "offload" / "profiles")
    seen: set[Path] = set()
    out: list[Path] = []
    for item in dirs:
        resolved = item.resolve() if item.exists() else item
        if resolved in seen:
            continue
        seen.add(resolved)
        out.append(item)
    return out
