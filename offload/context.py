"""Attach local repo metadata or packed file snippets without leaking secrets."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

MAX_FILE_BYTES = 24_000
MAX_TOTAL_BYTES = 80_000
MAX_DIFF_BYTES = 24_000

SENSITIVE_EXACT = {
    ".env",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "sand-secrets.json",
    "token",
    "credentials.json",
    "secrets.json",
}

SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore")

SENSITIVE_NAME_RE = re.compile(
    r"(^\.env\.|(^|[_.-])(secret|secrets|credential|credentials|private[_-]?key|id_rsa|id_ed25519)([_.-]|$))",
    re.I,
)

SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"\b(?:sk|xai|pk_live|sk_live)-[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{20,}"), "Bearer [REDACTED_TOKEN]"),
    (
        re.compile(r"(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD)[A-Z0-9_]*)\s*([=:])\s*(['\"]?)([^\s'\"]{8,})\3"),
        r"\1\2\3[REDACTED]\3",
    ),
]

REMOTE_CRED_RE = re.compile(r"(https?://)[^/@\s]+@")


def is_sensitive_path(rel: str | Path) -> bool:
    parts = Path(rel).parts
    for part in parts:
        low = part.lower()
        if low == ".env.example":
            continue
        if low in SENSITIVE_EXACT or low.endswith(SENSITIVE_SUFFIXES):
            return True
        if SENSITIVE_NAME_RE.search(part):
            return True
    return False


def redact_secrets(text: str) -> str:
    out = text
    for pattern, repl in SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def _sanitize_remote(url: str) -> str:
    return REMOTE_CRED_RE.sub(r"\1", url)


def _git(repo: Path, *args: str) -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo), *args],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return out.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def repo_info(repo_dir: str | Path | None = None) -> dict[str, Any]:
    root_in = Path(repo_dir or Path.cwd()).expanduser().resolve()
    git_root = _git(root_in, "rev-parse", "--show-toplevel")
    root = Path(git_root).resolve() if git_root else root_in
    info: dict[str, Any] = {
        "path": str(root),
        "isGit": bool(git_root),
    }
    if git_root:
        info["branch"] = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
        info["head"] = _git(root, "rev-parse", "--short", "HEAD")
        info["remote"] = _sanitize_remote(_git(root, "remote", "get-url", "origin"))
        status = _git(root, "status", "--short")
        info["dirtyFiles"] = len(status.splitlines()) if status else 0
    return info


def _read_repo_file(root: Path, rel: str, limit: int) -> tuple[str, str]:
    target = (root / rel).resolve()
    try:
        rel_path = target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"path escapes repo root: {rel}") from exc
    if is_sensitive_path(rel_path):
        raise ValueError(f"refusing to pack sensitive file: {rel_path}")
    if not target.is_file():
        raise FileNotFoundError(f"file not found in repo: {rel}")
    raw = target.read_bytes()
    truncated = len(raw) > limit
    text = redact_secrets(raw[:limit].decode("utf-8", errors="replace"))
    if truncated:
        text += f"\n... [truncated at {limit} bytes]"
    return str(rel_path), text


def build_task_prompt(
    task: str,
    *,
    repo_dir: str | Path | None = None,
    repo_access: str = "auto",
    files: list[str] | None = None,
    include_diff: bool = False,
    harness_note: str | None = None,
) -> str:
    mode = (repo_access or "auto").lower()
    if mode not in {"auto", "local", "github", "pack", "none"}:
        raise ValueError(f"invalid repo_access: {repo_access!r}")

    parts = [task.strip()]
    if harness_note:
        parts.append(f"[Harness] {harness_note}")

    if mode == "none":
        return "\n\n".join(parts)

    info = repo_info(repo_dir)
    root = Path(info["path"])
    effective = mode
    if mode == "auto":
        effective = "pack" if (files or include_diff) else "local"

    ctx_lines: list[str] = []
    if effective in {"local", "pack"}:
        ctx_lines.append(f"Local repo path: {info['path']}")
        if info.get("branch"):
            ctx_lines.append(f"Git branch: {info['branch']} @ {info.get('head', '')}")
        if info.get("remote"):
            ctx_lines.append(f"Git remote: {info['remote']}")
        if effective == "local":
            ctx_lines.append(
                "Repo access: If you have local machine / folder access on this Mac, "
                "read/grep files directly at the local repo path above (read-only; do not edit files)."
            )
    elif effective == "github":
        if info.get("remote"):
            ctx_lines.append(f"GitHub / Git remote: {info['remote']}")
        if info.get("branch"):
            ctx_lines.append(f"Branch: {info['branch']} @ {info.get('head', '')}")
        ctx_lines.append("Repo access: Use your connected GitHub tool to inspect this repo (read-only).")

    if ctx_lines:
        parts.append("[Repo Context]\n" + "\n".join(ctx_lines))

    if include_diff and info.get("isGit"):
        diff = _git(root, "diff", "--stat") + "\n\n" + _git(root, "diff")
        diff = redact_secrets(diff.strip())
        if diff:
            if len(diff) > MAX_DIFF_BYTES:
                diff = diff[:MAX_DIFF_BYTES] + "\n... [diff truncated]"
            parts.append(f"[Local Git Diff]\n```diff\n{diff}\n```")

    if files:
        remaining = MAX_TOTAL_BYTES
        blocks: list[str] = []
        for rel in files:
            if remaining <= 0:
                blocks.append(f"### {rel}\n(skipped: context budget reached)")
                continue
            name, content = _read_repo_file(root, rel, min(MAX_FILE_BYTES, remaining))
            remaining -= len(content.encode("utf-8", errors="ignore"))
            blocks.append(f"### {name}\n```\n{content}\n```")
        if blocks:
            parts.append("[Attached Repo Files]\n" + "\n\n".join(blocks))

    return "\n\n".join(parts)
