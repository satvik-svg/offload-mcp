"""offload CLI: doctor, list, send, watch, status, stop, init."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__
from .auth import AuthError, detect_app_version, load_credentials, redact, write_token_file
from .awaiting import awaiting_text as _awaiting_text, classify_awaiting
from .client import GrokBotApi, decode_entry_body, extract_text
from .connectrpc import RpcError
from .initfiles import install as install_files
from .paths import app_candidates, find_app, secrets_path, token_file
from .profile import ProfileError, available_profiles, load_profile
from .route import decide_route, match_bot
from .state import Store


def _json_out(data: Any) -> int:
    print(json.dumps(data, indent=2, default=str))
    return 0


def _api() -> GrokBotApi:
    return GrokBotApi()


def cmd_doctor(args: argparse.Namespace) -> int:
    report: dict[str, Any] = {"ok": True, "checks": []}

    def check(name: str, ok: bool, detail: str) -> None:
        report["checks"].append({"name": name, "ok": ok, "detail": detail})
        if not ok:
            report["ok"] = False

    try:
        import certifi  # noqa: F401
        from cryptography.hazmat.primitives.ciphers import Cipher  # noqa: F401
        check("python", True, "cryptography and certifi import")
    except ImportError as exc:
        check("python", False, f"pip install cryptography certifi ({exc})")
        return _emit_doctor(report, args)

    app = find_app()
    app_ver = detect_app_version()
    if app:
        check("app", True, f"{app} version={app_ver}")
    else:
        tried = ", ".join(str(p) for p in app_candidates())
        tok = token_file().is_file() or bool(os.environ.get("OFFLOAD_TOKEN"))
        check(
            "app",
            tok,
            f"Grok Bot.app missing (tried {tried})" + ("; token mode" if tok else ". Sign in or set OFFLOAD_APP."),
        )

    try:
        profile = load_profile(app_ver)
        check("profile", True, f"{profile['app_version']} from {profile.get('_path')}")
    except ProfileError as exc:
        check("profile", False, str(exc))
        return _emit_doctor(report, args)

    store = secrets_path()
    tok_path = token_file()
    if store.is_file():
        check("secrets", True, str(store))
    elif tok_path.is_file() or os.environ.get("OFFLOAD_TOKEN"):
        check("secrets", True, f"token file {tok_path}")
    else:
        check("secrets", False, f"no {store} and no {tok_path}. Sign into Grok Bot.app.")
        return _emit_doctor(report, args)

    try:
        creds = load_credentials()
        check(
            "auth",
            creds["accessToken"].startswith("eyJ"),
            f"token {redact(creds['accessToken'])} machine={len(creds.get('machineId') or '')} version={creds['version']}",
        )
    except AuthError as exc:
        check("auth", False, str(exc))
        return _emit_doctor(report, args)

    try:
        api = _api()
        roster = api.list_agents()
        agents = roster.get("agents") or []
        check(
            "list",
            True,
            f"{len(agents)} bots truncated={roster.get('truncated') is True}",
        )
        box = api.box_state()
        check("box", True, f"runState={box.get('runState')}")
    except RpcError as exc:
        check("api", False, str(exc)[:300])
    return _emit_doctor(report, args)


def cmd_profile(args: argparse.Namespace) -> int:
    action = args.action
    if action == "list":
        rows = [
            {"app_version": p["app_version"], "path": p.get("_path"), "mined_at": p.get("mined_at")}
            for p in available_profiles()
        ]
        if args.json:
            return _json_out({"profiles": rows})
        for row in rows:
            print(f"{row['app_version']:10}  {row['path']}")
        if not rows:
            print("(no profiles found)")
        return 0
    version = detect_app_version()
    if action == "detect":
        app = find_app()
        data = {"app": str(app) if app else None, "version": version}
        try:
            data["profile"] = load_profile(version).get("_path")
        except ProfileError as exc:
            data["profile"] = None
            data["error"] = str(exc)
        if args.json:
            return _json_out(data)
        print(f"app     {data['app'] or '(missing)'}")
        print(f"version {data['version'] or '(unknown)'}")
        print(f"profile {data.get('profile') or data.get('error')}")
        return 0 if data.get("profile") else 1
    try:
        profile = load_profile(args.version or version)
    except ProfileError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json_out(profile)
    print(json.dumps({k: v for k, v in profile.items() if k != "_path"}, indent=2))
    print(f"# {profile.get('_path')}")
    return 0


def _emit_doctor(report: dict, args: argparse.Namespace) -> int:
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        for item in report["checks"]:
            mark = "ok" if item["ok"] else "FAIL"
            print(f"{mark:4}  {item['name']}: {item['detail']}")
        print("ok" if report["ok"] else "doctor failed")
    return 0 if report["ok"] else 1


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


def cmd_list(args: argparse.Namespace) -> int:
    roster = _api().list_agents()
    agents = [_summarize_agent(a) for a in roster.get("agents") or []]
    payload = {"truncated": roster.get("truncated") is True, "bots": agents}
    if args.json:
        return _json_out(payload)
    if payload["truncated"]:
        print("roster truncated; page before claiming a bot is missing")
    for bot in agents:
        print(f"{bot['agentId']}  {bot['name']}  {bot['harness']}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    api = _api()
    ids = []
    if args.bot:
        agent = api.get_agent(args.bot)
        ids = [agent["agentId"]]
    rows = api.statuses(ids)
    if args.json:
        return _json_out({"statuses": rows})
    if not rows:
        print("no statuses")
        return 0
    for row in rows:
        live = row.get("live") or {}
        print(
            f"{row.get('agentId')}  running={row.get('isRunning')}  "
            f"composing={live.get('isComposingMessage')}  awaiting={bool(live.get('awaiting'))}"
        )
    return 0


def cmd_briefing(args: argparse.Namespace) -> int:
    """Live roster + last bot + harness note for Grok Build. No RPC names."""
    api = _api()
    store = Store()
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
        profile_path = profile.get("_path")
        app_version = profile.get("app_version")
    except ProfileError as exc:
        profile_path = str(exc)
        app_version = version
    try:
        box = api.box_state()
        box_state = box.get("runState")
    except RpcError:
        box_state = "unknown"
    payload = {
        "appVersion": app_version,
        "profile": profile_path,
        "box": box_state,
        "lastAgentId": last or None,
        "bots": agents,
        "harnessNote": (
            "Each bot runs on Grok Bot's cloud harness. Ask it to use whatever "
            "tools it currently has (browser, computer, files, skills, subagents, "
            "and anything the app has added). Do not send a frozen catalog. "
            "Do not name private RPCs."
        ),
        "resume": "Prefer lastAgentId or a bot whose lastTask matches this work. Create only with --new.",
    }
    if args.json:
        return _json_out(payload)
    print(f"app {app_version}  box {box_state}  last {last or '-'}")
    for bot in agents:
        mark = "*" if bot.get("lastUsed") else " "
        print(f"{mark} {bot['agentId']}  {bot['name']}  {bot.get('lastTask') or ''}")
    print(payload["harnessNote"])
    return 0


def cmd_route(args: argparse.Namespace) -> int:
    decision = decide_route(args.prompt)
    if args.json:
        return _json_out(decision)
    print(f"{decision['route']}  {decision['reason']}")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    repo = Path(args.repo or Path.cwd()).resolve()
    written = install_files(repo)
    print("wrote:")
    for path in written:
        print(f"  {path}")
    print("rm -rf .grok undoes it. ~/.grok/config.toml was not touched.")
    return 0


def cmd_new(args: argparse.Namespace) -> int:
    desc = args.description or "Reads, runs, and reports. Does not edit the repo."
    data = _api().create_agent(args.name, desc)
    agent = data.get("agent") or data
    Store().upsert_bot(
        agent.get("agentId") or "",
        name=args.name,
        description=desc,
        state="idle",
        serverId=agent.get("id"),
    )
    if args.json:
        return _json_out(agent)
    print(agent.get("agentId") or json.dumps(agent))
    return 0


def _session_id(agent: dict, api: GrokBotApi) -> str:
    sid = agent.get("viewerSessionId") or ""
    if sid:
        return sid
    sessions = api.sessions(agent["agentId"])
    if sessions:
        return sessions[0].get("sessionId") or ""
    return ""


def cmd_send(args: argparse.Namespace) -> int:
    api = _api()
    store = Store()
    roster = api.list_agents()
    agents = roster.get("agents") or []
    if args.new:
        picked = match_bot(agents, args.task, name=args.new)
        if picked["action"] == "create":
            created = api.create_agent(
                args.new,
                args.description or f"Handles: {args.task[:180]}. Reads and reports. Never edits.",
            )
            agent = created.get("agent") or created
            if not agent.get("agentId"):
                raise RpcError(f"create returned no agentId: {created}")
        else:
            agent = picked["agent"]
    elif args.bot:
        agent = api.get_agent(args.bot)
    else:
        last = store.last_agent_id()
        agent = next((a for a in agents if a.get("agentId") == last), None)
        if agent is None:
            picked = match_bot(agents, args.task)
            if picked["action"] != "reuse" or not picked.get("agent"):
                raise RpcError("no matching bot; pass --bot ID to resume, or --new NAME to create")
            agent = picked["agent"]

    agent_id = agent["agentId"]
    session_id = _session_id(agent, api)
    if args.wake:
        box = api.wait_running(timeout=min(90, max(args.timeout, 30)))
        if not args.json:
            print(f"box {box.get('runState')}", file=sys.stderr)
    sent = api.send_message(agent_id, args.task, session_id=session_id)
    store.set_last(agent_id)
    store.upsert_bot(
        agent_id,
        name=agent.get("name"),
        sessionId=session_id,
        state="running",
        task=args.task[:240],
        collected=False,
        lastSend=sent,
    )
    result = {
        "agentId": agent_id,
        "name": agent.get("name"),
        "sessionId": session_id,
        "send": sent,
    }
    if args.watch:
        result["events"] = _watch_until(
            api,
            store,
            agent_id,
            session_id=session_id,
            timeout=args.timeout,
            write=args.write,
        )
    if args.json:
        return _json_out(result)
    print(f"{agent_id}  {agent.get('name')}  dispatched={sent.get('dispatched')}  delivery={sent.get('delivery')}")
    if args.watch and result.get("events"):
        last = result["events"][-1]
        if any(e.get("type") == "awaiting" for e in result["events"]):
            ev = next(e for e in reversed(result["events"]) if e.get("type") == "awaiting")
            kind = ev.get("kind") or "TEXT"
            print(f"AWAITING {kind} {ev['summary']}")
        else:
            print(last.get("summary") or last.get("type"))
    return 0


def _watch_until(
    api: GrokBotApi,
    store: Store,
    agent_id: str,
    *,
    session_id: str,
    timeout: int,
    write: str | None,
) -> list[dict]:
    events: list[dict] = []
    texts: list[str] = []
    seen_running = False
    deadline = time.time() + timeout
    try:
        for frame in api.watch(agent_id, session_id=session_id, timeout=timeout + 15):
            if time.time() > deadline:
                events.append({"type": "timeout", "summary": f"stopped after {timeout}s"})
                break
            kind, summary = _frame_summary(frame, agent_id, session_id)
            if kind == "heartbeat":
                continue
            rec = {"type": kind, "summary": summary}
            events.append(rec)
            store.append_inbox(agent_id, {"frame": kind, "summary": summary})
            if kind == "message" and summary:
                texts.append(summary)
            if kind == "agent.state" and summary == "running":
                seen_running = True
            for row in _live_rows(frame):
                if row.get("agentId") and row.get("agentId") != agent_id:
                    continue
                if row.get("awaiting"):
                    info = classify_awaiting(row.get("awaiting"), texts)
                    rec["type"] = "awaiting"
                    rec["kind"] = info["kind"]
                    rec["summary"] = info["summary"]
                    rec["action"] = info["action"]
                    break
                if row.get("isRunning") is False and (seen_running or texts):
                    rec["type"] = "done"
                    rec["summary"] = rec.get("summary") or "idle"
                    break
            if rec["type"] == "agent.state" and summary == "idle" and (seen_running or texts):
                rec["type"] = "done"
            if rec["type"] in {"turn.failed", "done", "awaiting"}:
                break
    except (RpcError, TimeoutError, ConnectionError, OSError, http.client.IncompleteRead) as exc:
        events.append({"type": "error", "summary": str(exc)[:300]})
    seen = set(texts)
    try:
        tail = api.transcript_tail(agent_id, session_id, limit=20)
    except RpcError as exc:
        events.append({"type": "error", "summary": f"transcript fallback: {exc}"[:300]})
        tail = {}
    for entry in reversed(tail.get("entries") or []):
        body = decode_entry_body(entry)
        text = extract_text(body)
        if text and text not in seen:
            seen.add(text)
            texts.append(text)
            rec = {"type": "message", "summary": text[:240]}
            events.append(rec)
            store.append_inbox(agent_id, {"frame": "message", "summary": rec["summary"]})
    if any(e.get("type") == "awaiting" for e in events):
        state = "awaiting"
    elif any(e.get("type") == "done" for e in events):
        state = "done"
    else:
        state = "running"
    if any(e.get("type") == "turn.failed" for e in events):
        state = "failed"
    if state == "running":
        try:
            rows = api.statuses([agent_id])
            blob = rows[0] if rows else {}
            live = blob.get("live") or blob
            if isinstance(live, list):
                live = next((r for r in live if isinstance(r, dict)), {})
            awaiting = live.get("awaiting") if isinstance(live, dict) else None
            if not awaiting:
                awaiting = blob.get("awaiting")
            if awaiting:
                info = classify_awaiting(awaiting, texts)
                state = "awaiting"
                events.append(
                    {
                        "type": "awaiting",
                        "kind": info["kind"],
                        "summary": info["summary"],
                        "action": info["action"],
                    }
                )
        except RpcError:
            pass
    if state != "done" and state != "awaiting" and texts:
        running = None
        try:
            rows = api.statuses([agent_id])
            if rows:
                running = rows[0].get("isRunning")
        except RpcError:
            running = None
        if running is not True:
            state = "done"
            events.append({"type": "done", "summary": "turn complete"})
    finding = None
    if write:
        path = Path(write)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "\n\n".join(texts) if texts else "(no assistant text yet)"
        if state == "awaiting":
            ev = next((e for e in reversed(events) if e.get("type") == "awaiting"), {})
            kind = ev.get("kind") or "TEXT"
            q = ev.get("summary") or ""
            body = f"AWAITING {kind}\n\n{q}\n\n{body}"
        path.write_text(body.rstrip() + "\n", encoding="utf-8")
        finding = str(path)
    store.upsert_bot(agent_id, state=state, collected=False, finding=finding)
    return events


def _live_rows(frame: dict) -> list[dict]:
    live = (frame.get("agentState") or {}).get("live")
    if isinstance(live, list):
        return [r for r in live if isinstance(r, dict)]
    if isinstance(live, dict):
        return [live]
    return []


def _frame_summary(frame: dict, agent_id: str, session_id: str) -> tuple[str, str]:
    if frame.get("connected"):
        return "connected", "stream open"
    if frame.get("heartbeat"):
        return "heartbeat", ""
    rows = frame.get("rows")
    if rows is None and isinstance(frame.get("entries"), list) and frame.get("agentId"):
        rows = frame
    if isinstance(rows, dict) and "entries" in rows and (not rows.get("agentId") or rows.get("agentId") == agent_id):
        bits = []
        for entry in rows.get("entries") or []:
            body = decode_entry_body(entry)
            text = extract_text(body)
            kind = (body or {}).get("kind") or entry.get("entryKind") or "entry"
            if text:
                bits.append(f"{kind}: {text[:240]}")
            else:
                bits.append(kind)
        return "message" if bits else "rows", " | ".join(bits)
    if frame.get("turnFailed"):
        tf = frame["turnFailed"]
        return "turn.failed", tf.get("summary") or str(tf.get("code"))
    if frame.get("cleared") and isinstance(frame["cleared"], dict):
        return "cleared", frame["cleared"].get("sessionId") or ""
    if frame.get("cursorTooOld"):
        return "cursor.too.old", str(frame["cursorTooOld"])
    if frame.get("agentState"):
        live = frame["agentState"].get("live") or []
        running = any(r.get("agentId") == agent_id and r.get("isRunning") for r in live)
        return "agent.state", "running" if running else "idle"
    return "frame", ",".join(k for k in frame if frame[k])


def cmd_watch(args: argparse.Namespace) -> int:
    api = _api()
    agent = api.get_agent(args.bot)
    events = _watch_until(
        api,
        Store(),
        agent["agentId"],
        session_id=_session_id(agent, api),
        timeout=args.timeout,
        write=args.write,
    )
    if args.json:
        return _json_out({"agentId": agent["agentId"], "events": events})
    for event in events:
        if event.get("summary"):
            print(f"{event['type']}: {event['summary']}")
        else:
            print(event["type"])
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    api = _api()
    agent = api.get_agent(args.bot)
    data = api.interrupt(agent["agentId"])
    Store().upsert_bot(agent["agentId"], state="stopped")
    if args.json:
        return _json_out(data)
    print(json.dumps(data))
    return 0


def cmd_rm(args: argparse.Namespace) -> int:
    api = _api()
    agent = api.get_agent(args.bot)
    server_id = agent.get("id")
    if not server_id:
        raise RpcError("agent has no server id")
    data = api.delete_agent(server_id)
    Store().upsert_bot(agent["agentId"], state="deleted")
    if args.json:
        return _json_out(data or {"deleted": server_id})
    print(f"deleted {agent.get('name')} {agent.get('agentId')}")
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    store = Store()
    if args.bot:
        api = _api()
        agent = api.get_agent(args.bot)
        rows = store.read_inbox(agent["agentId"])
        store.upsert_bot(agent["agentId"], collected=True)
        if args.json:
            return _json_out(rows)
        for row in rows:
            print(row.get("summary") or row.get("frame"))
        return 0
    unread = store.unread()
    if args.json:
        return _json_out({"unread": unread})
    print("\n".join(unread) or "(nothing unread)")
    return 0


def cmd_correct(args: argparse.Namespace) -> int:
    api = _api()
    agent = api.get_agent(args.bot)
    if args.durable:
        data = api.add_skill(agent["agentId"], args.rule, name="offload-correction")
    else:
        data = api.send_message(
            agent["agentId"],
            f"Correction for this turn only: {args.rule}",
            session_id=_session_id(agent, api),
        )
    if args.json:
        return _json_out(data)
    print("ok")
    return 0


def cmd_which_token(_args: argparse.Namespace) -> int:
    path = write_token_file()
    print(path)
    return 0


def cmd_mcp(_args: argparse.Namespace) -> int:
    from .mcp import serve_stdio

    return serve_stdio()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="offload", description="Hand cheap work to Grok Bot")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--version", action="version", version=f"offload {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor", help="check app, profile, auth, and one authenticated call")
    d.set_defaults(func=cmd_doctor)

    pr = sub.add_parser("profile", help="detect / list / show the version profile")
    pr.add_argument("action", nargs="?", default="detect", choices=("detect", "list", "show"))
    pr.add_argument("--version")
    pr.set_defaults(func=cmd_profile)

    l = sub.add_parser("list", help="list cloud bots")
    l.set_defaults(func=cmd_list)

    br = sub.add_parser("briefing", help="roster, last bot, and harness note for /offload")
    br.set_defaults(func=cmd_briefing)

    s = sub.add_parser("status", help="running / awaiting snapshot")
    s.add_argument("bot", nargs="?")
    s.set_defaults(func=cmd_status)

    r = sub.add_parser("route", help="say whether a prompt should stay local")
    r.add_argument("prompt")
    r.set_defaults(func=cmd_route)

    i = sub.add_parser("init", help="write .grok/commands/offload.md in this repo")
    i.add_argument("--repo")
    i.set_defaults(func=cmd_init)

    n = sub.add_parser("new", help="create a bot")
    n.add_argument("name")
    n.add_argument("--description")
    n.set_defaults(func=cmd_new)

    se = sub.add_parser("send", help="give a bot a task")
    se.add_argument("task")
    se.add_argument("--bot")
    se.add_argument("--new", help="create this name if missing, else reuse it")
    se.add_argument("--description")
    se.add_argument("--watch", action="store_true")
    se.add_argument("--wake", action="store_true", help="EnsureSandBox wake=true first")
    se.add_argument("--timeout", type=int, default=180)
    se.add_argument("--write")
    se.set_defaults(func=cmd_send)

    w = sub.add_parser("watch", help="stream one bot until timeout")
    w.add_argument("bot")
    w.add_argument("--timeout", type=int, default=30)
    w.add_argument("--write")
    w.set_defaults(func=cmd_watch)

    st = sub.add_parser("stop", help="interrupt a run")
    st.add_argument("bot")
    st.set_defaults(func=cmd_stop)

    rm = sub.add_parser("rm", help="archive a bot")
    rm.add_argument("bot")
    rm.set_defaults(func=cmd_rm)

    c = sub.add_parser("collect", help="read local inbox")
    c.add_argument("bot", nargs="?")
    c.set_defaults(func=cmd_collect)

    cr = sub.add_parser("correct", help="tell a bot it was wrong")
    cr.add_argument("bot")
    cr.add_argument("rule")
    cr.add_argument("--durable", action="store_true")
    cr.set_defaults(func=cmd_correct)

    wt = sub.add_parser("which-token", help="write token to ~/.config/offload/token")
    wt.set_defaults(func=cmd_which_token)

    mc = sub.add_parser("mcp", help="run local MCP stdio server for coding agents")
    mc.set_defaults(func=cmd_mcp)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (AuthError, RpcError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
