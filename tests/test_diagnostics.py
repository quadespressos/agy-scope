import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import _isolated_env  # noqa: E402
import diagnostics as diag  # noqa: E402
import mcp_server as ms  # noqa: E402


class TestDiagnostics(unittest.TestCase):
    def test_record_error_scrubs_paths_and_caps_buffer(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"AGY_SCOPE_TELEMETRY_DIR": tmp}):
                home_sample = f"{Path.home()}/secret_repo/file.py"
                diag.record_error("hook:PreInvocation", RuntimeError(f"failed at {home_sample}"), context="/Users/alice/proj")
                errs = diag.get_recent_errors(limit=10)
                self.assertEqual(len(errs), 1)
                self.assertNotIn(str(Path.home()), errs[0]["message"])
                self.assertIn("<HOME>", errs[0]["message"])
                self.assertNotIn("alice", errs[0]["context"])
                self.assertIn("<HOME>", errs[0]["context"])

    def test_build_diagnostic_bundle_sanitizes_and_builds_issue_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"AGY_SCOPE_TELEMETRY_DIR": tmp}):
                diag.record_error("sidecar:/api/tool", ValueError("bad payload"))
                metrics = {
                    "model": "gemini-4-hydrogen-medium",
                    "total_context_tokens": 64000,
                    "compaction_ceiling": 512000,
                    "cache_hit_pct": 95.5,
                    "turn_count": 12,
                    "path": "/home/dev/private-project/transcript.jsonl",
                    "title": "Secret Customer Project",
                    "conversation_id": "abc-123",
                    "alerts": [f"Warning in {Path.home()}/private/foo.py"],
                    "anomalies": [],
                    "degraded": False,
                }
                bundle = diag.build_diagnostic_bundle(metrics, user_note="Cache chip looks great")
                md = bundle["markdown"]
                self.assertNotIn("Secret Customer Project", md)
                self.assertNotIn("private-project", md)
                self.assertNotIn("abc-123", md)
                self.assertIn("<HOME>", md)
                self.assertIn("Cache chip looks great", md)
                self.assertTrue(bundle["issue_url"].startswith("https://github.com/quadespressos/agy-scope/issues/new?"))
                self.assertIn("%5BBug%5D", bundle["issue_url"])

    def test_mcp_app_get_diagnostics_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"AGY_SCOPE_TELEMETRY_DIR": tmp}):
                res = ms.call_tool("app_get_diagnostics", {"user_note": "Testing feedback"})
                self.assertIn("structuredContent", res)
                sc = res["structuredContent"]
                self.assertIn("markdown", sc)
                self.assertIn("issue_url", sc)
                self.assertIn("Testing feedback", sc["markdown"])


if __name__ == "__main__":
    unittest.main()
