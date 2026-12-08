"""GrokBotService client: list, create, send, watch, status, interrupt."""

from __future__ import annotations

import base64
import json
import time
import uuid
from typing import Any, Iterator

from .connectrpc import RpcError, Transport

RUN_STATE = {
    0: "unspecified",
    1: "absent",
    2: "hibernated",
    3: "running",
    4: "starting",
    "SAND_BOX_RUN_STATE_UNSPECIFIED": "unspecified",
    "SAND_BOX_RUN_STATE_ABSENT": "absent",
    "SAND_BOX_RUN_STATE_HIBERNATED": "hibernated",
    "SAND_BOX_RUN_STATE_RUNNING": "running",
    "SAND_BOX_RUN_STATE_STARTING": "starting",
}


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def decode_entry_body(entry: dict) -> dict | None:
    raw = entry.get("body")
    if not raw or not isinstance(raw, str):
        return None
    try:
        blob = base64.b64decode(raw)
        body = json.loads(blob.decode("utf-8"))
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def extract_text(body: dict | None) -> str:
    if not body:
        return ""
    msg = body.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("content"), str):
        return msg["content"]
    for key in ("text", "content", "summary"):
        if isinstance(body.get(key), str) and body[key].strip():
            return body[key]
    return ""


class GrokBotApi:
    def __init__(self, transport: Transport | None = None):
        self.t = transport or Transport()

    def list_agents(self, *, include_team: bool = True) -> dict:
        return self.t.unary("ListGrokBotAgents", {"includeTeamAgents": include_team})

    def get_agent(self, ident: str) -> dict:
        data = self.list_agents()
        agents = data.get("agents") or []
        for agent in agents:
            if ident in (
                agent.get("agentId"),
                agent.get("id"),
                agent.get("legacyAgentId"),
                agent.get("name"),
            ):
                return agent
        lowered = ident.lower()
        hits = [a for a in agents if _text(a.get("name")).lower() == lowered]
        if len(hits) == 1:
            return hits[0]
        raise RpcError(f"no bot matching {ident!r}")

    def sessions(self, agent_id: str) -> list[dict]:
        data = self.t.unary("ListGrokBotAgentSessions", {"agentId": agent_id})
        return data.get("sessions") or []

    def statuses(self, agent_ids: list[str] | None = None) -> list[dict]:
        data = self.t.unary("ListGrokBotAgentStatuses", {"agentIds": agent_ids or []})
        return data.get("statuses") or []

    def box_state(self) -> dict:
        data = self.t.unary("GetSandBoxRunState", {})
        state = data.get("state")
        return {
            "runState": RUN_STATE.get(state, state),
            "imageUpdateAvailable": data.get("imageUpdateAvailable") is True,
            "raw": data,
        }

    def ensure_box(self, *, wake: bool = True) -> dict:
        return self.t.unary(
            "EnsureSandBox",
            {"wake": wake, "supportsAsleepBox": True},
            timeout=90,
        )

    def wait_running(self, *, timeout: int = 90) -> dict:
        """Wake the sandbox and poll until it is running or the deadline hits."""
        ensured = self.ensure_box(wake=True)
        state = RUN_STATE.get(ensured.get("runState"), ensured.get("runState"))
        if state == "running":
            return {"runState": "running", "raw": ensured}
        deadline = time.time() + timeout
        last = self.box_state()
        while time.time() < deadline:
            if last.get("runState") == "running":
                return last
            time.sleep(2)
            last = self.box_state()
        return last

    def transcript_tail(self, agent_id: str, session_id: str = "", limit: int = 1) -> dict:
        return self.t.unary(
            "ListGrokBotTranscriptEntries",
            {"agentId": agent_id, "sessionId": session_id, "limit": limit},
        )

    def create_agent(
        self,
        name: str,
        description: str,
        *,
        harness: str = "TEMPORAL",
        purpose: str = "",
        agent_id: str | None = None,
    ) -> dict:
        # 0.77.0 mints agentId client-side and calls CreateGrokBotTemporalAgent.
        # Do not send purpose unless it is the plugin-auth value the RPC allows.
        minted = agent_id or str(uuid.uuid4())
        body = {
            "agentId": minted,
            "name": name,
            "description": description,
            "harness": harness,
            "introductionSuppressed": True,
            "createdAutomatically": True,
            "kickstartRequested": False,
        }
        if purpose:
            body["purpose"] = purpose
        try:
            data = self.t.unary("CreateGrokBotTemporalAgent", body)
        except RpcError as exc:
            msg = str(exc).lower()
            if exc.http_status in {404, 501} or "unimplemented" in msg:
                data = self.t.unary("CreateGrokBotAgent", body)
            else:
                raise
        agent = data.get("agent") if isinstance(data.get("agent"), dict) else {}
        if not agent.get("agentId"):
            agent = {**agent, "agentId": minted}
            data = {**data, "agent": agent}
        return data

    def add_skill(self, agent_id: str, content: str, *, name: str = "offload-rule", description: str = "") -> dict:
        return self.t.unary(
            "AddGrokBotAgentSkill",
            {
                "agentId": agent_id,
                "name": name,
                "description": description or name,
                "content": content,
            },
        )

    def update_skill(self, agent_id: str, name: str, content: str, *, description: str | None = None) -> dict:
        body = {"agentId": agent_id, "name": name, "content": content}
        if description is not None:
            body["description"] = description
        return self.t.unary("UpdateGrokBotAgentSkill", body)

    def send_message(self, agent_id: str, text: str, *, session_id: str = "", message_id: str | None = None) -> dict:
        mid = message_id or str(uuid.uuid4())
        body: dict[str, Any] = {
            "agentId": agent_id,
            "text": text,
            "messageId": mid,
            "attachmentPaths": [],
            "attachmentNames": [],
            "sentAtMs": str(int(time.time() * 1000)),
            "isFork": False,
            "source": 1,
            "initiator": 1,
            "sendSource": 1,
        }
        if session_id:
            body["sessionId"] = session_id
        return self.t.unary("SendGrokBotUserMessage", body)

    def interrupt(self, agent_id: str, *, reason: str = "offload stop", session_id: str = "") -> dict:
        body: dict[str, Any] = {"agentId": agent_id, "reason": reason}
        if session_id:
            body["sessionId"] = session_id
        return self.t.unary("InterruptGrokBotAgentRun", body)

    def delete_agent(self, server_id: str) -> dict:
        return self.t.unary("DeleteGrokBotAgent", {"id": server_id})

    def watch(
        self,
        agent_id: str,
        *,
        session_id: str = "",
        generation: int | None = None,
        after_updated_seq: str | None = None,
        inline_body_max_bytes: int = 262144,
        timeout: int = 180,
    ) -> Iterator[dict]:
        if generation is None or after_updated_seq is None:
            tail = self.transcript_tail(agent_id, session_id, limit=1)
            generation = int(tail.get("generation") or 0)
            seqs = []
            for entry in tail.get("entries") or []:
                seqs.append(str(entry.get("updatedSeq") or entry.get("seq") or "0"))
            after_updated_seq = seqs[-1] if seqs else "0"
        body = {
            "cursors": [
                {
                    "agentId": agent_id,
                    "sessionId": session_id,
                    "generation": generation,
                    "afterUpdatedSeq": str(after_updated_seq),
                }
            ],
            "includeUnlistedAgents": False,
            "inlineBodyMaxBytes": inline_body_max_bytes,
        }
        yield from self.t.stream("WatchGrokBotTranscripts", body, timeout=timeout)
