import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from offload.cli import build_parser
from offload.initfiles import install
from offload.state import Store


class InitTests(unittest.TestCase):
    def test_writes_command_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            written = install(repo)
            cmd = repo / ".grok" / "commands" / "offload.md"
            self.assertTrue(cmd.is_file())
            text = cmd.read_text()
            self.assertNotIn("disable-model-invocation: true", text)
            self.assertIn("AWAITING <KIND>", text)
            self.assertIn("GLASS", text)
            self.assertIn("verbatim", text)
            self.assertIn("lastAgentId", text)
            self.assertIn("Resume", text)
            self.assertNotIn("SendGrokBotUserMessage", text)
            self.assertTrue(any(p.name == "offload-stop.json" for p in written))


class StoreTests(unittest.TestCase):
    def test_inbox_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            store.upsert_bot("abc", name="x", state="done", collected=False)
            store.append_inbox("abc", {"summary": "pong"})
            rows = store.read_inbox("abc")
            self.assertEqual(rows[0]["summary"], "pong")
            self.assertEqual(store.unread(), ["abc"])
            store.set_last("abc")
            self.assertEqual(store.last_agent_id(), "abc")


class ParserTests(unittest.TestCase):
    def test_send_flags(self):
        p = build_parser()
        args = p.parse_args(["send", "--new", "smoke", "--watch", "reply with pong"])
        self.assertEqual(args.new, "smoke")
        self.assertTrue(args.watch)
        self.assertEqual(args.task, "reply with pong")

    def test_briefing_flag(self):
        p = build_parser()
        args = p.parse_args(["briefing"])
        self.assertEqual(args.func.__name__, "cmd_briefing")


class DoctorCliTests(unittest.TestCase):
    def test_missing_app_fails_with_paths_tried(self):
        import os
        from offload.cli import main

        env = {
            "OFFLOAD_APP": "/tmp/offload-no-such-Grok-Bot.app",
            "OFFLOAD_SECRETS": "/tmp/offload-no-sand-secrets.json",
            "OFFLOAD_TOKEN_FILE": "/tmp/offload-no-token",
        }
        buf = io.StringIO()
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("OFFLOAD_TOKEN", None)
            os.environ.pop("GROK_BOT_ACCESS_TOKEN", None)
            with patch("sys.stdout", buf):
                rc = main(["--json", "doctor"])
        self.assertNotEqual(rc, 0)
        report = json.loads(buf.getvalue())
        self.assertFalse(report["ok"])
        app = next(c for c in report["checks"] if c["name"] == "app")
        self.assertFalse(app["ok"])
        self.assertIn("tried", app["detail"].lower())


class AwaitingTests(unittest.TestCase):
    def test_awaiting_dict_uses_question(self):
        from offload.cli import _awaiting_text

        self.assertEqual(
            _awaiting_text({"question": "Need the API key?"}, ["earlier"]),
            "Need the API key?",
        )

    def test_awaiting_true_falls_back_to_last_text(self):
        from offload.cli import _awaiting_text

        self.assertEqual(_awaiting_text(True, ["Please log in to GitHub"]), "Please log in to GitHub")


class MatchBotTests(unittest.TestCase):
    def test_one_word_overlap_does_not_reuse(self):
        from offload.route import match_bot

        agents = [
            {"agentId": "1", "name": "ResumeBot", "description": "search jobs and write a resume"},
        ]
        picked = match_bot(agents, "search how auth is wired")
        self.assertEqual(picked["action"], "need_bot")
        self.assertIsNone(picked["agent"])

    def test_two_token_overlap_reuses(self):
        from offload.route import match_bot

        agents = [
            {
                "agentId": "2",
                "name": "auth-reader",
                "description": "research auth wiring in the repo",
            }
        ]
        picked = match_bot(agents, "research the auth wiring")
        self.assertEqual(picked["action"], "reuse")
        self.assertEqual(picked["agent"]["agentId"], "2")

    def test_explicit_name_creates_when_missing(self):
        from offload.route import match_bot

        picked = match_bot([], "anything", name="offload-smoke")
        self.assertEqual(picked["action"], "create")


class RouteCliTests(unittest.TestCase):
    def test_route_json(self):
        p = build_parser()
        args = p.parse_args(["--json", "route", "research the auth wiring"])
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            rc = args.func(args)
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["route"], "bot")


if __name__ == "__main__":
    unittest.main()
