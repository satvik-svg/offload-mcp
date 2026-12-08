"""Classify Grok Bot AWAITING pauses into TEXT, PAGE, MEETING, or GLASS."""

from __future__ import annotations

import json
import re
from typing import Any

GLASS_RE = re.compile(
    r"\b("
    r"take control|open computer|secure form|1password|onepassword|vault|"
    r"sign[\s-]?in|log[\s-]?in|logged out|password|passkey|2fa|two[\s-]?factor|"
    r"otp|verification code|captcha|qr code|sso|oauth|authorize|connect card|"
    r"approve payment|pay card|bank check|biometric"
    r")\b",
    re.I,
)

MEETING_RE = re.compile(
    r"\b("
    r"approve (the )?join|join (the )?(meeting|call)|waiting to be admitted|"
    r"admit (me|the bot)|google meet|zoom(\.us)?|microsoft teams|meet\.google\.com|"
    r"transcribing"
    r")\b",
    re.I,
)

PAGE_RE = re.compile(
    r"(pages\.grok\.bot|\b(created|updated|published|opened) (a |the )?page\b|\bpage card\b)",
    re.I,
)

ACTIONS = {
    "TEXT": "Answer from repo context if known, otherwise ask the user, then reply to the same bot.",
    "PAGE": "Treat as complete. Save the page URL in findings; ask the same bot to update it later if needed.",
    "MEETING": "Tell the user to approve the join card in Grok Bot.app and have the host admit the bot. Do not block; collect later.",
    "GLASS": "Do NOT send credentials in chat and do NOT spawn a new bot. Tell the user to complete sign-in / Take control / Secure Form / 1Password in Grok Bot.app, then send 'continue' to the same bot.",
}


def awaiting_text(awaiting: Any, texts: list[str] | None = None) -> str:
    if isinstance(awaiting, dict):
        for key in ("prompt", "question", "text", "summary", "message"):
            val = awaiting.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:800]
        return json.dumps(awaiting)[:800]
    if awaiting and awaiting is not True:
        return str(awaiting)[:800]
    if texts:
        return texts[-1][:800]
    return "bot is waiting for a reply"


def classify_awaiting(awaiting: Any, texts: list[str] | None = None) -> dict[str, str]:
    summary = awaiting_text(awaiting, texts)
    blob = summary
    if isinstance(awaiting, dict):
        blob = f"{summary}\n{json.dumps(awaiting)}"
    if texts:
        blob = f"{blob}\n{texts[-1][:800]}"

    if GLASS_RE.search(blob):
        kind = "GLASS"
    elif MEETING_RE.search(blob):
        kind = "MEETING"
    elif PAGE_RE.search(blob):
        kind = "PAGE"
    else:
        kind = "TEXT"

    return {
        "kind": kind,
        "summary": summary,
        "action": ACTIONS[kind],
    }
