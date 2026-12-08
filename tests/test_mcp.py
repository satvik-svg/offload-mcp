import base64
import io
import json
import tempfile
import unittest
from pathlib import Path


def _encode_body(obj: dict) -> str:
    return base64.b64encode(json.dumps(obj).encode("utf-8")).decode("ascii")


class FakeApi:
    def __init__(self):
        self.sent: list[tuple[str, str, str]] = []
        self.created: list[tuple[str, str]] = []
        self.stopped: list[tuple[str, str]] = []
        self.woke = False
        self.agents = [
            {
                "id": "srv-1",
                "agentId": "bot-1",
                "name": "research-bot",
                "description": "Reads and summarises",
                "harness": "TEMPORAL",
                "viewerSessionId": "sess-1",
            }
        ]
        self.status_rows = [
            {
                "agentId": "bot-1",
                "isRunning": False,
                "live": {"isComposingMessage": False, "awaiting": None},
            }
        ]
        self.entries = [
            {"body": _encode_body({"message": {"content": "Summary of auth wiring."}})}
        ]

    def list_agents(self, *, include_team: bool = True):
        return {"agents": self.agents, "truncated": False}

    def get_agent(self, ident: str):
        for a in self.agents:
            if ident in (a["agentId"], a["name"], a["id"]):
                return a
        raise RuntimeError(f"no bot {ident}")

    def box_state(self):
        return {"runState": "running", "imageUpdateAvailable": False}

    def wait_running(self, *, timeout: int = 90):
        self.woke = True
        return {"runState": "running"}

    def sessions(self, agent_id: str):
        return [{"sessionId": "sess-1"}]

    def create_agent(self, name: str, description: str, **_kwargs):
        self.created.append((name, description))
        agent = {"id": "srv-new", "agentId": "bot-new", "name": name, "viewerSessionId": "sess-new"}
        self.agents.append(agent)
        return {"agent": agent}

    def send_message(self, agent_id: str, text: str, *, session_id: str = "", **_kwargs):
        self.sent.append((agent_id, session_id, text))
        return {"dispatched": True, "delivery": "ACCEPTED_TEMPORAL"}

    def statuses(self, agent_ids=None):
        return self.status_rows

    def transcript_tail(self, agent_id: str, session_id: str = "", limit: int = 10):
        return {"entries": self.entries}

    def interrupt(self, agent_id: str, *, reason: str = "offload stop", session_id: str = ""):
        self.stopped.append((agent_id, reason))
        return {"interrupted": True}


class AwaitingClassifierTests(unittest.TestCase):
    def test_classifies_glass(self):
        from offload.awaiting import classify_awaiting

        res = classify_awaiting({"question": "Please click Take control to finish GitHub SSO login"})
        self.assertEqual(res["kind"], "GLASS")
        self.assertIn("Do NOT send credentials", res["action"])

    def test_classifies_meeting(self):
        from offload.awaiting import classify_awaiting

        res = classify_awaiting({"prompt": "Approve the join card for Google Meet"})
        self.assertEqual(res["kind"], "MEETING")

    def test_classifies_page(self):
        from offload.awaiting import classify_awaiting

        res = classify_awaiting(True, ["Done! View it at https://pages.grok.bot/abc123"])
        self.assertEqual(res["kind"], "PAGE")

    def test_classifies_text_default(self):
        from offload.awaiting import classify_awaiting

        res = classify_awaiting({"question": "Which branch should I compare?"})
        self.assertEqual(res["kind"], "TEXT")


class ContextHelperTests(unittest.TestCase):
    def test_pack_reads_repo_file_and_blocks_traversal(self):
        from offload.context import build_task_prompt

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "hello.py").write_text("print('hi')\n", encoding="utf-8")
            prompt = build_task_prompt(
                "Explain hello.py",
                repo_dir=root,
                repo_access="auto",
                files=["hello.py"],
            )
            self.assertIn("print('hi')", prompt)
            self.assertIn("### hello.py", prompt)

            with self.assertRaises(ValueError):
                build_task_prompt("bad", repo_dir=root, repo_access="pack", files=["../etc/passwd"])

    def test_local_mode_includes_repo_path(self):
        from offload.context import build_task_prompt

        with tempfile.TemporaryDirectory() as tmp:
            prompt = build_task_prompt("Check auth", repo_dir=tmp, repo_access="local")
            self.assertIn(str(Path(tmp).resolve()), prompt)
            self.assertIn("local machine / folder access", prompt)

    def test_none_mode_sends_verbatim(self):
        from offload.context import build_task_prompt

        prompt = build_task_prompt("Just search the web", repo_access="none")
        self.assertEqual(prompt, "Just search the web")

    def test_blocks_sensitive_files_and_redacts_secrets(self):
        from offload.context import build_task_prompt, redact_secrets

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("OPENAI_API_KEY=sk-1234567890abcdef12345678\n", encoding="utf-8")
            (root / "config.py").write_text(
                'TOKEN = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdef1234567890"\n',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                build_task_prompt("read env", repo_dir=root, repo_access="pack", files=[".env"])

            prompt = build_task_prompt("read cfg", repo_dir=root, repo_access="pack", files=["config.py"])
            self.assertNotIn("eyJhbGci", prompt)
            self.assertIn("[REDACTED", prompt)

        self.assertEqual(redact_secrets("Bearer abcdefghijklmnopqrstuvwxyz1234"), "Bearer [REDACTED_TOKEN]")


class McpServerTests(unittest.TestCase):
    def _make_server(self, tmp: str):
        from offload.mcp import OffloadMcpServer
        from offload.state import Store

        api = FakeApi()
        store = Store(Path(tmp))
        srv = OffloadMcpServer(api_factory=lambda: api, store_factory=lambda _r=None: store)
        return srv, api, store

    def test_initialize_and_tools_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            srv, _, _ = self._make_server(tmp)
            init = srv.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            self.assertEqual(init["result"]["serverInfo"]["name"], "offload")
            self.assertIsNone(srv.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}))

            listed = srv.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            names = {t["name"] for t in listed["result"]["tools"]}
            self.assertEqual(
                names,
                {
                    "grok_bot_briefing",
                    "grok_bot_dispatch",
                    "grok_bot_status",
                    "grok_bot_collect",
                    "grok_bot_reply",
                    "grok_bot_stop",
                },
            )

    def test_dispatch_non_blocking_packs_files_and_collect_classifies_awaiting(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "sample.txt").write_text("secret-free repo snippet\n", encoding="utf-8")
            srv, api, _ = self._make_server(tmp)

            resp = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "grok_bot_dispatch",
                        "arguments": {
                            "task": "Review sample.txt",
                            "bot": "research-bot",
                            "repo_dir": tmp,
                            "files": ["sample.txt"],
                        },
                    },
                }
            )
            payload = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(payload["status"], "running")
            self.assertTrue(api.woke)
            self.assertEqual(len(api.sent), 1)
            self.assertIn("secret-free repo snippet", api.sent[0][2])

            api.status_rows = [
                {
                    "agentId": "bot-1",
                    "isRunning": False,
                    "live": {"awaiting": {"prompt": "Open computer and Take control for 2FA"}},
                }
            ]
            col = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "grok_bot_collect",
                        "arguments": {"finding_slug": "auth-check"},
                    },
                }
            )
            col_data = json.loads(col["result"]["content"][0]["text"])
            self.assertEqual(col_data["status"], "awaiting")
            self.assertEqual(col_data["awaiting"]["kind"], "GLASS")
            self.assertTrue(Path(col_data["finding"]).read_text(encoding="utf-8").startswith("AWAITING GLASS"))

            rep = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "grok_bot_reply",
                        "arguments": {"message": "continue"},
                    },
                }
            )
            rep_data = json.loads(rep["result"]["content"][0]["text"])
            self.assertEqual(rep_data["status"], "running")
            self.assertEqual(api.sent[-1][2], "continue")

            stop = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "grok_bot_stop", "arguments": {}},
                }
            )
            self.assertTrue(json.loads(stop["result"]["content"][0]["text"])["stopped"])

    def test_serve_stdio_roundtrip(self):
        from offload.mcp import serve_stdio

        with tempfile.TemporaryDirectory() as tmp:
            srv, _, _ = self._make_server(tmp)
            inp = io.StringIO(
                json.dumps({"jsonrpc": "2.0", "id": 10, "method": "ping"}) + "\n"
            )
            out = io.StringIO()
            rc = serve_stdio(srv, stdin=inp, stdout=out)
            self.assertEqual(rc, 0)
            reply = json.loads(out.getvalue().strip())
            self.assertEqual(reply, {"jsonrpc": "2.0", "id": 10, "result": {}})
