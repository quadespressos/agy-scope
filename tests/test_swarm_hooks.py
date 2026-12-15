"""Regression tests for hook_runner / subagent_ledger / fanout_detectors false-positive and delivery fixes."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import fanout_detectors as fd  # noqa: E402
import hook_runner as hr  # noqa: E402
import subagent_ledger as sl  # noqa: E402
import telemetry_learner as tl  # noqa: E402

BASE = 1_796_300_000.0


def _iso(off: float) -> str:
    return datetime.fromtimestamp(BASE + off, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run(cmd: str, **extra) -> dict:
    return {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd, **extra}}}


class DaemonCommandPositionTests(unittest.TestCase):
    """Real transcripts: 36/36 daemon asks were commands that only *mentioned* a server."""

    NOT_DAEMON = (
        'ps aux | grep -E "next-server|next dev" | grep -v grep',
        'pgrep -af "next dev -p 3913" | head -2',
        "which cloudflared ngrok netlify vercel",
        "pip install -q numpy fastapi uvicorn httpx",
        "cat gunicorn.conf.py",
        "npm install nodemon --save-dev",
        "python3 -m http.server 4179 -d public >/dev/null 2>&1 & PID=$!\ntrap 'kill $PID' EXIT\ncurl -s localhost:4179",
        "cat > package.json <<'EOF'\n{\"scripts\": {\"dev\": \"next dev\", \"serve\": \"vite\"}}\nEOF\nnpm install",
        'git commit -m "run uvicorn behind gunicorn"',
        "timeout 30 npm run dev",
        "docker compose up -d",
    )
    DAEMON = (
        "npm run dev",
        "cd web && npm run dev",
        "PORT=3001 npx next dev",
        "nohup uvicorn app:app --reload",
        "npx -y vite --port 3000",
        "python3 -m http.server 8000",
        "tail -f app.log",
        "bash -c 'npm run dev'",
        "npm run dev &",  # backgrounded but still writing to the tool's stdout
        '"npm run dev"',  # leftover JSON string layer
    )

    def test_mentions_are_not_daemons(self):
        for cmd in self.NOT_DAEMON:
            self.assertFalse(hr._is_daemon_command(cmd), cmd)
            self.assertEqual(hr.handle_pre_tool_use(_run(cmd)), {}, cmd)

    def test_real_daemons_still_flagged(self):
        for cmd in self.DAEMON:
            self.assertTrue(hr._is_daemon_command(hr._command_text({"CommandLine": cmd})), cmd)
        out = hr.handle_pre_tool_use(_run("cd web && npm run dev"))
        self.assertEqual(out.get("decision"), "ask")
        self.assertTrue(out.get("reason"))
        self.assertNotIn(hr._FLAG_KEY, out)


class NoisyCommandPositionTests(unittest.TestCase):
    NOT_NOISY = (
        "grep -rn pytest .",
        "cat pytest.ini",
        'git commit -m "fix flaky pytest"',
        "cat > t.test.ts <<'EOF'\nimport { it } from 'vitest';\nEOF\necho ok",
        "npx vitest --version",
        "pytest tests/ > /tmp/out.txt 2>&1",
        "npx jest --silent",
        "git log --oneline 5d85a7ab..HEAD",
        "pytest -q tests/",
        "git log -n 10 --oneline",
    )
    NOISY = (
        "pytest tests/",
        "npm test",
        "npm run typecheck && npx vitest run src/a.spec.ts",
        "python3 -m pytest tests",
        "./node_modules/.bin/tsc --noEmit",
        "git log -p -S needle -- src/a.ts",
    )

    def test_mentions_and_compact_runs_not_noisy(self):
        for cmd in self.NOT_NOISY:
            self.assertFalse(hr._is_noisy_command(cmd), cmd)

    def test_unfiltered_runs_still_noisy(self):
        for cmd in self.NOISY:
            self.assertTrue(hr._is_noisy_command(cmd), cmd)
        self.assertEqual(hr.handle_pre_tool_use(_run("pytest tests/")).get("decision"), "ask")


class AskNotSurfacedTwiceTests(unittest.TestCase):
    def test_approved_ask_does_not_requeue_same_warning_and_is_timed(self):
        conv = "conv-ask-once"
        payload = {"conversationId": conv, "toolCall": {"id": "tc-ask-1", "name": "run_command", "args": {"CommandLine": "npm test"}}}
        tl.pop_pending_warnings(conv)
        with mock.patch.object(tl, "record_and_check_tool_streak", return_value=1):
            out = hr.handle_pre_tool_use(payload)
        self.assertEqual(out.get("decision"), "ask")
        with mock.patch.object(hr, "_append_tool_timing") as timing:
            hr.handle_post_tool_use(payload)
        timing.assert_called_once()  # approved ask still produces a tool timing
        self.assertEqual(tl.pop_pending_warnings(conv), [])

    def test_post_tool_use_still_queues_when_pretool_did_not_ask(self):
        conv = "conv-no-pretool"
        tl.pop_pending_warnings(conv)
        payload = {"conversationId": conv, "toolCall": {"id": "tc-post-only", "name": "run_command", "args": {"CommandLine": "npm test"}}}
        hr.handle_post_tool_use(payload)
        msgs = [w["message"] for w in tl.pop_pending_warnings(conv)]
        self.assertTrue(any(m.startswith("Noisy command:") for m in msgs), msgs)

    def test_flag_is_per_category(self):
        payload = {"conversationId": "c", "toolCall": {"id": "tc-cat", "name": "run_command", "args": {"CommandLine": "x"}}}
        hr._mark_pretool_flag(payload, "run_command", "c", "noisy_command")
        self.assertFalse(hr._consume_pretool_flag(payload, "run_command", "c", "daemon_guard"))
        self.assertTrue(hr._consume_pretool_flag(payload, "run_command", "c", "noisy_command"))
        self.assertFalse(hr._consume_pretool_flag(payload, "run_command", "c", "noisy_command"))


class SearchWeb429Tests(unittest.TestCase):
    def test_search_results_mentioning_429_do_not_warn(self):
        body = "Gemini API rate limits: when you exceed quota you get HTTP 429 RESOURCE_EXHAUSTED. " * 20
        with mock.patch.object(hr, "_queue_warning") as q:
            hr.handle_post_tool_use(
                {"conversationId": "c429", "toolCall": {"name": "search_web", "args": {"query": "gemini 429"}}, "toolResponse": body}
            )
        q.assert_not_called()

    def test_real_429_envelopes_warn(self):
        for extra in (
            {"error": "HTTP 429: RESOURCE_EXHAUSTED"},
            {"toolResponse": "Error: HTTP 429 Too Many Requests"},
            {"toolResponse": {"status": 429, "results": []}},
        ):
            with mock.patch.object(hr, "_queue_warning") as q:
                hr.handle_post_tool_use({"conversationId": "c429", "toolCall": {"name": "search_web", "args": {}}, **extra})
            q.assert_called_once()
            self.assertEqual(q.call_args[0][1], "search_web_429")

    def test_search_alerts_survive_mid_turn_filter(self):
        self.assertTrue("Search grounding rate limited (HTTP 429 on search_web)".startswith(hr._CRITICAL_PREFIXES))
        self.assertTrue("Search fan-out: 3 HTTP 429".startswith(hr._CRITICAL_PREFIXES))


class SlicedReadRangeTests(unittest.TestCase):
    def test_wide_range_on_short_file_allowed(self):
        with tempfile.TemporaryDirectory() as td:
            short = Path(td) / "short.js"
            short.write_text("\n".join(f"l{i}" for i in range(150)), encoding="utf-8")
            self.assertIsNone(hr._check_whole_file_read("read_file", {"Path": str(short), "StartLine": 1, "EndLine": 800}))
            big = Path(td) / "big.js"
            big.write_text("\n".join(f"l{i}" for i in range(3000)), encoding="utf-8")
            self.assertIsNotNone(hr._check_whole_file_read("read_file", {"Path": str(big), "StartLine": 1, "EndLine": 800}))
            # Tail slice past EOF that returns <=400 lines is fine.
            self.assertIsNone(hr._check_whole_file_read("read_file", {"Path": str(big), "StartLine": 2801, "EndLine": 3600}))
            # Unknown file keeps the requested-span rule.
            self.assertIsNotNone(hr._check_whole_file_read("read_file", {"Path": "/nonexistent/x", "StartLine": 1, "EndLine": 900}))


class ToolCallExtractionTests(unittest.TestCase):
    def test_camel_case_and_string_args(self):
        name, args = hr._extract_tool_call({"toolName": "run_command", "toolInput": {"CommandLine": "ls"}})
        self.assertEqual((name, args.get("CommandLine")), ("run_command", "ls"))
        name, args = hr._extract_tool_call({"toolCall": {"name": "run_command", "args": json.dumps({"CommandLine": '"npm run dev"'})}})
        self.assertEqual(args.get("CommandLine"), "npm run dev")
        self.assertEqual(hr.handle_pre_tool_use({"toolCall": {"name": "run_command", "args": json.dumps({"CommandLine": "npm run dev"})}}).get("decision"), "ask")


class PreInvocationDedupFailureTests(unittest.TestCase):
    def test_dedup_error_still_emits_popped_warnings(self):
        conv = "conv-dedup-fail"
        tl.pop_pending_warnings(conv)
        tl.queue_pending_warning(conv, "noisy_command", "Noisy command: unfiltered output")
        with mock.patch.object(hr, "_should_suppress_repeated_pre_invocation", side_effect=OSError("ro")), \
                mock.patch.object(hr.tm, "analyze_transcript", return_value={"alerts": []}), \
                mock.patch.object(hr.ps, "should_remind", return_value=False):
            out = hr.handle_pre_invocation({"conversationId": conv, "invocationNum": 1})
        text = json.dumps(out)
        self.assertIn("Noisy command: unfiltered output", text)


class LedgerCacheTtlTests(unittest.TestCase):
    def test_cached_entry_expires(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "ledger.json"
            ledger.write_text(json.dumps({"sub-x": time.time()}), encoding="utf-8")
            self.assertTrue(sl.is_killed_subagent("sub-x", lambda: [], ledger_file=ledger))
            with mock.patch.object(sl.time, "time", return_value=time.time() + sl._LEDGER_TTL_S + 60):
                self.assertFalse(sl.is_killed_subagent("sub-x", lambda: [], ledger_file=ledger))

    def test_read_path_does_not_create_home(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(sl.Path, "home", return_value=Path(td)):
                self.assertFalse(sl.is_killed_subagent("sub-y", lambda: []))
                self.assertFalse((Path(td) / ".gemini").exists())


class FanoutFalsePositiveTests(unittest.TestCase):
    @staticmethod
    def _launch(i, off, extra_calls=()):
        tcs = [{"name": "invoke_subagent", "args": {"Prompt": '"x"'}}, *extra_calls]
        return {"step_index": i, "type": "PLANNER_RESPONSE", "created_at": _iso(off), "tool_calls": tcs}

    @staticmethod
    def _user(i, off):
        return {"step_index": i, "type": "USER_INPUT", "created_at": _iso(off), "content": "<USER_REQUEST>next</USER_REQUEST>"}

    def test_launches_for_separate_user_requests_not_serial(self):
        nodes = [self._launch(8, 0), self._user(16, 500), self._launch(17, 520)]
        self.assertFalse(any(a.startswith("Fan-out:") for a in fd.fanout_alerts(nodes, now=BASE + 900)))
        same_turn = [self._user(1, -10), self._launch(8, 0), self._launch(17, 520)]
        self.assertTrue(any(a.startswith("Fan-out:") for a in fd.fanout_alerts(same_turn, now=BASE + 900)))

    def test_kill_and_relaunch_is_not_serial_fanout(self):
        kill = {"name": "manage_subagents", "args": {"Action": '"kill"', "ConversationIds": '["a"]'}}
        nodes = [self._launch(19, 0), self._launch(49, 200, extra_calls=(kill,))]
        self.assertFalse(any(a.startswith("Fan-out:") for a in fd.fanout_alerts(nodes, now=BASE + 400)))

    def test_finished_straggler_goes_quiet(self):
        def msg(i, off, n):
            return {"step_index": i, "type": "SYSTEM_MESSAGE", "created_at": _iso(off),
                    "content": f"[Message] timestamp=x sender={n:08x}-0000-0000-0000-000000000000 content=done"}
        launch = {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": _iso(0),
                  "tool_calls": [{"name": "invoke_subagent", "args": {}} for _ in range(3)]}
        nodes = [launch, msg(2, 100, 1), msg(3, 130, 2), msg(4, 2000, 3)]
        self.assertTrue(any(a.startswith("Straggler:") for a in fd.fanout_alerts(nodes, now=BASE + 2500)))
        self.assertFalse(any(a.startswith("Straggler:") for a in fd.fanout_alerts(nodes, now=BASE + 2000 + 3600)))

    def test_swarm_n_json_string(self):
        node = {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "swarm", "args": {"action": '"add"', "n": '"3"'}}]}
        self.assertEqual(fd._launches_in(node), (3, 3, 0))


if __name__ == "__main__":
    unittest.main()
