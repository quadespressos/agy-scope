"""Unit tests for always-on rule budget (20K tokens) and eager vs lazy MCP tool-bloat audits."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import hook_runner  # noqa: E402
import storage_and_bloat as sb  # noqa: E402
import transcript_metrics as tm  # noqa: E402


@contextlib.contextmanager
def _fake_home(fake_home: Path):
    """Patch Path.home and drop the GEMINI_HOME/ANTIGRAVITY_HOME overrides (set by test isolation),
    which storage_and_bloat._gemini_base_dir would otherwise prefer over Path.home()."""
    env = {k: v for k, v in os.environ.items() if k not in ("GEMINI_HOME", "ANTIGRAVITY_HOME")}
    with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(Path, "home", return_value=fake_home):
        yield


class TestStorageAndBloat(unittest.TestCase):
    def test_rule_bloat_tracks_plugin_rules_and_20k_auto_demotion_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            ws = Path(tmp) / "ws"
            plugin_rules = fake_home / ".gemini" / "config" / "plugins" / "big-plugin" / "rules"
            plugin_rules.mkdir(parents=True)
            ws.mkdir(parents=True)

            # 12,000 chars in plugin rules (~3,000 tokens): under 20K budget, no workspace bloat -> not bloated
            (plugin_rules / "AGENTS.md").write_text("p" * 12_000, encoding="utf-8")
            with _fake_home(fake_home):
                res = sb.audit_rule_bloat(str(ws))
            self.assertEqual(res["plugin_chars"], 12_000)
            self.assertEqual(res["user_workspace_chars"], 0)
            self.assertEqual(res["est_tokens"], 3_000)
            self.assertEqual(res["budget_tokens"], 20_000)
            self.assertFalse(res["demotion_risk"])
            self.assertFalse(res["exceeds_budget"])
            self.assertFalse(res["is_bloated"])

            # Add 72,000 chars in workspace AGENTS.md -> total 84,000 chars (~21,000 tokens > 20,000 budget)
            (ws / "AGENTS.md").write_text("w" * 72_000, encoding="utf-8")
            with _fake_home(fake_home):
                over = sb.audit_rule_bloat(str(ws))
            self.assertTrue(over["demotion_risk"])
            self.assertTrue(over["exceeds_budget"])
            self.assertTrue(over["is_critical_bloat"])
            self.assertIsNotNone(over["largest_file"])
            self.assertTrue(over["largest_file"]["path"].endswith("AGENTS.md"))
            self.assertEqual(over["largest_file"]["chars"], 72_000)

            with (
                _fake_home(fake_home),
                mock.patch.object(hook_runner, "_ensure_titlebar_companion"),
                mock.patch.object(tm, "candidate_antigravity_homes", return_value=[fake_home / ".gemini" / "antigravity-insiders"]),
            ):
                ss = hook_runner.handle_session_start({"workspacePath": str(ws), "conversationId": "conv-rules"})
            msg = ss["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("20,000-token always-on budget", msg)
            self.assertIn("auto-demotion", msg)
            self.assertIn("AGENTS.md", msg)

    def test_tool_bloat_distinguishes_eager_vs_lazy_mcp_servers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            ws = Path(tmp) / "ws"
            ws.mkdir(parents=True)
            (ws / ".mcp.json").write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "gemini-api-docs": {
                                "serverUrl": "https://example.invalid",
                                "tools": {
                                    "search": {"eager": True},
                                    "get_doc": {"eager": True},
                                    "list_models": {"eager": True},
                                    "count_tokens": {"eager": True},
                                    "lazy_tool": {"eager": False},
                                },
                            },
                            "supabase": {"command": "npx", "args": ["supabase-mcp"]},
                            "disabled-srv": {"command": "echo", "disabled": True, "eager": True},
                        }
                    }
                ),
                encoding="utf-8",
            )
            with _fake_home(fake_home):
                res = sb.audit_tool_bloat(lambda: [fake_home / ".gemini"], str(ws))
            self.assertEqual(res["mcp_server_count"], 2)
            self.assertEqual(res["eager_servers"], ["gemini-api-docs"])
            self.assertEqual(res["lazy_servers"], ["supabase"])
            self.assertEqual(res["eager_tool_count"], 4)
            self.assertTrue(res["is_tool_bloated"])

            with (
                _fake_home(fake_home),
                mock.patch.object(hook_runner, "_ensure_titlebar_companion"),
                mock.patch.object(tm, "candidate_antigravity_homes", return_value=[fake_home / ".gemini"]),
            ):
                ss = hook_runner.handle_session_start({"workspacePath": str(ws), "conversationId": "conv-mcp"})
            msg = ss["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Tool-bloat warning:", msg)
            self.assertIn("4 eager tool(s), 1 lazy server(s)", msg)
            self.assertIn("gemini-api-docs.search", msg)


if __name__ == "__main__":
    unittest.main()
