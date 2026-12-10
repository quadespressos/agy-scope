"""Tests for cross-repo improvements: manifest, MCP annotations, UI prefs, swarm board stats, hook invariants."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(ROOT / "scripts"))

import benchmark_ab  # noqa: E402
import doctor  # noqa: E402
import hook_runner as hr  # noqa: E402
import mcp_server as ms  # noqa: E402
import sidecar_server  # noqa: E402
import transcript_metrics as tm  # noqa: E402


class CrossRepoImprovementsTests(unittest.TestCase):
    def test_plugin_json_has_standard_metadata(self) -> None:
        data = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertIn("author", data)
        self.assertIn("homepage", data)
        self.assertIn("repository", data)

    def test_hooks_json_post_matcher_skips_unhandled_swarm_messaging_tools(self) -> None:
        # The PostToolUse handler ignores these, so matching them only spawns Python for nothing.
        data = json.loads((ROOT / "hooks.json").read_text(encoding="utf-8"))
        post_matcher = data["agy-scope"]["PostToolUse"][0]["matcher"].split("|")
        for tool in ("post_message", "read_board", "swarm_wait", "send_message"):
            self.assertNotIn(tool, post_matcher)
        self.assertIn("swarm", post_matcher)
        self.assertIn("manage_subagents", post_matcher)

    def test_all_mcp_tools_have_annotations(self) -> None:
        for tool in ms.TOOLS:
            self.assertIn("annotations", tool, f"Missing annotations on {tool['name']}")
            self.assertIsInstance(tool["annotations"], dict)

    def test_ui_prefs_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PLUGIN_DATA": tmp}):
                res_set = ms._handle_tool_call("app_set_ui_prefs", {"prefs": {"theme": "dark", "proMode": "1"}})
                self.assertEqual(res_set["structuredContent"]["prefs"]["theme"], "dark")
                res_get = ms._handle_tool_call("app_get_ui_prefs", {})
                self.assertEqual(res_get["structuredContent"]["prefs"]["proMode"], "1")

    def test_extract_swarm_board_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conv_dir = Path(tmp) / "conv-1"
            sg_dir = conv_dir / ".system_generated"
            logs_dir = sg_dir / "logs"
            swarm_dir = sg_dir / "swarm"
            logs_dir.mkdir(parents=True)
            swarm_dir.mkdir(parents=True)
            tpath = logs_dir / "transcript.jsonl"
            tpath.write_text('{"type":"USER_INPUT","text":"hi"}\n', encoding="utf-8")
            (swarm_dir / "board.jsonl").write_text(
                '{"seq":1,"agent":"coordinator","time":"2026-12-07 16:00:00"}\n'
                '{"seq":2,"agent":"worker-1","time":"2026-12-07 16:01:00"}\n',
                encoding="utf-8",
            )
            stats = tm.extract_swarm_board_stats(transcript_path=tpath, conversation_id="conv-1")
            self.assertEqual(stats["board_message_count"], 2)
            self.assertEqual(stats["board_last_ts"], "2026-12-07 16:01:00")
            self.assertEqual(stats["board_agents"], ["coordinator", "worker-1"])

    def test_sanitize_pre_tool_use_enforces_invariants(self) -> None:
        self.assertEqual(hr.sanitize_pre_tool_use_response({}), {})
        self.assertEqual(hr.sanitize_pre_tool_use_response({"decision": "allow"}), {})
        res_blank = hr.sanitize_pre_tool_use_response({"decision": "ask", "reason": "   "})
        self.assertEqual(res_blank.get("decision"), "ask")
        self.assertTrue(res_blank.get("reason", "").strip())
        res_ok = hr.sanitize_pre_tool_use_response({"decision": "ask", "reason": "Confirm?"})
        self.assertEqual(res_ok, {"decision": "ask", "reason": "Confirm?"})
        res_overwrite = hr.sanitize_pre_tool_use_response({"decision": "allow", "overwrite": {"IsDaemon": True}})
        self.assertEqual(res_overwrite, {"decision": "allow", "overwrite": {"IsDaemon": True}})

    def test_gemini_extension_json_exists_and_valid(self) -> None:
        data = json.loads((ROOT / "gemini-extension.json").read_text(encoding="utf-8"))
        self.assertEqual(data["name"], "agy-scope")
        self.assertEqual(data["contextFileName"], "skills/agy-scope/SKILL.md")
        self.assertIn("agy-scope", data["mcpServers"])

    def test_auto_daemon_overwrite_when_enabled(self) -> None:
        payload = {"toolCall": {"id": "tc-1", "name": "run_command", "args": {"CommandLine": "npm run dev"}}}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(hr, "_companion_state_dir", return_value=Path(tmp)):
                with mock.patch.dict(os.environ, {"AGY_SCOPE_AUTO_DAEMON": "1"}):
                    resp = hr.handle_pre_tool_use(payload)
                    self.assertEqual(resp, {"decision": "allow", "overwrite": {"IsDaemon": True}})

    def test_inflight_tool_timing_records_duration(self) -> None:
        payload = {
            "conversationId": "conv-timing",
            "toolCall": {"id": "tc-99", "name": "run_command", "args": {"CommandLine": "echo ok"}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(hr, "_companion_state_dir", return_value=Path(tmp)):
                hr._record_inflight_tool_start(payload, "run_command", "conv-timing")
                dur = hr._consume_inflight_tool_duration(payload, "run_command", "conv-timing")
                self.assertIsNotNone(dur)
                self.assertGreaterEqual(dur, 0.0)
                timings_file = Path(tmp) / "tool_timings.jsonl"
                self.assertTrue(timings_file.is_file())
                rec = json.loads(timings_file.read_text(encoding="utf-8").strip())
                self.assertEqual(rec["tool"], "run_command")
                self.assertEqual(rec["conv_id"], "conv-timing")

    def test_doctor_checks_hooks_health(self) -> None:
        status, detail = doctor._check_hooks_health(ROOT)
        self.assertEqual(status, "ok", msg=detail)
        self.assertIn("hooks.json valid", detail)

    def test_mcp_server_stdio_e2e_isolated_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env.isolated_env(tmp)
            requests = "\n".join([
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_learned_insights", "arguments": {}}}),
            ]) + "\n"
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "mcp_server.py")],
                input=requests,
                text=True,
                capture_output=True,
                env=env,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
            self.assertEqual(len(lines), 3)
            self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "agy-scope")
            self.assertGreaterEqual(len(lines[1]["result"]["tools"]), 10)
            self.assertIn("content", lines[2]["result"])

    def test_sidecar_manifest_and_http_server(self) -> None:
        manifest = json.loads((ROOT / "sidecars" / "monitor" / "sidecar.json").read_text(encoding="utf-8"))
        self.assertTrue(manifest["has_web_ui"])
        self.assertEqual(manifest["ui_config"]["views"][0]["entrypoint"], "SIDECAR_UI_ENTRYPOINT_AUX_PANE")
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(
                os.environ,
                {"ANTIGRAVITY_SIDECAR_UI_TOKEN": "tok-123", "PLUGIN_DATA": tmp},
            ):
                srv = sidecar_server.create_server(host="127.0.0.1", port=0)
                port = srv.server_address[1]
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                try:
                    with opener.open(f"http://127.0.0.1:{port}/healthz", timeout=3) as r:
                        self.assertEqual(json.loads(r.read()), {"ok": True})
                    with opener.open(f"http://127.0.0.1:{port}/ui.html", timeout=3) as r:
                        html = r.read().decode("utf-8")
                        self.assertIn("__agyScopeSidecarCall", html)
                    unauth_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/tool",
                        data=b'{"name":"app_get_ui_prefs","arguments":{}}',
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        opener.open(unauth_req, timeout=3)
                    self.assertEqual(ctx.exception.code, 401)
                    auth_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/tool",
                        data=b'{"name":"app_get_ui_prefs","arguments":{}}',
                        headers={"Content-Type": "application/json", "x-sidecar-token": "tok-123"},
                        method="POST",
                    )
                    with opener.open(auth_req, timeout=3) as r:
                        data = json.loads(r.read())
                        self.assertIn("structuredContent", data)
                finally:
                    srv.shutdown()
                    srv.server_close()

    def test_ab_benchmark_shows_positive_cut(self) -> None:
        report = benchmark_ab.run_benchmark()
        self.assertEqual(report["control"]["interventions"], 0)
        self.assertEqual(report["treatment"]["interventions"], report["treatment"]["scenarios"])
        self.assertGreater(report["bloat_cut_pct"], 0.0)


if __name__ == "__main__":
    unittest.main()
