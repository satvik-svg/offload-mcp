"""Connect-RPC unary JSON and length-prefixed streaming."""

from __future__ import annotations

import http.client
import json
import os
import ssl
import time
import urllib.error
import urllib.request
from typing import Any, Iterator

import certifi

from .auth import client_headers, detect_app_version
from .profile import ProfileError, load_profile

DEFAULT_BASE = "https://api2.cursor.sh"
SERVICE = "aiserver.v1.GrokBotService"


def resolve_endpoint() -> tuple[str, str]:
    env_base = os.environ.get("GROKBOT_API_BASE") or os.environ.get("OFFLOAD_API_BASE")
    version = (
        os.environ.get("GROKBOT_CLIENT_VERSION")
        or os.environ.get("OFFLOAD_CLIENT_VERSION")
        or detect_app_version()
    )
    try:
        profile = load_profile(version)
        base = env_base or profile.get("base") or DEFAULT_BASE
        service = profile.get("service") or SERVICE
        return str(base).rstrip("/"), str(service)
    except ProfileError:
        return (env_base or DEFAULT_BASE).rstrip("/"), SERVICE


class RpcError(RuntimeError):
    def __init__(self, message: str, *, http_status: int | None = None, body: Any = None):
        super().__init__(message)
        self.http_status = http_status
        self.body = body


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def encode_frame(obj: Any, *, flags: int = 0) -> bytes:
    payload = json.dumps(obj, separators=(",", ":")).encode()
    return bytes([flags]) + len(payload).to_bytes(4, "big") + payload


def split_frames(buffer: bytes) -> tuple[list[tuple[int, Any]], bytes]:
    """Parse complete frames from a buffer. Returns (frames, remainder)."""
    frames: list[tuple[int, Any]] = []
    i = 0
    while i + 5 <= len(buffer):
        flags = buffer[i]
        length = int.from_bytes(buffer[i + 1 : i + 5], "big")
        if length > 8 * 1024 * 1024:
            raise RpcError(f"connect frame too large: {length}")
        if i + 5 + length > len(buffer):
            break
        payload = buffer[i + 5 : i + 5 + length]
        data = json.loads(payload.decode())
        frames.append((flags, data))
        i += 5 + length
    return frames, buffer[i:]


class Transport:
    def __init__(self, base: str | None = None, headers: dict[str, str] | None = None):
        if base or os.environ.get("GROKBOT_API_BASE") or os.environ.get("OFFLOAD_API_BASE"):
            self.base = (base or os.environ.get("GROKBOT_API_BASE") or os.environ.get("OFFLOAD_API_BASE") or "").rstrip("/")
            self._service = SERVICE
        else:
            self.base, self._service = resolve_endpoint()
        self._headers = headers

    def headers(self) -> dict[str, str]:
        return self._headers or client_headers()

    def url(self, method: str, *, service: str | None = None) -> str:
        return f"{self.base}/{service or self._service}/{method}"

    def unary(self, method: str, body: dict | None = None, *, service: str | None = None, timeout: int = 30) -> dict:
        payload = json.dumps(body or {}).encode()
        req = urllib.request.Request(
            self.url(method, service=service),
            data=payload,
            headers=self.headers(),
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
                raw = resp.read()
                if not raw:
                    return {}
                return json.loads(raw.decode())
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                parsed = json.loads(raw.decode())
            except Exception:
                parsed = raw.decode(errors="replace")[:400]
            raise RpcError(
                f"{method} HTTP {exc.code}: {parsed}",
                http_status=exc.code,
                body=parsed,
            ) from exc

    def stream(self, method: str, body: dict | None = None, *, timeout: int = 120) -> Iterator[dict]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            remaining = deadline - time.time()
            try:
                yield from self._stream_once(method, body, timeout=min(10, remaining))
                return
            except urllib.error.HTTPError as exc:
                raw = exc.read()
                raise RpcError(
                    f"{method} HTTP {exc.code}: {raw[:400]!r}",
                    http_status=exc.code,
                    body=raw[:400],
                ) from exc
            except (TimeoutError, http.client.IncompleteRead, ConnectionError, OSError) as exc:
                if isinstance(exc, OSError) and "timed out" not in str(exc).lower():
                    raise
                continue

    def _stream_once(self, method: str, body: dict | None, timeout: float) -> Iterator[dict]:
        headers = dict(self.headers())
        headers["Content-Type"] = "application/connect+json"
        headers["Accept"] = "application/connect+json"
        headers["Connect-Accept-Encoding"] = "identity"
        req = urllib.request.Request(
            self.url(method),
            data=encode_frame(body or {}),
            headers=headers,
            method="POST",
        )
        resp = urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())
        buf = b""
        idle_deadline = time.time() + timeout
        try:
            while True:
                if time.time() >= idle_deadline:
                    raise TimeoutError("stream idle")
                chunk = resp.read(4096)
                if not chunk:
                    return
                buf += chunk
                frames, buf = split_frames(buf)
                if frames:
                    idle_deadline = time.time() + timeout
                ended = yield from _emit_frames(frames)
                if ended:
                    return
        except http.client.IncompleteRead as exc:
            partial = getattr(exc, "partial", b"") or b""
            if partial:
                buf += partial
                yield from _iter_frames(buf)
            return
        finally:
            resp.close()


def _emit_frames(frames: list[tuple[int, Any]]) -> Iterator[dict]:
    """Yield data frames. The generator return value is True on a Connect end frame."""
    for flags, data in frames:
        if flags & 1:
            raise RpcError("compressed connect frames are not supported")
        if flags & 2:
            if isinstance(data, dict) and data.get("error"):
                raise RpcError(f"stream error: {data['error']}")
            return True
        yield data
    return False


def _iter_frames(buf: bytes) -> Iterator[dict]:
    frames, _ = split_frames(buf)
    ended = yield from _emit_frames(frames)
    return ended
