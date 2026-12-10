import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import hook_runner  # noqa: E402
import mcp_server  # noqa: E402
import telemetry_learner as tl  # noqa: E402
import transcript_metrics as tm  # noqa: E402


class HooksContract(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads((PLUGIN_ROOT / "hooks.json").read_text())["agy-scope"]

    def test_pretooluse_wired_grouped(self):
        grp = self.cfg["PreToolUse"][0]
        self.assertIn("hooks", grp)
        for t in ("write_file", "edit_file", "run_command", "enter_plan_mode"):
            self.assertRegex(t, re.compile("^(?:" + grp["matcher"] + ")$"))
        self.assertIn("PreToolUse", grp["hooks"][0]["command"])

    def test_flat_events(self):
        for ev in ("SessionStart", "PreInvocation", "PostInvocation", "Stop"):
            self.assertNotIn("matcher", self.cfg[ev][0])
            self.assertEqual(self.cfg[ev][0]["type"], "command")

    def test_subprocess_pretooluse_deny_has_reason(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "ledger.json"
            ledger.write_text(json.dumps({"sub-dead-1": time.time()}))
            env = _isolated_env.isolated_env(td)
            code = (
                "import sys,json;sys.path.insert(0,'scripts');"
                "import transcript_metrics as tm, hook_runner as h;"
                f"tm._ledger_path=lambda: __import__('pathlib').Path({str(ledger)!r});"
                "sys.argv=['x','PreToolUse'];h.main()"
            )
            p = subprocess.run(
                [sys.executable, "-c", code], cwd=PLUGIN_ROOT, env=env, capture_output=True, text=True,
                input=json.dumps({"conversationId": "sub-dead-1", "toolName": "run_command", "toolInput": {"CommandLine": "ls"}}),
                timeout=20,
            )
            out = json.loads(p.stdout.strip().splitlines()[-1])
            self.assertEqual(out.get("decision"), "deny")
            self.assertTrue(out.get("reason"))

    def test_subprocess_empty_payload(self):
        p = subprocess.run(
            [sys.executable, "scripts/hook_runner.py", "PreToolUse"], cwd=PLUGIN_ROOT,
            env=_isolated_env.isolated_env(), capture_output=True, text=True, input="{}", timeout=20,
        )
        self.assertEqual(p.returncode, 0)
        self.assertNotEqual(json.loads(p.stdout.strip() or "{}").get("decision"), "allow")


class PendingWarnings(unittest.TestCase):
    def test_dedup_and_pop_by_id(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "s.db"
            tl.queue_pending_warning("c1", "cat", "m1", db_path=db)
            tl.queue_pending_warning("c1", "cat", "m1", db_path=db)
            tl.queue_pending_warning("c1", "cat", "m2", db_path=db)
            rows = tl.pop_pending_warnings("c1", db_path=db)
            self.assertEqual([r["message"] for r in rows], ["m1", "m2"])
            self.assertEqual(tl.pop_pending_warnings("c1", db_path=db), [])

    def test_row_inserted_between_select_and_delete_survives(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "s.db"
            tl.queue_pending_warning("c1", "cat", "old", db_path=db)
            real = tl._open_conn

            class Wrap:
                def __init__(self, cm):
                    self.cm = cm

                def __enter__(self):
                    self.conn = self.cm.__enter__()
                    outer = self.conn

                    class C:
                        def execute(s, sql, *a):
                            r = outer.execute(sql, *a)
                            if sql.strip().startswith("SELECT id"):
                                tl.queue_pending_warning("c1", "cat", "new", db_path=db)
                            return r

                        def __getattr__(s, n):
                            return getattr(outer, n)

                    return C()

                def __exit__(self, *a):
                    return self.cm.__exit__(*a)

            with mock.patch.object(tl, "_open_conn", lambda p=None: Wrap(real(p))):
                got = tl.pop_pending_warnings("c1", db_path=db)
            self.assertEqual([r["message"] for r in got], ["old"])
            self.assertEqual([r["message"] for r in tl.pop_pending_warnings("c1", db_path=db)], ["new"])


class Ledger(unittest.TestCase):
    def test_legacy_list_and_ttl(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "k.json"
            f.write_text('["legacy-1"]')
            self.assertTrue(tm.is_killed_subagent("legacy-1", ledger_file=f))
            f.write_text(json.dumps({"old": time.time() - 8 * 86400, "new": time.time()}))
            self.assertFalse(tm.is_killed_subagent("old", ledger_file=f))
            self.assertTrue(tm.is_killed_subagent("new", ledger_file=f))

    def test_record_concurrent_no_loss(self):
        import threading

        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "k.json"
            ts = [threading.Thread(target=tm.record_killed_subagents, args=([f"id-{i}"], f)) for i in range(8)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            for i in range(8):
                self.assertTrue(tm.is_killed_subagent(f"id-{i}", ledger_file=f))

    def test_reset_requires_confirm(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "k.json"
            tm.record_killed_subagents(["abc-123"], ledger_file=f)
            with mock.patch.object(tm, "_ledger_path", lambda: f):
                r = mcp_server._handle_tool_call("reset_killed_subagents_ledger", {})
            if r is not None:
                self.assertIn("Refused", r["content"][0]["text"])
                self.assertTrue(f.exists())


class TitlebarOptIn(unittest.TestCase):
    def test_default_off(self):
        env = {k: v for k, v in os.environ.items() if k != "AGY_SCOPE_TITLEBAR"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(hook_runner.subprocess, "Popen") as pop:
            hook_runner._ensure_titlebar_companion()
            pop.assert_not_called()


class AgyScopeFixesTests(unittest.TestCase):
    def test_critical_prefixes_include_new_alerts(self):
        expected = (
            "Clean-room boundary:",
            "Network timeout:",
            "Loop thrash:",
            "Capacity fan-out:",
            "Fan-out:",
            "Churn:",
            "Idle budget:",
            "Subagent/swarm on Claude",
        )
        for prefix in expected:
            self.assertIn(prefix, hook_runner._CRITICAL_PREFIXES)
            self.assertTrue(f"{prefix} sample".startswith(hook_runner._CRITICAL_PREFIXES))

    def test_is_subagent_session_checks_user_input_for_message_sender(self):
        with tempfile.TemporaryDirectory() as td:
            p_sub = Path(td) / "sub.jsonl"
            p_sub.write_text(
                json.dumps({"type": "USER_INPUT", "content": "<SYSTEM_MESSAGE>\n[Message] sender=1111-2222 done"})
                + "\n",
                encoding="utf-8",
            )
            self.assertTrue(tm.is_subagent_session(transcript_path=p_sub))

            p_user = Path(td) / "user.jsonl"
            p_user.write_text(
                json.dumps({"type": "USER_EXPLICIT", "content": "Please fix the bug"}) + "\n",
                encoding="utf-8",
            )
            self.assertFalse(tm.is_subagent_session(transcript_path=p_user))

    def test_rates_refresh_debounce_and_workspace_paths(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            self.assertTrue(hook_runner._should_spawn_rates_refresh(home, now=1000.0))
            self.assertFalse(hook_runner._should_spawn_rates_refresh(home, now=1030.0))
            self.assertTrue(hook_runner._should_spawn_rates_refresh(home, now=1065.0))
        self.assertEqual(hook_runner._workspace_path({"workspacePaths": ["/tmp/example-workspace"]}), "/tmp/example-workspace")


if __name__ == "__main__":
    unittest.main()
