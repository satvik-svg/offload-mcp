"""Unseal the Grok Bot desktop login and build backend headers.

Seal, checksum, keychain name, and client type come from the version profile.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import subprocess
import time
import uuid
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import cryptography.hazmat.primitives.padding as padding

from .paths import find_app, secrets_path, token_file
from .profile import ProfileError, load_profile

class AuthError(RuntimeError):
    pass


def detect_app_version() -> str | None:
    app = find_app()
    if app is None:
        return None
    plist = app / "Contents" / "Info.plist"
    try:
        out = subprocess.check_output(
            ["/usr/libexec/PlistBuddy", "-c", "Print :CFBundleShortVersionString", str(plist)],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return out.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def _profile_for_version(version: str | None) -> dict:
    try:
        return load_profile(version)
    except ProfileError as exc:
        raise AuthError(str(exc)) from exc


def _keychain_password(service: str) -> str:
    try:
        out = subprocess.run(
            ["security", "find-generic-password", "-s", service, "-w"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        raise AuthError(
            f"keychain prompt timed out for {service!r}; click Always Allow in the dialog"
        ) from exc
    if out.returncode != 0 or not out.stdout.strip():
        raise AuthError(
            f"keychain read failed for {service!r}: {out.stderr.strip() or 'empty'}. "
            "Open Keychain Access, find that item, and grant Always Allow."
        )
    return out.stdout.strip()


def _os_crypt_key(password: str, seal: dict) -> bytes:
    salt = (seal.get("salt") or "saltysalt").encode()
    rounds = int(seal.get("rounds") or 1003)
    return hashlib.pbkdf2_hmac("sha1", password.encode(), salt, rounds, 16)


def unseal(value: str, key: bytes, *, prefix: str = "v10") -> str:
    raw = base64.b64decode(value + "=" * (-len(value) % 4))
    want = prefix.encode()
    if not raw.startswith(want):
        raise AuthError(f"unexpected seal prefix {raw[: len(want)]!r} (want {want!r})")
    iv, ct = b" " * 16, raw[len(want) :]
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    padded = dec.update(ct) + dec.finalize()
    unpad = padding.PKCS7(128).unpadder()
    return (unpad.update(padded) + unpad.finalize()).decode()


def _token_from_file() -> str | None:
    env = os.environ.get("OFFLOAD_TOKEN") or os.environ.get("GROK_BOT_ACCESS_TOKEN")
    if env:
        return env.strip()
    path = token_file()
    if path.is_file():
        return path.read_text(encoding="utf-8").strip() or None
    return None


def load_credentials() -> dict:
    """Return accessToken, machineId, version, profile. Re-reads the store each call."""
    version = os.environ.get("GROKBOT_CLIENT_VERSION") or os.environ.get("OFFLOAD_CLIENT_VERSION")
    version = version or detect_app_version()
    file_token = _token_from_file()
    machine_id = os.environ.get("GROKBOT_MACHINE_ID", "")
    store_path = secrets_path()
    if store_path.is_file():
        if not version:
            raise AuthError(
                "Grok Bot secrets found but app version is unknown. "
                "Install the app or set OFFLOAD_CLIENT_VERSION."
            )
        profile = _profile_for_version(version)
        seal = profile.get("seal") or {}
        store = json.loads(store_path.read_text(encoding="utf-8"))
        key = _os_crypt_key(_keychain_password(seal.get("keychain") or "Grok Bot Safe Storage"), seal)
        accounts = json.loads(store["cursor-accounts"])
        active = accounts["active"]
        token = unseal(
            accounts["accounts"][active]["cursor-access-token"],
            key,
            prefix=seal.get("prefix") or "v10",
        )
        raw_mid = store.get("cursor-machine-id") or ""
        if raw_mid.startswith("plaintext:v1:"):
            machine_id = raw_mid[len("plaintext:v1:") :]
        elif raw_mid:
            machine_id = unseal(raw_mid, key, prefix=seal.get("prefix") or "v10")
        return {
            "accessToken": token,
            "machineId": machine_id,
            "version": version,
            "profile": profile,
        }

    if file_token:
        profile = _profile_for_version(version)
        return {
            "accessToken": file_token,
            "machineId": machine_id,
            "version": profile["app_version"],
            "profile": profile,
        }
    raise AuthError(
        "no Grok Bot login found: install the app and sign in, "
        "or set OFFLOAD_TOKEN / ~/.config/offload/token"
    )


def checksum(machine_id: str, now_ms: int | None = None, *, seed: int = 165, clock_div: int = 1_000_000) -> str:
    now = int(time.time() * 1000) if now_ms is None else now_ms
    t = now // clock_div
    buf = bytearray((t >> s) & 0xFF for s in (40, 32, 24, 16, 8, 0))
    prev = seed
    for i in range(6):
        buf[i] = ((buf[i] ^ prev) + i % 256) & 0xFF
        prev = buf[i]
    return base64.urlsafe_b64encode(bytes(buf)).decode().rstrip("=") + machine_id


def client_headers(creds: dict | None = None) -> dict[str, str]:
    creds = creds or load_credentials()
    version = creds["version"]
    profile = creds.get("profile") or {}
    client_type = profile.get("client_type") or "sand-desktop"
    os_name = platform.system().lower()
    headers = {
        "Authorization": f"Bearer {creds['accessToken']}",
        "Content-Type": "application/json",
        "Connect-Protocol-Version": "1",
        "X-Cursor-Client-Type": client_type,
        "X-Cursor-Client-Version": version,
        "X-Cursor-Client-Os": os_name,
        "X-Ghost-Mode": "true",
        "X-Request-Id": str(uuid.uuid4()),
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) {client_type}/{version} Safari/537.36"
        ),
        "Accept": "application/json",
    }
    if creds.get("machineId"):
        chk = profile.get("checksum") or {}
        headers["X-Cursor-Checksum"] = checksum(
            creds["machineId"],
            seed=int(chk.get("seed") or 165),
        )
    team = os.environ.get("GROKBOT_TEAM_ID") or os.environ.get("OFFLOAD_TEAM_ID")
    if team:
        headers["X-Cursor-Team-Id"] = team
    return headers


def redact(token: str) -> str:
    return f"{token[:8]}…{token[-4:]}" if len(token) > 16 else "…"


def write_token_file() -> Path:
    creds = load_credentials()
    path = token_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(creds["accessToken"], encoding="utf-8")
    path.chmod(0o600)
    return path
