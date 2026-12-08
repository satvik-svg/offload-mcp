"""Routing gate: local vs bot, and reuse vs create."""

from __future__ import annotations

import re
from typing import Any

WRITE_RE = re.compile(
    r"\b(edit|fix|write|rename|refactor|implement|commit|patch|delete file|"
    r"change the code|apply the diff|open a pr)\b",
    re.I,
)
JUDGE_RE = re.compile(
    r"\b(should we|should i|name this|design|architecture|is this the right)\b",
    re.I,
)
READ_RE = re.compile(
    r"\b(research|read|find|grep|search|summar|triage|investigate|what does|"
    r"how is|which files|endpoints?|docs?)\b",
    re.I,
)
RUN_RE = re.compile(
    r"\b(test|pytest|suite|run (the )?tests|watch|logs?|service|server|plugin|"
    r"browser|poll|wait for)\b",
    re.I,
)


def decide_route(prompt: str) -> dict[str, str]:
    text = (prompt or "").strip()
    if not text:
        return {"route": "local", "reason": "empty prompt"}
    if WRITE_RE.search(text) or JUDGE_RE.search(text):
        return {"route": "local", "reason": "needs a code decision or an edit"}
    if RUN_RE.search(text) or READ_RE.search(text):
        return {"route": "bot", "reason": "reading, running, or waiting"}
    if len(text.split()) <= 6:
        return {"route": "local", "reason": "short prompt; cheaper to do here"}
    return {"route": "local", "reason": "unsure; default local"}


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def match_bot(agents: list[dict[str, Any]], task: str, *, name: str | None = None) -> dict[str, Any]:
    """Pick an existing bot. Create only when the caller passed an explicit name."""
    if name:
        key = _norm(name)
        for agent in agents:
            if _norm(agent.get("name") or "") == key or agent.get("agentId") == name or agent.get("id") == name:
                return {"action": "reuse", "agent": agent, "reason": "name or id match"}
        return {"action": "create", "agent": None, "reason": f"no bot named {name!r}"}

    task_n = _norm(task)
    tokens = [t for t in task_n.split() if len(t) > 3]
    best = None
    best_score = 0
    for agent in agents:
        blob = _norm(f"{agent.get('name','')} {agent.get('description','')} {agent.get('title','')}")
        score = sum(1 for t in tokens if t in blob)
        if score > best_score:
            best, best_score = agent, score
    if best is not None and best_score >= 2:
        return {"action": "reuse", "agent": best, "reason": f"description overlap {best_score}"}
    return {
        "action": "need_bot",
        "agent": None,
        "reason": "no strong name/description match; pass --bot ID or --new NAME",
    }
