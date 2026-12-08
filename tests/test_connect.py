import json
import unittest

from offload.connectrpc import encode_frame, split_frames
from offload.route import decide_route, match_bot
from offload.client import decode_entry_body, extract_text
from offload.auth import checksum
import base64


class StreamTests(unittest.TestCase):
    def test_incomplete_read_yields_then_stops(self):
        import http.client
        from unittest.mock import patch
        from offload.connectrpc import Transport, encode_frame

        payload = encode_frame({"connected": {"streamId": "s"}})

        class FakeResp:
            def __init__(self):
                self.calls = 0

            def read(self, _n):
                self.calls += 1
                if self.calls == 1:
                    return payload
                raise http.client.IncompleteRead(b"")

            def close(self):
                pass

        t = Transport(base="https://example.invalid", headers={"Authorization": "Bearer x"})
        with patch("urllib.request.urlopen", return_value=FakeResp()):
            frames = list(t.stream("WatchGrokBotTranscripts", {}))
        self.assertEqual(frames[0]["connected"]["streamId"], "s")


class FrameTests(unittest.TestCase):
    def test_roundtrip(self):
        payload = {"connected": {"streamId": "s", "serverTimeMs": "1"}}
        raw = encode_frame(payload)
        self.assertEqual(raw[0], 0)
        frames, rest = split_frames(raw)
        self.assertEqual(rest, b"")
        self.assertEqual(len(frames), 1)
        flags, data = frames[0]
        self.assertEqual(flags, 0)
        self.assertEqual(data["connected"]["streamId"], "s")

    def test_split_partial(self):
        raw = encode_frame({"heartbeat": {"serverTimeMs": "9"}})
        frames, rest = split_frames(raw[:7])
        self.assertEqual(frames, [])
        self.assertEqual(rest, raw[:7])

    def test_end_frame_flag(self):
        raw = encode_frame({"error": None}, flags=2)
        frames, _ = split_frames(raw)
        self.assertEqual(frames[0][0], 2)


class RouteTests(unittest.TestCase):
    def test_edit_stays_local(self):
        d = decide_route("write the middleware fix")
        self.assertEqual(d["route"], "local")

    def test_research_goes_to_bot(self):
        d = decide_route("research which endpoints have no auth check")
        self.assertEqual(d["route"], "bot")

    def test_tests_go_to_bot(self):
        d = decide_route("run the test suite and summarise failures")
        self.assertEqual(d["route"], "bot")

    def test_match_reuses_named_bot(self):
        agents = [
            {"agentId": "a1", "name": "auth-scout", "description": "Reads auth wiring"},
            {"agentId": "a2", "name": "ci", "description": "runs tests"},
        ]
        hit = match_bot(agents, "auth checks in middleware", name="auth-scout")
        self.assertEqual(hit["action"], "reuse")
        self.assertEqual(hit["agent"]["agentId"], "a1")

    def test_match_need_bot_when_empty(self):
        hit = match_bot([], "anything at all about logs")
        self.assertEqual(hit["action"], "need_bot")


class EntryTests(unittest.TestCase):
    def test_decode_send_message(self):
        body = {"kind": "send-message", "message": {"type": "text", "content": "pong"}}
        b64 = base64.b64encode(json.dumps(body).encode()).decode()
        decoded = decode_entry_body({"body": b64})
        self.assertEqual(extract_text(decoded), "pong")


class CreateAgentTests(unittest.TestCase):
    def test_mints_uuid_and_calls_temporal_rpc(self):
        from offload.client import GrokBotApi

        calls = []

        class Transport:
            def unary(self, method, body, timeout=30):
                calls.append((method, body))
                return {"agent": {"agentId": body["agentId"], "name": body["name"], "id": "9"}}

        agent_id = "11111111-1111-4111-8111-111111111111"
        data = GrokBotApi(transport=Transport()).create_agent(
            "offload-smoke", "desc", agent_id=agent_id
        )
        self.assertEqual(calls[0][0], "CreateGrokBotTemporalAgent")
        self.assertEqual(calls[0][1]["agentId"], agent_id)
        self.assertEqual(calls[0][1]["harness"], "TEMPORAL")
        self.assertTrue(calls[0][1]["introductionSuppressed"])
        self.assertNotIn("purpose", calls[0][1])
        self.assertEqual(data["agent"]["agentId"], agent_id)

    def test_falls_back_when_temporal_rpc_missing(self):
        from offload.client import GrokBotApi
        from offload.connectrpc import RpcError

        calls = []

        class Transport:
            def unary(self, method, body, timeout=30):
                calls.append(method)
                if method == "CreateGrokBotTemporalAgent":
                    raise RpcError("nope", http_status=404)
                return {"agent": {"agentId": body["agentId"]}}

        GrokBotApi(transport=Transport()).create_agent(
            "x", "y", agent_id="11111111-1111-4111-8111-111111111111"
        )
        self.assertEqual(calls, ["CreateGrokBotTemporalAgent", "CreateGrokBotAgent"])


class ChecksumTests(unittest.TestCase):
    def test_stable_for_fixed_clock(self):
        a = checksum("machine", now_ms=1_790_000_000_000)
        b = checksum("machine", now_ms=1_790_000_000_000)
        self.assertEqual(a, b)
        self.assertTrue(a.endswith("machine"))


if __name__ == "__main__":
    unittest.main()
