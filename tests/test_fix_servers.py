"""Tests for sidecar/MCP server hardening: XSS escaping, Host/Origin checks, auth, protocol, cooldown."""

from __future__ import annotations

import http.client
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(ROOT / "scripts"))

import doctor  # noqa: E402
import mcp_server as ms  # noqa: E402
import sidecar_server as ss  # noqa: E402
import storage_and_bloat as sb  # noqa: E402
import worker_health as wh  # noqa: E402

CONV = "0b5a2c1e-1111-2222-3333-444455556666"


class SidecarEscapingTests(unittest.TestCase):
    def test_script_breakout_is_escaped(self) -> None:
        out = ss._json_for_script({"x": "</script><script>alert(1)</script>&\u2028\u2029"})
        self.assertNotIn("<", out)
        self.assertNotIn(">", out)
        self.assertNotIn("&", out)
        self.assertNotIn("\u2028", out)
        self.assertIn("\\u003c/script\\u003e", out)
        self.assertEqual(json.loads(out)["x"], "</script><script>alert(1)</script>&\u2028\u2029")

    def test_invalid_conversation_id_dropped(self) -> None:
        shim = ss._sidecar_shim_script("tok", "</script><script>alert(1)</script>")
        self.assertNotIn("alert", shim)
        self.assertIn('"conversationId": ""', shim)
        self.assertIn(CONV, ss._sidecar_shim_script("tok", CONV))


class SidecarHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(os.environ, {"ANTIGRAVITY_SIDECAR_UI_TOKEN": "tok-xyz", "PLUGIN_DATA": self._tmp.name})
        self._env.start()
        self.srv = ss.create_server(port=0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self._env.stop()
        self._tmp.cleanup()

    def _req(self, method: str, path: str, *, body: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            hdrs = {"Host": f"127.0.0.1:{self.port}"}
            hdrs.update(headers or {})
            conn.request(method, path, body=body, headers=hdrs)
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    def _post_tool(self, name: str, args: dict | None = None, **headers: str) -> tuple[int, dict[str, str], bytes]:
        hdrs = {"Content-Type": "application/json", "x-sidecar-token": "tok-xyz"}
        hdrs.update(headers)
        return self._req("POST", "/api/tool", body=json.dumps({"name": name, "arguments": args or {}}).encode(), headers=hdrs)

    def test_bad_host_rejected(self) -> None:
        status, _, _ = self._req("GET", "/ui.html", headers={"Host": f"evil.example:{self.port}"})
        self.assertEqual(status, 403)
        status, _, _ = self._post_tool("app_get_ui_prefs", Host="attacker.test")
        self.assertEqual(status, 403)
        status, _, _ = self._req("GET", "/healthz", headers={"Host": f"localhost:{self.port}"})
        self.assertEqual(status, 200)

    def test_cross_origin_post_rejected(self) -> None:
        status, _, _ = self._post_tool("app_get_ui_prefs", Origin="http://evil.example")
        self.assertEqual(status, 403)
        status, _, _ = self._post_tool("app_get_ui_prefs", Origin=f"http://127.0.0.1:{self.port}")
        self.assertEqual(status, 200)

    def test_ui_has_csp_and_escaped_conv_id(self) -> None:
        status, hdrs, body = self._req("GET", "/ui.html?conversationId=%3C%2Fscript%3E%3Cscript%3Ealert(1)")
        self.assertEqual(status, 200)
        self.assertIn("connect-src 'self'", hdrs.get("content-security-policy", ""))
        self.assertNotIn(b"alert(1)", body)

    def test_token_required_and_query_token_ignored(self) -> None:
        status, _, _ = self._req(
            "POST", "/api/tool?token=tok-xyz",
            body=b'{"name":"app_get_ui_prefs"}', headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 401)
        status, _, _ = self._post_tool("app_get_ui_prefs", **{"x-sidecar-token": "wrong"})
        self.assertEqual(status, 401)

    def test_content_type_required(self) -> None:
        status, _, _ = self._post_tool("app_get_ui_prefs", **{"Content-Type": "text/plain"})
        self.assertEqual(status, 415)

    def test_dashboard_tools_allowed_and_reset_is_error(self) -> None:
        status, _, body = self._post_tool("reset_killed_subagents_ledger", {})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body).get("isError"))
        for name in ("get_latency_breakdown", "get_model_error_rates"):
            self.assertIn(name, ss._ALLOWED_TOOLS)

    def test_missing_viewer_returns_404(self) -> None:
        with mock.patch.dict(os.environ, {"AGY_SCOPE_APP_HTML": str(Path(self._tmp.name) / "nope.html")}):
            status, _, _ = self._req("GET", "/ui.html")
        self.assertEqual(status, 404)

    def test_random_token_generated_when_unset(self) -> None:
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_SIDECAR_UI_TOKEN": ""}):
            srv = ss.create_server(port=0)
            srv.server_close()
        self.assertFalse(ss._check_token({}, ""))
        with self.assertRaises(ValueError):
            ss.create_server(host="0.0.0.0", port=0)

    def test_port_in_use_exits_nonzero(self) -> None:
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_SIDECAR_WEB_PORT": str(self.port), "AGY_SCOPE_SIDECAR_BIND_BACKOFF_S": "0"}), \
                mock.patch.object(sys, "stderr", err):
            self.assertEqual(ss.main(), 2)
        self.assertIn("already in use", err.getvalue())


class McpProtocolTests(unittest.TestCase):
    def _run(self, *lines: str) -> list[dict]:
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("\n".join(lines) + "\n")), mock.patch.object(sys, "stdout", out):
            self.assertEqual(ms.main(), 0)
        return [json.loads(ln) for ln in out.getvalue().splitlines() if ln.strip()]

    def test_protocol_responses(self) -> None:
        msgs = self._run(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
            "{not json",
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "nope_tool"}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_context_health", "arguments": {"conversation_id": "../etc"}}}),
            json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "prepare_clean_handoff", "arguments": {"goal_summary": 42}}}),
            json.dumps({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "reset_killed_subagents_ledger", "arguments": {}}}),
        )
        self.assertEqual(len(msgs), 7)  # notification unanswered
        by_id = {m["id"]: m for m in msgs if m["id"] is not None}
        self.assertEqual(by_id[1]["result"]["protocolVersion"], ms.LATEST_PROTOCOL_VERSION)
        self.assertEqual(by_id[2]["result"]["protocolVersion"], "2024-11-05")
        parse_err = [m for m in msgs if m["id"] is None]
        self.assertEqual(parse_err[0]["error"]["code"], -32700)
        self.assertEqual(by_id[3]["error"]["code"], -32602)
        for i in (4, 5, 6):
            self.assertTrue(by_id[i]["result"]["isError"], msg=by_id[i])
            self.assertEqual(by_id[i]["result"]["content"][0]["type"], "text")

    def test_tool_exception_is_in_band(self) -> None:
        with mock.patch.object(ms, "_handle_tool_call", side_effect=RuntimeError("boom")):
            res = ms.call_tool("get_learned_insights", {})
        self.assertTrue(res["isError"])
        self.assertIn("boom", res["content"][0]["text"])


class ModelRatesCooldownTests(unittest.TestCase):
    def test_empty_fresh_rates_do_not_rescan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(wh, "_antigravity_home", return_value=Path(tmp)), \
                mock.patch.object(wh, "load_rates", return_value=({}, False)), \
                mock.patch.object(wh, "refresh_rates", return_value={}) as refresh:
            ms._handle_tool_call("get_model_error_rates", {})
            refresh.assert_not_called()

    def test_stale_refresh_honours_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(wh, "_antigravity_home", return_value=Path(tmp)), \
                mock.patch.object(wh, "load_rates", return_value=({}, True)), \
                mock.patch.object(wh, "refresh_rates", return_value={}) as refresh, \
                mock.patch.object(ms, "_last_rates_refresh", float("-inf")):
            ms._handle_tool_call("get_model_error_rates", {})
            ms._handle_tool_call("get_model_error_rates", {"refresh": True})
            self.assertEqual(refresh.call_count, 1)

    def test_recommend_model_tolerates_hand_edited_cache(self) -> None:
        rates = {"bad": {"steps": 999}, "worse": {}, "junk": "x", "ok": {"steps": 500, "per100": 1.5}}
        self.assertTrue(wh.recommend_model(rates).startswith("ok"))  # type: ignore[arg-type]


class StorageAndDoctorTests(unittest.TestCase):
    def test_workspace_path_must_be_directory_and_symlinks_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "secret.md"
            outside.write_text("s" * 1000, encoding="utf-8")
            ws = Path(tmp) / "ws"
            ws.mkdir()
            (ws / "AGENTS.md").symlink_to(outside)
            res = sb.audit_rule_bloat(str(ws), include_plugins=False)
            self.assertFalse(any(f["path"].endswith("AGENTS.md") for f in res["files"]))
            res2 = sb.audit_rule_bloat(str(outside), include_plugins=False)
            self.assertFalse(any("secret" in f["path"] for f in res2["files"]))

    def test_rules_read_capped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            big = Path(tmp) / "AGENTS.md"
            big.write_text("w" * (sb.RULES_FILE_READ_CAP_BYTES * 2), encoding="utf-8")
            chars, truncated = sb._read_capped_chars(big)
            self.assertTrue(truncated)
            self.assertEqual(chars, sb.RULES_FILE_READ_CAP_BYTES * 2)

    def test_dir_size_extrapolates_beyond_sample(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "brain" / "conv"
            d.mkdir(parents=True)
            for i in range(30):
                (d / f"f{i}.txt").write_bytes(b"x" * 100)
            total, count, _, truncated = sb._dir_size_and_count(Path(tmp) / "brain", per_dir_cap=10, include_truncated=True)
            self.assertEqual(count, 30)
            self.assertEqual(total, 3000)
            self.assertFalse(truncated)
            _, _, _, truncated = sb._dir_size_and_count(Path(tmp) / "brain", max_entries=5, include_truncated=True)
            self.assertTrue(truncated)

    def test_doctor_checks_launcher_and_extra_manifests(self) -> None:
        names = {c["name"] for c in doctor.run_doctor()["checks"]}
        self.assertIn("python_launcher", names)
        self.assertIn("gemini-extension.json", names)
        self.assertIn("sidecars/monitor/sidecar.json", names)


if __name__ == "__main__":
    unittest.main()
