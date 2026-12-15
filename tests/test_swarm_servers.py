"""Regression tests for MCP stdio protocol, tool-arg validation, caching and sidecar hardening fixes."""

from __future__ import annotations

import http.client
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(ROOT / "scripts"))

import mcp_server as ms  # noqa: E402
import sidecar_server as ss  # noqa: E402
import transcript_metrics as tm  # noqa: E402

T0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)


def _ts(seconds: int) -> str:
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _planner(sec: int, ctx: int) -> dict:
    return {
        "type": "PLANNER_RESPONSE",
        "created_at": _ts(sec),
        "model": "gemini-4-flash",
        "input_tokens": 1_000,
        "cache_read_tokens": ctx,
        "output_tokens": 100,
    }


def _run_main(*lines: str) -> tuple[list, str]:
    out = io.StringIO()
    with mock.patch.object(sys, "stdin", io.StringIO("\n".join(lines) + "\n")), mock.patch.object(sys, "stdout", out):
        assert ms.main() == 0
    raw = out.getvalue()
    return [json.loads(ln) for ln in raw.splitlines() if ln.strip()], raw


def _rpc(i, method, params=None) -> str:
    msg = {"jsonrpc": "2.0", "id": i, "method": method}
    if params is not None:
        msg["params"] = params
    return json.dumps(msg)


class McpProtocolEdgeCaseTests(unittest.TestCase):
    def test_invalid_ids_and_methods_are_invalid_request(self) -> None:
        msgs, raw = _run_main(
            '{"jsonrpc":"2.0","id":NaN,"method":"ping"}',
            '{"jsonrpc":"2.0","id":true,"method":"ping"}',
            '{"jsonrpc":"2.0","id":{"a":1},"method":"ping"}',
            '{"jsonrpc":"2.0","id":7}',
            '{"jsonrpc":"2.0","id":8,"method":5}',
            _rpc(9, "ping"),
        )
        # Previously a NaN id was echoed back as a bare NaN token: invalid JSON on the protocol stream.
        self.assertNotIn("NaN", raw)
        self.assertEqual(len(msgs), 6)
        for m in msgs[:3]:
            self.assertIsNone(m["id"])
            self.assertEqual(m["error"]["code"], -32600)
        self.assertEqual(msgs[3]["id"], 7)
        self.assertEqual(msgs[3]["error"]["code"], -32600)
        self.assertEqual(msgs[4]["error"]["code"], -32600)
        self.assertEqual(msgs[5], {"jsonrpc": "2.0", "id": 9, "result": {}})

    def test_batch_requests_are_answered_as_array(self) -> None:
        batch = json.dumps([
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            5,
        ])
        msgs, _ = _run_main(batch, "[]", _rpc(2, "ping"))
        self.assertIsInstance(msgs[0], list)
        self.assertEqual(msgs[0][0], {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertEqual(msgs[0][1]["error"]["code"], -32600)
        self.assertEqual(len(msgs[0]), 2)  # notification unanswered
        self.assertEqual(msgs[1]["error"]["code"], -32600)
        self.assertEqual(msgs[2]["id"], 2)

    def test_unknown_resource_uses_mcp_resource_not_found_code(self) -> None:
        msgs, _ = _run_main(
            _rpc(1, "resources/read", {"uri": "file:///etc/passwd"}),
            _rpc(2, "resources/templates/list"),
        )
        self.assertEqual(msgs[0]["error"]["code"], -32002)
        self.assertEqual(msgs[1]["result"], {"resourceTemplates": []})

    def test_non_finite_tool_output_is_valid_json(self) -> None:
        nan_res = {"content": [{"type": "text", "text": "x"}], "structuredContent": {"a": float("nan"), "b": [float("inf")]}}
        with mock.patch.object(ms, "call_tool", return_value=nan_res):
            msgs, raw = _run_main(_rpc(1, "tools/call", {"name": "get_learned_insights"}))
        self.assertNotIn("NaN", raw)
        self.assertNotIn("Infinity", raw)
        self.assertEqual(msgs[0]["result"]["structuredContent"], {"a": None, "b": [None]})

    def test_stray_print_in_tool_never_reaches_protocol_stream(self) -> None:
        def noisy(name, args):
            print("debug noise from a library")
            return {"content": [{"type": "text", "text": "ok"}]}

        err = io.StringIO()
        with mock.patch.object(ms, "call_tool", side_effect=noisy), mock.patch.object(sys, "stderr", err):
            msgs, raw = _run_main(_rpc(1, "tools/call", {"name": "get_learned_insights"}), _rpc(2, "ping"))
        self.assertNotIn("debug noise", raw)
        self.assertIn("debug noise", err.getvalue())
        self.assertEqual([m["id"] for m in msgs], [1, 2])

    def test_internal_error_uses_internal_error_code_and_server_survives(self) -> None:
        with mock.patch.object(ms, "_dispatch", side_effect=[RuntimeError("boom"), {}]):
            msgs, _ = _run_main(_rpc(1, "tools/list"), _rpc(2, "ping"))
        self.assertEqual(msgs[0]["error"]["code"], -32603)
        self.assertEqual(msgs[1]["result"], {})


class McpToolArgValidationTests(unittest.TestCase):
    def test_boolean_flags_reject_truthy_strings(self) -> None:
        for name, key in (
            ("get_latency_breakdown", "include_subagents"),
            ("get_model_error_rates", "refresh"),
            ("reset_killed_subagents_ledger", "confirm"),
            ("app_get_dashboard", "include_handoff"),
        ):
            res = ms.call_tool(name, {key: "false"})
            self.assertTrue(res.get("isError"), msg=(name, res))
            self.assertIn(f"Invalid {key}", res["content"][0]["text"])

    def test_days_and_user_note_types(self) -> None:
        self.assertTrue(ms.call_tool("get_weekly_report", {"days": "7"})["isError"])
        self.assertTrue(ms.call_tool("app_get_diagnostics", {"user_note": 5})["isError"])
        self.assertTrue(ms.call_tool("app_get_diagnostics", {"user_note": "x" * 20_000})["isError"])

    def test_schema_matches_validation(self) -> None:
        by_name = {t["name"]: t for t in ms.TOOLS}
        days = by_name["get_weekly_report"]["inputSchema"]["properties"]["days"]
        self.assertEqual((days["minimum"], days["maximum"]), (1, 90))
        for tool in ms.TOOLS:
            for prop, spec in tool["inputSchema"].get("properties", {}).items():
                if prop in ms._BOOL_ARGS:
                    self.assertEqual(spec["type"], "boolean", msg=(tool["name"], prop))
                if prop in ms._STRING_ARGS:
                    self.assertEqual(spec["type"], "string", msg=(tool["name"], prop))

    def test_skill_doc_lists_every_model_facing_tool_with_real_args(self) -> None:
        doc = (ROOT / "skills" / "agy-scope" / "SKILL.md").read_text(encoding="utf-8")
        for tool in ms.TOOLS:
            if tool["name"].startswith("app_"):
                continue
            self.assertIn(f"`{tool['name']}(", doc)
        self.assertNotIn("window_hours", doc)  # get_model_error_rates never accepted it
        self.assertIn("get_model_error_rates(refresh?", doc)


class HandoffCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        ms._HANDOFF_CACHE.clear()
        metrics = {"found": True, "conversation_id": "c1", "total_context_tokens": 1000, "cache_hit_pct": 50.0}
        self._p = [
            mock.patch.object(tm, "analyze_transcript", return_value=metrics),
            mock.patch.object(tm, "extract_handoff_context", return_value={"goal_summary": "", "files_touched": []}),
        ]
        for p in self._p:
            p.start()

    def tearDown(self) -> None:
        for p in self._p:
            p.stop()
        ms._HANDOFF_CACHE.clear()

    def test_different_files_are_not_served_from_stale_cache(self) -> None:
        h1 = ms.call_tool("prepare_clean_handoff", {"goal_summary": "G", "files_touched": ["a.py"]})
        h2 = ms.call_tool("prepare_clean_handoff", {"goal_summary": "G", "files_touched": ["b.py"]})
        self.assertIn("a.py", h1["content"][0]["text"])
        self.assertIn("b.py", h2["content"][0]["text"])
        self.assertFalse(h2["structuredContent"]["deduplicated"])
        h3 = ms.call_tool("prepare_clean_handoff", {"goal_summary": "G", "files_touched": ["b.py"]})
        self.assertTrue(h3["structuredContent"]["deduplicated"])

    def test_explicit_idempotency_key_replays_first_result(self) -> None:
        h1 = ms.call_tool("prepare_clean_handoff", {"goal_summary": "G", "files_touched": ["a.py"], "idempotency_key": "k"})
        h2 = ms.call_tool("prepare_clean_handoff", {"goal_summary": "G", "files_touched": ["b.py"], "idempotency_key": "k"})
        self.assertTrue(h2["structuredContent"]["deduplicated"])
        self.assertEqual(h1["content"][0]["text"], h2["content"][0]["text"])

    def test_json_quoted_transcript_paths_are_unwrapped(self) -> None:
        with mock.patch.object(
            tm, "extract_handoff_context",
            return_value={"goal_summary": "", "files_touched": ['"/repo/a.py"', "/repo/a.py", "'/repo/b.py'"]},
        ):
            res = ms.call_tool("prepare_clean_handoff", {"goal_summary": "Q"})
        text = res["content"][0]["text"]
        self.assertIn("- `/repo/a.py`", text)
        self.assertIn("- `/repo/b.py`", text)
        self.assertNotIn('"/repo', text)
        self.assertEqual(text.count("/repo/a.py"), 1)


class SingleFlightTests(unittest.TestCase):
    def test_concurrent_storage_scans_are_coalesced(self) -> None:
        calls = []

        def slow_scan():
            calls.append(1)
            time.sleep(0.2)
            return {"found": True, "n": len(calls)}

        with mock.patch.object(ms, "_storage_cache", None), mock.patch.object(tm, "inspect_storage_bloat", side_effect=slow_scan):
            results = []
            threads = [threading.Thread(target=lambda: results.append(ms._get_cached_storage_bloat())) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 6)
        self.assertTrue(all(r == {"found": True, "n": 1} for r in results))

    def test_single_flight_propagates_errors_and_clears_slot(self) -> None:
        with self.assertRaises(RuntimeError):
            ms._single_flight("k-err", lambda: (_ for _ in ()).throw(RuntimeError("x")))
        self.assertEqual(ms._single_flight("k-err", lambda: 3), 3)
        self.assertNotIn("k-err", ms._INFLIGHT)

    def test_dashboard_coalescing_keeps_per_caller_etag_semantics(self) -> None:
        built = []
        gate = threading.Event()

        def fake_build(args):
            built.append(args.get("etag"))
            gate.wait(2)
            return {"etag": "E2", "metrics": {}}

        with mock.patch.object(ms, "_build_dashboard_payload_uncoalesced", side_effect=fake_build):
            out: dict[str, dict] = {}
            t1 = threading.Thread(target=lambda: out.setdefault("a", ms._build_dashboard_payload({"etag": "E1"})))
            t2 = threading.Thread(target=lambda: out.setdefault("b", ms._build_dashboard_payload({"etag": "E2"})))
            t1.start()
            time.sleep(0.1)
            t2.start()
            time.sleep(0.1)
            gate.set()
            t1.join()
            t2.join()
        self.assertEqual(len(built), 1)
        self.assertEqual(out["a"]["etag"], "E2")
        self.assertNotIn("unchanged", out["a"])
        self.assertEqual(out["b"], {"unchanged": True, "etag": "E2"})


class TranscriptGrowthCacheTests(unittest.TestCase):
    def test_context_health_tracks_appended_turns(self) -> None:
        conv = "5e1f0c2a-aaaa-bbbb-cccc-0123456789ab"
        tp = _isolated_env.SESSION_HOME / "brain" / conv / ".system_generated" / "logs" / "transcript.jsonl"
        tp.parent.mkdir(parents=True, exist_ok=True)
        rows = [{"type": "USER_EXPLICIT", "created_at": _ts(0), "content": "<USER_REQUEST>go</USER_REQUEST>"}]
        rows += [_planner(5 + i * 5, 10_000 + i * 1_000) for i in range(3)]
        tp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        r1 = ms.call_tool("get_context_health", {"transcript_path": str(tp)})["structuredContent"]
        with tp.open("a", encoding="utf-8") as fh:
            for i in range(3, 6):
                fh.write(json.dumps(_planner(5 + i * 5, 10_000 + i * 1_000)) + "\n")
        r2 = ms.call_tool("get_context_health", {"transcript_path": str(tp)})["structuredContent"]
        self.assertGreater(r2["turn_count"], r1["turn_count"])
        self.assertGreater(r2["total_context_tokens"], r1["total_context_tokens"])


class SidecarHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(os.environ, {"ANTIGRAVITY_SIDECAR_UI_TOKEN": "tok-abc", "PLUGIN_DATA": self._tmp.name})
        self._env.start()
        self.srv = ss.create_server(port=0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self._env.stop()
        self._tmp.cleanup()

    def _post(self, body: dict) -> tuple[int, dict, bytes]:
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("POST", "/api/tool", body=json.dumps(body), headers={
            "Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json", "x-sidecar-token": "tok-abc",
        })
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, dict(r.getheaders()), data

    def test_non_finite_tool_output_is_strict_json(self) -> None:
        with mock.patch.object(ms, "call_tool", return_value={"structuredContent": {"x": float("nan")}}):
            status, headers, data = self._post({"name": "app_get_ui_prefs"})
        self.assertEqual(status, 200)
        self.assertNotIn(b"NaN", data)
        self.assertEqual(json.loads(data), {"structuredContent": {"x": None}})
        self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")

    def test_backlog_limit_returns_503_instead_of_queueing(self) -> None:
        with mock.patch.object(ss, "_tools_in_flight", ss._MAX_TOOLS_IN_FLIGHT):
            status, _, data = self._post({"name": "app_get_ui_prefs"})
        self.assertEqual(status, 503)
        self.assertIn(b"busy", data)
        status, _, _ = self._post({"name": "app_get_ui_prefs"})
        self.assertEqual(status, 200)
        self.assertEqual(ss._tools_in_flight, 0)  # slot released after completion

    def test_slot_released_when_tool_raises(self) -> None:
        with mock.patch.object(ms, "call_tool", side_effect=RuntimeError("boom")):
            status, _, _ = self._post({"name": "app_get_ui_prefs"})
        self.assertEqual(status, 500)
        self.assertEqual(ss._tools_in_flight, 0)


class SidecarProcessTests(unittest.TestCase):
    def test_sigterm_exits_cleanly(self) -> None:
        if not hasattr(signal, "SIGTERM") or os.name == "nt":
            self.skipTest("POSIX only")
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        env = _isolated_env.isolated_env(ANTIGRAVITY_SIDECAR_WEB_PORT=str(port), ANTIGRAVITY_SIDECAR_UI_TOKEN="t")
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "sidecar_server.py")],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    socket.create_connection(("127.0.0.1", port), 0.2).close()
                    break
                except OSError:
                    time.sleep(0.05)
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if proc.stderr:
                proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
