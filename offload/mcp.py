"""Zero-dependency MCP stdio server exposing Grok Bot offload tools to coding agents."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Callable, TextIO

from . import __version__
from .auth import AuthError, detect_app_version
from .awaiting import classify_awaiting
from .client import GrokBotApi, decode_entry_body, extract_text
from .connectrpc import RpcError
from .context import build_task_prompt, repo_info
from .profile import ProfileError, load_profile
from .route import match_bot
from .state import Store

PROTOCOL_VERSION = "2024-11-05"

HARNESS_NOTE = (
    "You run on Grok Bot's cloud harness. Use whatever tools you currently have "
    "(browser, computer, files, local hands, connectors, Pages, skills, subagents). "
    "Stay read-only on local repo files and return a concise summary."
)

TOOLS: list[dict[str, Any]] = [
    {
        "name": "grok_bot_briefing",
        "description": (
            "Return the live Grok Bot roster, last used bot, recent tasks, cloud box state, "
            "and current repo metadata. Call this before dispatching if you do not know which bot to reuse."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_dir": {"type": "string", "description": "Optional repo path (defaults to cwd)."},
            },
        },
    },
    {
        "name": "grok_bot_dispatch",
        "description": (
            "Delegate research, reading, browser, meeting, Page, or long-running work to a Grok Bot. "
            "Resumes lastAgentId by default; pass 'bot' to target a specific bot or 'new_bot_name' only when creating a new one. "
            "Non-blocking by default (wait=false) so you can keep working locally or fan out multiple bots in parallel. "
            "Can attach local repo path (for Grok Bot Local Hands), GitHub remote/branch, or packed file snippets without loading them into your own context."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "The task or question for the cloud bot."},
                "bot": {"type": "string", "description": "Existing bot name or agentId to resume."},
                "new_bot_name": {"type": "string", "description": "Create this bot if missing (else reuse it)."},
                "description": {"type": "string", "description": "Optional bot description when creating."},
                "repo_access": {
                    "type": "string",
                    "enum": ["auto", "local", "github", "pack", "none"],
                    "description": (
                        "How to expose the repo: 'auto' (pack if files/diff given else local path), "
                        "'local' (give local path for Grok Bot Local Hands), 'github' (remote+branch), "
                        "'pack' (read and embed requested files/diff locally), 'none' (no repo context)."
                    ),
                },
                "repo_dir": {"type": "string", "description": "Repo directory (defaults to cwd)."},
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Repo-relative file paths for the MCP server to read and attach directly.",
                },
                "include_diff": {"type": "boolean", "description": "Include local git diff in the prompt."},
                "wake": {"type": "boolean", "description": "Wake the cloud sandbox first (default true)."},
                "wait": {"type": "boolean", "description": "Wait for reply/awaiting before returning (default false)."},
                "timeout": {"type": "integer", "description": "Seconds to wait when wait=true (default 120)."},
                "finding_slug": {
                    "type": "string",
                    "description": "Optional slug to save findings to .grok/offload/findings/<slug>.md.",
                },
            },
            "required": ["task"],
        },
    },
    {
        "name": "grok_bot_status",
        "description": (
            "Check live running/composing/awaiting status for one bot or all bots. "
            "When a bot is awaiting, classifies the pause as TEXT, PAGE, MEETING, or GLASS with the recommended next action."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "bot": {"type": "string", "description": "Optional bot name or agentId."},
            },
        },
    },
    {
        "name": "grok_bot_collect",
        "description": (
            "Collect the latest reply, transcript messages, and classified AWAITING state (TEXT/PAGE/MEETING/GLASS) "
            "from a Grok Bot. Set wait=true to stream until completion, awaiting, or timeout."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "bot": {"type": "string", "description": "Bot name or agentId (defaults to last used bot)."},
                "wait": {"type": "boolean", "description": "Stream until done/awaiting/timeout (default false)."},
                "timeout": {"type": "integer", "description": "Wait timeout in seconds (default 60)."},
                "finding_slug": {"type": "string", "description": "Optional slug to write findings file."},
            },
        },
    },
    {
        "name": "grok_bot_reply",
        "description": (
            "Send a follow-up answer (for AWAITING TEXT) or 'continue' (after the user completes AWAITING GLASS "
            "sign-in / Take control in Grok Bot.app) to an existing bot. Never send passwords or secrets here."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "bot": {"type": "string", "description": "Bot name or agentId (defaults to last used bot)."},
                "message": {"type": "string", "description": "Follow-up answer or 'continue'."},
                "wait": {"type": "boolean", "description": "Wait for the next reply/awaiting (default false)."},
                "timeout": {"type": "integer", "description": "Wait timeout in seconds (default 120)."},
                "finding_slug": {"type": "string", "description": "Optional slug to update findings file."},
            },
            "required": ["message"],
        },
    },
    {
        "name": "grok_bot_stop",
        "description": "Interrupt a currently running Grok Bot turn.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bot": {"type": "string", "description": "Bot name or agentId (defaults to last used bot)."},
                "reason": {"type": "string", "description": "Optional stop reason."},
            },
        },
    },
]


def _slug_path(store: Store, slug: str | None) -> str | None:
    if not slug:
        return None
    clean = re.sub(r"[^a-zA-Z0-9._-]+", "-", slug.strip()).strip("-")
    if not clean:
        return None
    if not clean.endswith(".md"):
        clean += ".md"
    return str(store.root / "findings" / clean)


def _session_id(agent: dict, api: GrokBotApi) -> str:
    sid = agent.get("viewerSessionId") or ""
    if sid:
        return sid
    sessions = api.sessions(agent["agentId"])
    if sessions:
        return sessions[0].get("sessionId") or ""
    return ""


def _resolve_bot(api: GrokBotApi, store: Store, bot: str | None) -> dict:
    ident = bot or store.last_agent_id()
    if not ident:
        raise RpcError("no bot specified and no lastAgentId recorded; call grok_bot_briefing first")
    return api.get_agent(ident)


def _summarize_agent(agent: dict) -> dict:
    return {
        "id": agent.get("id"),
        "agentId": agent.get("agentId"),
        "name": agent.get("name"),
        "description": (agent.get("description") or "")[:160],
        "harness": agent.get("harness"),
        "sessionId": agent.get("viewerSessionId") or "",
        "kind": agent.get("kind"),
    }


def _extract_awaiting_from_status(blob: dict) -> Any:
    live = blob.get("live") or blob
    if isinstance(live, list):
        live = next((r for r in live if isinstance(r, dict)), {})
    if isinstance(live, dict) and live.get("awaiting"):
        return live.get("awaiting")
    return blob.get("awaiting")


def _tail_texts(api: GrokBotApi, agent_id: str, session_id: str, limit: int = 10) -> list[str]:
    tail = api.transcript_tail(agent_id, session_id, limit=limit)
    texts: list[str] = []
    seen: set[str] = set()
    for entry in reversed(tail.get("entries") or []):
        body = decode_entry_body(entry)
        text = extract_text(body)
        if text and text not in seen:
            seen.add(text)
            texts.append(text)
    return texts


class OffloadMcpServer:
    def __init__(
        self,
        api_factory: Callable[[], GrokBotApi] | None = None,
        store_factory: Callable[[Path | None], Store] | None = None,
    ):
        self._api_factory = api_factory or GrokBotApi
        self._store_factory = store_factory or (lambda root=None: Store(root))

    def _api(self) -> GrokBotApi:
        return self._api_factory()

    def _store(self, repo_dir: str | None = None) -> Store:
        root = Path(repo_dir).expanduser().resolve() if repo_dir else None
        return self._store_factory(root)

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        method = req.get("method")
        req_id = req.get("id")
        params = req.get("params") or {}

        # Notifications have no id and expect no response.
        if req_id is None:
            return None

        try:
            if method == "initialize":
                return self._ok(
                    req_id,
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "offload", "version": __version__},
                    },
                )
            if method == "ping":
                return self._ok(req_id, {})
            if method == "tools/list":
                return self._ok(req_id, {"tools": TOOLS})
            if method == "tools/call":
                name = params.get("name")
                args = params.get("arguments") or {}
                return self._ok(req_id, self._call_tool(str(name), args))
            return self._err(req_id, -32601, f"method not found: {method}")
        except Exception as exc:
            return self._err(req_id, -32603, str(exc))

    def _ok(self, req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def _err(self, req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        dispatch = {
            "grok_bot_briefing": self._tool_briefing,
            "grok_bot_dispatch": self._tool_dispatch,
            "grok_bot_status": self._tool_status,
            "grok_bot_collect": self._tool_collect,
            "grok_bot_reply": self._tool_reply,
            "grok_bot_stop": self._tool_stop,
        }
        fn = dispatch.get(name)
        if fn is None:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"unknown tool: {name}"}],
            }
        try:
            data = fn(args)
            return {
                "content": [{"type": "text", "text": json.dumps(data, indent=2, default=str)}],
            }
        except (AuthError, RpcError, ProfileError, ValueError, FileNotFoundError) as exc:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"error: {exc}"}],
            }

    def _tool_briefing(self, args: dict[str, Any]) -> dict[str, Any]:
        api = self._api()
        store = self._store(args.get("repo_dir"))
        roster = api.list_agents()
        agents = [_summarize_agent(a) for a in roster.get("agents") or []]
        table = store.load().get("bots") or {}
        last = store.last_agent_id()
        for bot in agents:
            row = table.get(bot["agentId"]) or {}
            bot["lastTask"] = row.get("task")
            bot["localState"] = row.get("state")
            bot["lastUsed"] = bot["agentId"] == last
        version = detect_app_version()
        try:
            profile = load_profile(version)
            app_version = profile.get("app_version")
        except ProfileError:
            app_version = version
        try:
            box_state = api.box_state().get("runState")
        except RpcError:
            box_state = "unknown"
        return {
            "appVersion": app_version,
            "box": box_state,
            "lastAgentId": last or None,
            "repo": repo_info(args.get("repo_dir")),
            "bots": agents,
            "harnessNote": HARNESS_NOTE,
            "resumeRule": "Prefer lastAgentId or a bot whose lastTask matches. Use new_bot_name only when needed.",
        }

    def _tool_dispatch(self, args: dict[str, Any]) -> dict[str, Any]:
        from .cli import _watch_until

        task = str(args.get("task") or "").strip()
        if not task:
            raise ValueError("task must be non-empty")

        api = self._api()
        repo_dir = args.get("repo_dir")
        store = self._store(repo_dir)
        roster = api.list_agents()
        agents = roster.get("agents") or []

        if args.get("new_bot_name"):
            new_name = str(args["new_bot_name"])
            picked = match_bot(agents, task, name=new_name)
            if picked["action"] == "create":
                desc = args.get("description") or f"Handles: {task[:180]}. Reads and reports. Never edits."
                created = api.create_agent(new_name, str(desc))
                agent = created.get("agent") or created
                if not agent.get("agentId"):
                    raise RpcError(f"create returned no agentId: {created}")
            else:
                agent = picked["agent"]
        elif args.get("bot"):
            agent = api.get_agent(str(args["bot"]))
        else:
            last = store.last_agent_id()
            agent = next((a for a in agents if a.get("agentId") == last), None)
            if agent is None:
                picked = match_bot(agents, task)
                if picked["action"] != "reuse" or not picked.get("agent"):
                    raise RpcError(
                        "no matching bot; call grok_bot_briefing and pass 'bot' or 'new_bot_name'"
                    )
                agent = picked["agent"]

        agent_id = agent["agentId"]
        session_id = _session_id(agent, api)

        if args.get("wake", True):
            api.wait_running(timeout=min(90, max(int(args.get("timeout") or 60), 30)))

        prompt = build_task_prompt(
            task,
            repo_dir=repo_dir,
            repo_access=str(args.get("repo_access") or "auto"),
            files=args.get("files"),
            include_diff=bool(args.get("include_diff", False)),
            harness_note=HARNESS_NOTE,
        )
        sent = api.send_message(agent_id, prompt, session_id=session_id)
        store.set_last(agent_id)
        store.upsert_bot(
            agent_id,
            name=agent.get("name"),
            sessionId=session_id,
            state="running",
            task=task[:240],
            collected=False,
            lastSend=sent,
        )

        finding_path = _slug_path(store, args.get("finding_slug"))
        out: dict[str, Any] = {
            "agentId": agent_id,
            "name": agent.get("name"),
            "sessionId": session_id,
            "dispatched": sent.get("dispatched"),
            "delivery": sent.get("delivery"),
            "status": "running",
        }
        if args.get("wait", False):
            events = _watch_until(
                api,
                store,
                agent_id,
                session_id=session_id,
                timeout=int(args.get("timeout") or 120),
                write=finding_path,
            )
            out["events"] = events
            out["finding"] = finding_path
            awaiting_ev = next((e for e in reversed(events) if e.get("type") == "awaiting"), None)
            if awaiting_ev:
                out["status"] = "awaiting"
                out["awaiting"] = {
                    "kind": awaiting_ev.get("kind") or "TEXT",
                    "summary": awaiting_ev.get("summary") or "",
                    "action": awaiting_ev.get("action") or "",
                }
            elif any(e.get("type") == "done" for e in events):
                out["status"] = "done"
            elif any(e.get("type") == "turn.failed" for e in events):
                out["status"] = "failed"
            texts = [e["summary"] for e in events if e.get("type") == "message" and e.get("summary")]
            if texts:
                out["latestReply"] = texts[-1]
        return out

    def _tool_status(self, args: dict[str, Any]) -> dict[str, Any]:
        api = self._api()
        ids: list[str] = []
        if args.get("bot"):
            agent = api.get_agent(str(args["bot"]))
            ids = [agent["agentId"]]
        rows = api.statuses(ids)
        out = []
        for row in rows:
            live = row.get("live") or {}
            awaiting_raw = _extract_awaiting_from_status(row)
            item: dict[str, Any] = {
                "agentId": row.get("agentId"),
                "isRunning": row.get("isRunning"),
                "isComposing": live.get("isComposingMessage") if isinstance(live, dict) else None,
            }
            if awaiting_raw:
                item["awaiting"] = classify_awaiting(awaiting_raw)
            out.append(item)
        return {"statuses": out}

    def _tool_collect(self, args: dict[str, Any]) -> dict[str, Any]:
        from .cli import _watch_until

        api = self._api()
        store = self._store()
        agent = _resolve_bot(api, store, args.get("bot"))
        agent_id = agent["agentId"]
        session_id = _session_id(agent, api)
        finding_path = _slug_path(store, args.get("finding_slug"))

        if args.get("wait", False):
            events = _watch_until(
                api,
                store,
                agent_id,
                session_id=session_id,
                timeout=int(args.get("timeout") or 60),
                write=finding_path,
            )
            store.upsert_bot(agent_id, collected=True)
            awaiting_ev = next((e for e in reversed(events) if e.get("type") == "awaiting"), None)
            texts = [e["summary"] for e in events if e.get("type") == "message" and e.get("summary")]
            return {
                "agentId": agent_id,
                "name": agent.get("name"),
                "status": "awaiting" if awaiting_ev else ("done" if any(e.get("type") == "done" for e in events) else "running"),
                "awaiting": (
                    {
                        "kind": awaiting_ev.get("kind") or "TEXT",
                        "summary": awaiting_ev.get("summary") or "",
                        "action": awaiting_ev.get("action") or "",
                    }
                    if awaiting_ev
                    else None
                ),
                "latestReply": texts[-1] if texts else None,
                "finding": finding_path,
                "events": events,
            }

        texts = _tail_texts(api, agent_id, session_id, limit=10)
        rows = api.statuses([agent_id])
        blob = rows[0] if rows else {}
        awaiting_raw = _extract_awaiting_from_status(blob)
        awaiting_info = classify_awaiting(awaiting_raw, texts) if awaiting_raw else None
        is_running = blob.get("isRunning")
        status = "awaiting" if awaiting_info else ("running" if is_running else "done")
        if finding_path and texts:
            p = Path(finding_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            body = "\n\n".join(texts)
            if awaiting_info:
                body = f"AWAITING {awaiting_info['kind']}\n\n{awaiting_info['summary']}\n\n{body}"
            p.write_text(body.rstrip() + "\n", encoding="utf-8")
        store.upsert_bot(agent_id, state=status, collected=True, finding=finding_path)
        return {
            "agentId": agent_id,
            "name": agent.get("name"),
            "status": status,
            "awaiting": awaiting_info,
            "latestReply": texts[-1] if texts else None,
            "messages": texts[-5:],
            "finding": finding_path,
        }

    def _tool_reply(self, args: dict[str, Any]) -> dict[str, Any]:
        from .cli import _watch_until

        msg = str(args.get("message") or "").strip()
        if not msg:
            raise ValueError("message must be non-empty")
        api = self._api()
        store = self._store()
        agent = _resolve_bot(api, store, args.get("bot"))
        agent_id = agent["agentId"]
        session_id = _session_id(agent, api)
        sent = api.send_message(agent_id, msg, session_id=session_id)
        store.set_last(agent_id)
        store.upsert_bot(agent_id, state="running", collected=False, lastSend=sent)
        finding_path = _slug_path(store, args.get("finding_slug"))
        out: dict[str, Any] = {
            "agentId": agent_id,
            "name": agent.get("name"),
            "dispatched": sent.get("dispatched"),
            "delivery": sent.get("delivery"),
            "status": "running",
        }
        if args.get("wait", False):
            events = _watch_until(
                api,
                store,
                agent_id,
                session_id=session_id,
                timeout=int(args.get("timeout") or 120),
                write=finding_path,
            )
            out["events"] = events
            out["finding"] = finding_path
            awaiting_ev = next((e for e in reversed(events) if e.get("type") == "awaiting"), None)
            if awaiting_ev:
                out["status"] = "awaiting"
                out["awaiting"] = {
                    "kind": awaiting_ev.get("kind") or "TEXT",
                    "summary": awaiting_ev.get("summary") or "",
                    "action": awaiting_ev.get("action") or "",
                }
            elif any(e.get("type") == "done" for e in events):
                out["status"] = "done"
            texts = [e["summary"] for e in events if e.get("type") == "message" and e.get("summary")]
            if texts:
                out["latestReply"] = texts[-1]
        return out

    def _tool_stop(self, args: dict[str, Any]) -> dict[str, Any]:
        api = self._api()
        store = self._store()
        agent = _resolve_bot(api, store, args.get("bot"))
        agent_id = agent["agentId"]
        data = api.interrupt(agent_id, reason=str(args.get("reason") or "offload stop"))
        store.upsert_bot(agent_id, state="stopped")
        return {"agentId": agent_id, "name": agent.get("name"), "stopped": True, "raw": data}


def _read_message(stream: TextIO) -> dict[str, Any] | None:
    while True:
        line = stream.readline()
        if not line:
            return None
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith("content-length:"):
            length = int(stripped.split(":", 1)[1].strip())
            while True:
                hdr = stream.readline()
                if not hdr or hdr in ("\r\n", "\n"):
                    break
            body = stream.read(length)
            return json.loads(body) if body else None
        return json.loads(stripped)


def serve_stdio(
    server: OffloadMcpServer | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    srv = server or OffloadMcpServer()
    inp = stdin or sys.stdin
    out = stdout or sys.stdout
    while True:
        try:
            msg = _read_message(inp)
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            out.write(json.dumps(err, separators=(",", ":")) + "\n")
            out.flush()
            continue
        if msg is None:
            return 0
        resp = srv.handle_request(msg)
        if resp is not None:
            out.write(json.dumps(resp, separators=(",", ":")) + "\n")
            out.flush()


def main() -> int:
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
