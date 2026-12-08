# offload-mcp

Delegate research, reading, browser work, and long-running tasks from your coding agent (Claude Code, Cursor, Grok Build, Codex) to **Grok Bot** — using your existing Grok Bot.app login on macOS.

Your coding agent stays focused on writing code and making decisions. Grok Bot handles the heavy reading, web research, Pages, meetings, and cloud-computer tasks in the background.

> Unofficial community tool. Not affiliated with or supported by xAI.

---

## Requirements

- macOS with **Grok Bot.app** installed and signed in (`0.77.0`, `1.0.1`, `1.7.0`, or any compatible `1.x`)
- Python 3.10+ (or `uv`)

---

## Quick Start (Zero Clone)

First, verify your local Grok Bot login works (click **Always Allow** once on the macOS Keychain prompt):

```sh
uvx --from offload-mcp offload doctor
```

Then connect it to your coding agent:

### Claude Code
```sh
claude mcp add offload -- uvx offload-mcp
```

### Codex CLI
```sh
codex mcp add offload -- uvx offload-mcp
```

### Cursor / Windsurf / Grok Build / Any MCP Client
Add to your MCP config JSON:
```json
{
  "mcpServers": {
    "offload": {
      "command": "uvx",
      "args": ["offload-mcp"]
    }
  }
}
```

### Global CLI Install (Optional)
```sh
uv tool install offload-mcp
offload doctor
```

---

## How It Works

Once connected, your coding agent gets 6 MCP tools and decides on its own when to delegate:

| Tool | What it does |
|---|---|
| `grok_bot_briefing` | Lists your existing Grok Bots, last used bot, recent tasks, box state, and repo info |
| `grok_bot_dispatch` | Sends a task to a bot (resumes existing bots by default, non-blocking for parallel work) |
| `grok_bot_status` | Checks if bots are running, composing, or paused |
| `grok_bot_collect` | Collects replies, transcript tail, and pause state (optionally waits until done) |
| `grok_bot_reply` | Sends a follow-up answer or `"continue"` to the same bot |
| `grok_bot_stop` | Interrupts a running bot |

### Repo Context Modes (`repo_access`)
When dispatching, the MCP server can expose your repo in the way that fits best:
- `auto` *(default)* — packs files if specified, otherwise passes the local repo path
- `local` — gives Grok Bot your local folder path (read-only) for its native Local Hands bridge
- `github` — passes git remote + branch/SHA for connected GitHub tools
- `pack` — reads requested files or `git diff` locally inside the MCP server so your coding agent never burns its own context reading them
- `none` — sends the task verbatim with no repo context

### Smart Pause Handling (`AWAITING`)
If a Grok Bot pauses, `offload-mcp` classifies why so your coding agent responds safely:
- **`TEXT`** — normal question; the agent answers from context or asks you and resumes the same bot
- **`PAGE`** — a Grok Bot Page (`pages.grok.bot`) was created; saves the link and treats it as complete
- **`MEETING`** — waiting on a meeting join card; notifies you to approve in Grok Bot.app without blocking
- **`GLASS`** — login, 2FA, SSO, 1Password, Secure Form, or Take Control; **never** sends credentials in chat, tells you to complete it in Grok Bot.app, then sends `"continue"`

---

## CLI Usage

```sh
offload doctor
offload list
offload send --bot <name-or-id> --wake --watch "summarise how auth is wired"
offload init   # writes repo-local .grok/commands/offload.md for /offload in Grok Build
```

---

## Disabling or Removing the MCP Server

`offload-mcp` runs over stdio — it starts when your coding agent opens and exits automatically when you close your agent (no background daemon is left running).

To disconnect it completely:
- **Claude Code:** `claude mcp remove offload`
- **Codex CLI:** `codex mcp remove offload`
- **Cursor / Windsurf / Grok Build:** delete the `"offload"` entry from your MCP JSON config
- **Grok Build slash command (if you ran `offload init`):** `rm -rf .grok/commands/offload.md .grok/hooks/offload-stop.json`

---

## Edge Cases & Troubleshooting

| Situation | What happens | Fix |
|---|---|---|
| **Grok Bot.app not installed** | `doctor` fails listing `/Applications/Grok Bot.app` and `~/Applications/Grok Bot.app`; MCP calls return a clean error without crashing | Install Grok Bot.app and sign in (or set `OFFLOAD_APP` if installed elsewhere) |
| **App installed, not signed in** | `doctor` fails on `secrets` (`sand-secrets.json` missing) | Open Grok Bot.app and sign in once |
| **macOS Keychain prompt denied / timed out** | `doctor` fails on `auth` | Open Keychain Access → `Grok Bot Safe Storage` → grant **Always Allow** |
| **Outdated Grok Bot.app** (older than `0.77.0`) | `doctor` refuses to guess RPCs and lists supported versions | Update Grok Bot.app |
| **Newer `1.x` update** (e.g. `1.8.0`, `1.9.x`) | Automatically falls back to the latest `1.x` profile (`1.7.0`) | Works automatically (set `OFFLOAD_STRICT_PROFILE=1` to disable fallback) |
| **Major `2.x` update** | Refuses to guess RPCs (`no profile for app 2.x`) | Upgrade `offload-mcp` (`uvx --refresh offload-mcp`) or pass `OFFLOAD_PROFILE` |

---

## Privacy & Local-Only Guarantee

- **No third-party servers:** talks only to the Grok Bot backend configured in the version profile.
- **Credentials stay local:** reads your existing Grok Bot.app Keychain-sealed session on your Mac; never prints or logs raw tokens.
- **Outbound secret guardrails:** `pack` mode refuses sensitive files (`.env`, `.pem`, `.key`, `id_rsa`, `credentials.json`, etc.), redacts common token/secret patterns from diffs and files, and strips credentials from git remote URLs before sending.
- **Local state:** findings and state stay in `.grok/offload/` (gitignored).

---

## License

MIT. See [LICENSE](LICENSE).
