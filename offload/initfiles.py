"""Repo-local slash command and hooks. Nothing in ~/.grok/config.toml."""

from __future__ import annotations

from pathlib import Path

COMMAND_MD = """---
description: Hand cheap work to Grok Bots. You decide whether and which bot; the CLI dials.
---
You are the agentic layer. The CLI (`bin/offload` or `python3 -m offload`) only
dials. Do not name private RPC methods. Do not edit `~/.grok/config.toml`.

User request: $ARGUMENTS

1. If this is an edit, a rename, or a judgement about *this* repo's code, do it
   locally. Do not dispatch.
2. Otherwise run `offload briefing --json`. That is the live roster, last bot,
   last tasks, app version, and a harness note. `offload route` is a hint only.
3. **Resume, do not spawn.** Prefer `lastAgentId`, or a bot whose name /
   lastTask already matches this work. Same purpose → same bot (new message on
   that session). Use `--new NAME` only when the user asked for a new bot or
   briefing shows none that fit. Never create because matching felt fuzzy.
4. Send the user request **verbatim**, plus one line from `harnessNote` so the
   cloud bot uses whatever tools it currently has. Do not paste a frozen
   feature list; briefing is how you stay current.
5. Dial:
   `offload send --bot <id-or-name> --wake --watch --write .grok/offload/findings/<slug>.md "<verbatim request>"`
6. If the CLI prints `AWAITING <KIND>` or the findings file starts with `AWAITING <KIND>`, triage by kind:
   - `TEXT`: answer from your context if known, else ask the user, then send the answer to the **same** bot.
   - `PAGE`: treat as done; save the `pages.grok.bot` URL in findings and do not scrape it.
   - `MEETING`: tell the user to approve the join card in Grok Bot.app (host admits); do not block `--watch`; collect later.
   - `GLASS`: **never** send credentials in chat and do not spawn `--new`. Tell the user to complete sign-in / Take control / Secure Form / 1Password in Grok Bot.app, then send `"continue"` to the **same** bot.
7. If the turn finished, read the findings file. Apply local edits yourself.
"""

STOP_HOOK = {
    "hooks": {
        "Stop": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 -c \"import json,sys; from pathlib import Path; p=Path('.grok/offload/state.json');"
                        "sys.exit(0) if not p.exists() else None; d=json.loads(p.read_text());"
                        "u=[k for k,v in d.get('bots',{}).items() if v.get('state') in ('running','done') and not v.get('collected')];"
                        "print(('unread offload results: ' + ','.join(u)) if u else ''); sys.exit(2 if u else 0)\"",
                    }
                ]
            }
        ]
    }
}


def install(repo: Path) -> list[Path]:
    written = []
    cmd = repo / ".grok" / "commands" / "offload.md"
    cmd.parent.mkdir(parents=True, exist_ok=True)
    cmd.write_text(COMMAND_MD, encoding="utf-8")
    written.append(cmd)
    hook = repo / ".grok" / "hooks" / "offload-stop.json"
    hook.parent.mkdir(parents=True, exist_ok=True)
    import json

    hook.write_text(json.dumps(STOP_HOOK, indent=2), encoding="utf-8")
    written.append(hook)
    state = repo / ".grok" / "offload"
    state.mkdir(parents=True, exist_ok=True)
    (state / "inbox").mkdir(exist_ok=True)
    (state / "findings").mkdir(exist_ok=True)
    gitignore = repo / ".grok" / "offload" / ".gitignore"
    gitignore.write_text("*\n!.gitignore\n", encoding="utf-8")
    written.append(gitignore)
    return written
