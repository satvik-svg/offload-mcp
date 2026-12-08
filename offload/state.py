"""Local job table and per-bot inbox. No secrets."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def state_dir(cwd: Path | None = None) -> Path:
    env = os.environ.get("OFFLOAD_STATE_DIR")
    if env:
        path = Path(env)
    else:
        root = cwd or Path.cwd()
        path = root / ".grok" / "offload"
    path.mkdir(parents=True, exist_ok=True)
    (path / "inbox").mkdir(exist_ok=True)
    (path / "findings").mkdir(exist_ok=True)
    return path


class Store:
    def __init__(self, root: Path | None = None):
        self.root = state_dir(root)
        self.table_path = self.root / "state.json"

    def load(self) -> dict:
        if not self.table_path.is_file():
            return {"bots": {}}
        return json.loads(self.table_path.read_text(encoding="utf-8"))

    def save(self, data: dict) -> None:
        tmp = self.table_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(self.table_path)

    def upsert_bot(self, agent_id: str, **fields: Any) -> dict:
        data = self.load()
        row = data["bots"].get(agent_id, {})
        row.update(fields)
        row["agentId"] = agent_id
        row["updatedAt"] = datetime.now(timezone.utc).isoformat()
        data["bots"][agent_id] = row
        self.save(data)
        return row

    def set_last(self, agent_id: str) -> None:
        data = self.load()
        data["lastAgentId"] = agent_id
        self.save(data)

    def last_agent_id(self) -> str:
        return str(self.load().get("lastAgentId") or "")

    def inbox_path(self, agent_id: str) -> Path:
        return self.root / "inbox" / f"{agent_id}.jsonl"

    def append_inbox(self, agent_id: str, event: dict) -> None:
        path = self.inbox_path(agent_id)
        event = {**event, "at": datetime.now(timezone.utc).isoformat()}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, separators=(",", ":")) + "\n")

    def read_inbox(self, agent_id: str, *, tail: int = 50) -> list[dict]:
        path = self.inbox_path(agent_id)
        if not path.is_file():
            return []
        lines = path.read_text(encoding="utf-8").splitlines()
        out = []
        for line in lines[-tail:]:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    def unread(self) -> list[str]:
        data = self.load()
        return [
            agent_id
            for agent_id, row in data.get("bots", {}).items()
            if row.get("state") in {"running", "done"} and not row.get("collected")
        ]
