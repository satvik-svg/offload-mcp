#!/usr/bin/env bash
# Simulate a laptop that has this repo but no Grok Bot.app and no token.
# Must stay green in CI. Does not call the live API.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
export OFFLOAD_APP="${OFFLOAD_APP_OVERRIDE:-/tmp/offload-no-such-Grok-Bot.app}"
export OFFLOAD_SECRETS="${OFFLOAD_SECRETS_OVERRIDE:-/tmp/offload-no-sand-secrets.json}"
export OFFLOAD_TOKEN_FILE="${OFFLOAD_TOKEN_FILE_OVERRIDE:-/tmp/offload-no-token}"
unset OFFLOAD_TOKEN GROK_BOT_ACCESS_TOKEN GROKBOT_SECRETS GROKBOT_APP || true

python3 -m unittest discover -s tests -q

out="$(python3 -m offload --json doctor 2>&1 || true)"
echo "$out"
python3 - <<'PY' "$out"
import json, sys
raw = sys.argv[1]
try:
    report = json.loads(raw)
except json.JSONDecodeError as exc:
    raise SystemExit(f"doctor did not print JSON: {exc}\n{raw[:400]}")
if report.get("ok") is True:
    raise SystemExit("doctor must fail when the app and token are missing")
names = {c["name"]: c for c in report.get("checks") or []}
app = names.get("app") or {}
if app.get("ok"):
    raise SystemExit(f"app check should fail without Grok Bot.app: {app}")
detail = app.get("detail") or ""
if "tried" not in detail.lower() and "missing" not in detail.lower():
    raise SystemExit(f"app failure should list paths tried: {detail!r}")
print("fresh-mac-check: doctor failed as expected")
PY
