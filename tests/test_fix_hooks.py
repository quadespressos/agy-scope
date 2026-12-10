"""Regression tests for hook_runner / fanout / pane_state / home_paths / ledger fixes."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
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
import home_paths as hp  # noqa: E402
import hook_runner as hr  # noqa: E402
import pane_state as ps  # noqa: E402
import subagent_ledger as sl  # noqa: E402

HOOK = ROOT / "scripts" / "hook_runner.py"


def _write_jsonl(p: Path, rows: list[dict]) -> None:
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def _big_file(p: Path, lines: int = 400) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(f"line {i}" for i in range(lines)), encoding="utf-8")
    return p


class WholeFileReadGuardTests(unittest.TestCase):
    def test_relative_path_resolves_against_workspace(self):
        with tempfile.TemporaryDirectory() as ws:
            _big_file(Path(ws) / "src" / "big.py")
            (Path(ws) / "src" / "small.py").write_text("a = 1\n", encoding="utf-8")
            self.assertIsNotNone(hr._check_whole_file_read("view_file", {"AbsolutePath": "src/big.py"}, ws))
            self.assertIsNone(hr._check_whole_file_read("view_file", {"AbsolutePath": "src/small.py"}, ws))

    def test_unstatable_paths_allowed(self):
        self.assertIsNone(hr._check_whole_file_read("view_file", {}))
        self.assertIsNone(hr._check_whole_file_read("view_file", {"AbsolutePath": ""}))
        self.assertIsNone(hr._check_whole_file_read("view_file", {"AbsolutePath": "/nonexistent/zz/q.py"}))
        self.assertIsNone(hr._check_whole_file_read("view_file", {"AbsolutePath": "rel/missing.py"}, "/nonexistent"))

    def test_offset_args_are_sliced_reads(self):
        with tempfile.TemporaryDirectory() as ws:
            big = _big_file(Path(ws) / "big.py")
            self.assertIsNotNone(hr._check_whole_file_read("view_file", {"AbsolutePath": str(big)}))
            for extra in ({"ByteOffset": 0}, {"ByteOffset": 4096}, {"Offset": 10}, {"Limit": 50}):
                self.assertIsNone(hr._check_whole_file_read("view_file", {"AbsolutePath": str(big), **extra}), extra)

    def test_pre_tool_use_uses_workspace_and_decoded_path(self):
        with tempfile.TemporaryDirectory() as ws:
            _big_file(Path(ws) / "big.py")
            out = hr.handle_pre_tool_use(
                {"workspacePaths": [ws], "toolCall": {"name": "view_file", "args": {"AbsolutePath": '"big.py"'}}}
            )
            self.assertEqual(out.get("decision"), "deny")
            ok = hr.handle_pre_tool_use(
                {"workspacePaths": [ws], "toolCall": {"name": "view_file", "args": {"AbsolutePath": '"nope.py"'}}}
            )
            self.assertEqual(ok, {})


class ArgDecodingTests(unittest.TestCase):
    def test_extract_tool_call_decodes_each_arg_once(self):
        name, args = hr._extract_tool_call(
            {
                "toolCall": {
                    "name": "manage_subagents",
                    "args": {
                        "Action": '"kill"',
                        "Overwrite": "true",
                        "IsDaemon": '"false"',
                        "Path": '"/home/x/a.py"',
                        "StartLine": "10",
                        "ConversationIds": '["sub-aaaaaa1", "sub-bbbbbb2"]',
                        "CodeContent": "123",
                        "Raw": "plain text",
                        "Nested": '{"a": 1}',
                    },
                }
            }
        )
        self.assertEqual(name, "manage_subagents")
        self.assertEqual(args["Action"], "kill")
        self.assertIs(args["Overwrite"], True)
        self.assertEqual(args["IsDaemon"], "false")
        self.assertFalse(hr._arg_bool(args["IsDaemon"]))
        self.assertEqual(args["Path"], "/home/x/a.py")
        self.assertEqual(args["StartLine"], 10)
        self.assertEqual(args["ConversationIds"], ["sub-aaaaaa1", "sub-bbbbbb2"])
        self.assertEqual(args["CodeContent"], "123")  # free text never coerced to int
        self.assertEqual(args["Raw"], "plain text")
        self.assertEqual(args["Nested"], '{"a": 1}')

    def test_arg_bool(self):
        for v in (True, "true", '"true"', "True", 1, "1"):
            self.assertTrue(hr._arg_bool(v), v)
        for v in (False, "false", '"false"', None, 0, "", "no"):
            self.assertFalse(hr._arg_bool(v), v)

    def test_encoded_manage_subagents_kill_is_recorded(self):
        with mock.patch.object(hr.tm, "record_killed_subagents") as rec:
            hr.handle_post_tool_use(
                {
                    "conversationId": "parent",
                    "toolCall": {
                        "name": "manage_subagents",
                        "args": {"Action": '"kill"', "ConversationIds": '["sub-aaaaaa1"]', "ConversationId": '"sub-cccccc3"'},
                    },
                }
            )
        rec.assert_called_once()
        self.assertEqual(sorted(rec.call_args[0][0]), ["sub-aaaaaa1", "sub-cccccc3"])

    def test_encoded_isdaemon_false_still_guards(self):
        ask = hr.handle_pre_tool_use(
            {"toolCall": {"name": "run_command", "args": {"CommandLine": '"npm run dev"', "IsDaemon": '"false"'}}}
        )
        self.assertEqual(ask.get("decision"), "ask")
        ok = hr.handle_pre_tool_use(
            {"toolCall": {"name": "run_command", "args": {"CommandLine": '"npm run dev"', "IsDaemon": "true"}}}
        )
        self.assertEqual(ok, {})

    def test_encoded_overwrite_write_to_file_denied(self):
        with tempfile.TemporaryDirectory() as td:
            big = _big_file(Path(td) / "big.py", 90)
            out = hr.handle_pre_tool_use(
                {
                    "toolCall": {
                        "name": "write_to_file",
                        "args": {"TargetFile": json.dumps(str(big)), "CodeContent": '"x = 1"', "Overwrite": "true"},
                    }
                }
            )
            self.assertEqual(out.get("decision"), "deny")
            self.assertIn("Diff-Only", out.get("reason", ""))
            no_overwrite = hr.handle_pre_tool_use(
                {
                    "toolCall": {
                        "name": "write_to_file",
                        "args": {"TargetFile": json.dumps(str(big)), "CodeContent": '"x = 1"', "Overwrite": '"false"'},
                    }
                }
            )
            self.assertEqual(no_overwrite, {})


class InflightConcurrencyTests(unittest.TestCase):
    def test_parallel_starts_and_consumes_are_not_lost(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(hr, "_companion_state_dir", return_value=Path(tmp)):
            payloads = [{"toolCall": {"id": f"call-{i}", "name": "run_command"}} for i in range(12)]
            threads = [
                threading.Thread(target=hr._record_inflight_tool_start, args=(p, "run_command", "c")) for p in payloads
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            data = json.loads((Path(tmp) / "inflight_tools.json").read_text(encoding="utf-8"))
            self.assertEqual(len(data), 12)
            results: list = []
            threads = [
                threading.Thread(
                    target=lambda p=p: results.append(hr._consume_inflight_tool_duration(p, "run_command", "c"))
                )
                for p in payloads
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(len([r for r in results if r is not None]), 12)
            lines = (Path(tmp) / "tool_timings.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 12)
            self.assertEqual(json.loads((Path(tmp) / "inflight_tools.json").read_text(encoding="utf-8")), {})

    def test_parallel_pretooluse_processes(self):
        with tempfile.TemporaryDirectory() as home:
            env = _isolated_env.isolated_env(home)
            procs = []
            for i in range(12):
                payload = {"conversationId": "conv-par", "toolCall": {"id": f"p-{i}", "name": "run_command", "args": {"CommandLine": f'"echo {i}"'}}}
                p = subprocess.Popen(
                    [sys.executable, str(HOOK), "PreToolUse"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                )
                p.stdin.write(json.dumps(payload).encode())
                p.stdin.close()
                procs.append(p)
            for p in procs:
                p.wait(timeout=30)
                p.stdout.close()
            data = json.loads((Path(home) / "inflight_tools.json").read_text(encoding="utf-8"))
            self.assertEqual(len(data), 12)

    def test_key_without_id_is_disambiguated(self):
        a = hr._tool_call_key({"toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}}, "run_command", "c")
        b = hr._tool_call_key({"toolCall": {"name": "run_command", "args": {"CommandLine": "pwd"}}}, "run_command", "c")
        self.assertNotEqual(a, b)

    def test_identical_parallel_calls_without_id_fifo(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(hr, "_companion_state_dir", return_value=Path(tmp)):
            p = {"toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}}
            hr._record_inflight_tool_start(p, "run_command", "c")
            hr._record_inflight_tool_start(p, "run_command", "c")
            self.assertIsNotNone(hr._consume_inflight_tool_duration(p, "run_command", "c"))
            self.assertIsNotNone(hr._consume_inflight_tool_duration(p, "run_command", "c"))
            self.assertIsNone(hr._consume_inflight_tool_duration(p, "run_command", "c"))

    def test_unmatched_post_tool_not_recorded(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(hr, "_companion_state_dir", return_value=Path(tmp)):
            hr._record_inflight_tool_start({"toolCall": {"id": "x", "name": "invoke_subagent"}}, "invoke_subagent", "c")
            self.assertFalse((Path(tmp) / "inflight_tools.json").exists())


class AlertPipelineTests(unittest.TestCase):
    def test_dedup_before_cap_lets_overflow_through_next_turn(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(hr, "_companion_state_dir", return_value=Path(tmp)):
            base = [f"Advisory item {chr(97 + i)}: detail" for i in range(9)]
            a1 = list(base)
            overflow: list[str] = []
            self.assertFalse(hr._should_suppress_repeated_pre_invocation("cv", a1, max_alerts=6, overflow_out=overflow))
            shown1 = [a for a in a1 if not a.startswith("(+")]
            self.assertEqual(len(shown1), 6)
            self.assertEqual(len(overflow), 3)
            a2 = list(base)
            self.assertFalse(hr._should_suppress_repeated_pre_invocation("cv", a2, max_alerts=6))
            self.assertEqual(sorted(a2), sorted(overflow))

    def test_non_dict_dedup_entries_do_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(hr, "_companion_state_dir", return_value=Path(tmp)):
            junk = {f"k{i}": ("bad" if i % 2 else 5) for i in range(70)}
            (Path(tmp) / "pre_invocation_dedup.json").write_text(json.dumps(junk), encoding="utf-8")
            alerts = ["Something: x"]
            self.assertFalse(hr._should_suppress_repeated_pre_invocation("cv", alerts))
            data = json.loads((Path(tmp) / "pre_invocation_dedup.json").read_text(encoding="utf-8"))
            self.assertLessEqual(len(data), 64)
            self.assertIn("cv", data)

    def test_capped_pending_warnings_are_requeued(self):
        pending = [("noisy_command", f"Noisy command: variant {chr(97 + i)}") for i in range(9)]
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(hr, "_companion_state_dir", return_value=Path(tmp)), \
                mock.patch.object(hr, "_pop_pending_warning_items", return_value=pending), \
                mock.patch.object(hr.ps, "should_remind", return_value=False), \
                mock.patch.object(hr.ss, "stale_warning", return_value=None), \
                mock.patch.object(hr.tm, "analyze_transcript", return_value={}), \
                mock.patch.object(hr, "_queue_warning") as q:
            out = hr.handle_pre_invocation({"conversationId": "conv-rq"})
        text = out["injectSteps"][0]["systemMessage"]["systemMessage"]
        shown = {m for _, m in pending if m in text}
        requeued = {c.args[2] for c in q.call_args_list}
        self.assertEqual(len(shown), 6)
        self.assertEqual(requeued, {m for _, m in pending} - shown)


BASE = 1_796_300_000.0


def _iso(off):
    return datetime.fromtimestamp(BASE + off, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _launch(i, off, n=1):
    return {"step_index": i, "type": "PLANNER_RESPONSE", "created_at": _iso(off),
            "tool_calls": [{"name": "invoke_subagent", "args": {"Prompt": '"x"'}} for _ in range(n)]}


def _msg(i, off, sender):
    return {"step_index": i, "type": "SYSTEM_MESSAGE", "created_at": _iso(off),
            "content": f"[Message] timestamp=x sender={sender} priority=HIGH content=done"}


def _sid(n):
    return f"{n:08x}-0000-0000-0000-000000000000"


class FanoutWindowTests(unittest.TestCase):
    def test_serial_fanout_ignores_old_launches(self):
        nodes = [_launch(8, 0), _launch(17, 400), _launch(25, 800)]
        self.assertIsNotNone(fd.serial_fanout(fd.extract_events(nodes), now=BASE + 1000))
        self.assertIsNone(fd.serial_fanout(fd.extract_events(nodes), now=BASE + 5 * 86400))

    def test_straggler_subtracts_killed_workers(self):
        nodes = [_launch(1, 0, n=4), _msg(2, 120, _sid(1)), _msg(3, 150, _sid(2)), _msg(4, 180, _sid(3))]
        self.assertIsNotNone(fd.straggler(fd.extract_events(nodes), now=BASE + 1500))
        killed = nodes + [{
            "step_index": 5, "type": "PLANNER_RESPONSE", "created_at": _iso(400),
            "tool_calls": [{"name": "manage_subagents", "args": {"Action": '"kill"', "ConversationIds": '["sub-x"]'}}],
        }]
        out = fd.straggler(fd.extract_events(killed), now=BASE + 1500)
        self.assertFalse(out and "have not reported" in out, out)
        swarm_killed = nodes + [{
            "step_index": 5, "type": "PLANNER_RESPONSE", "created_at": _iso(400),
            "tool_calls": [{"name": "swarm", "args": {"action": '"kill"', "name": '"w4"'}}],
        }]
        out = fd.straggler(fd.extract_events(swarm_killed), now=BASE + 1500)
        self.assertFalse(out and "have not reported" in out, out)

    def test_straggler_age_capped(self):
        nodes = [_launch(1, 0, n=4), _msg(2, 120, _sid(1)), _msg(3, 150, _sid(2)), _msg(4, 180, _sid(3))]
        self.assertIsNone(fd.straggler(fd.extract_events(nodes), now=BASE + 3 * 86400))


class DaemonRegexTests(unittest.TestCase):
    DAEMON = (
        "npm run dev", "pnpm dev", "pnpm run dev", "yarn dev", "bun run dev", "next dev", "npx next dev -p 3001",
        "vite", "npx vite --port 3000", "vite dev", "vite preview", "cd web && vite", "python -m http.server 8000",
        "python3 -m http.server", "tail -f app.log", "tail -F app.log", "uvicorn app:app --reload", "flask run",
        "docker compose up", "jest --watch", "nodemon server.js",
    )
    ONE_SHOT = (
        "vite build", "npx vite build --mode production", "vite optimize", "vitest run", "cat vite.config.ts",
        "npm install vite", "go run ./cmd/migrate", "go run main.go", "npm run build", "pytest -q", "tail -n 50 app.log",
        "docker compose up -d", "ls",
    )

    def test_daemon_commands(self):
        for cmd in self.DAEMON:
            self.assertIsNotNone(hr._DAEMON_CMD_RE.search(cmd), cmd)

    def test_one_shot_commands(self):
        for cmd in self.ONE_SHOT:
            self.assertIsNone(hr._DAEMON_CMD_RE.search(cmd), cmd)


class PaneStateTests(unittest.TestCase):
    def test_non_dict_values_and_prune(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "pane.json"
            d = {f"c{i}": {"opened": False, "reminders": 0, "ts": float(i)} for i in range(250)}
            d["bad1"] = "x"
            d["bad2"] = 3
            d["bad3"] = {"ts": "not-a-number"}
            p.write_text(json.dumps(d), encoding="utf-8")
            self.assertTrue(ps.should_remind("new-conv", path=p))
            out = json.loads(p.read_text(encoding="utf-8"))
            self.assertLessEqual(len(out), ps.KEEP_MAX)
            self.assertIn("new-conv", out)
            self.assertNotIn("bad1", out)
            self.assertNotIn("c0", out)
            ps.mark_opened("c249", path=p)
            self.assertFalse(ps.should_remind("c249", path=p))


class HooksJsonSyncTests(unittest.TestCase):
    def _matcher(self, event: str) -> set[str]:
        data = json.loads((ROOT / "hooks.json").read_text(encoding="utf-8"))
        return set(data["agy-scope"][event][0]["matcher"].split("|"))

    def test_pre_tool_use_matcher_matches_handler(self):
        self.assertEqual(self._matcher("PreToolUse"), set(hr.PRE_TOOL_USE_TOOLS))

    def test_post_tool_use_matcher_matches_handler(self):
        self.assertEqual(self._matcher("PostToolUse"), set(hr.POST_TOOL_USE_TOOLS))


class HomePathsTests(unittest.TestCase):
    def setUp(self):
        hp._homes_cache = None

    def tearDown(self):
        hp._homes_cache = None

    def test_antigravity_home_is_authoritative(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            homes = hp.candidate_antigravity_homes()
        self.assertTrue(all(str(h).startswith(td) for h in homes), homes)
        self.assertEqual(homes[0], Path(td))

    def test_no_wsl_discovery_flag(self):
        env = {k: v for k, v in os.environ.items() if k != "ANTIGRAVITY_HOME"}
        env[hp.NO_WSL_DISCOVERY_ENV] = "1"
        with mock.patch.dict(os.environ, env, clear=True):
            homes = hp.candidate_antigravity_homes()
        self.assertFalse(any(str(h).startswith("/mnt/c") for h in homes), homes)
        self.assertEqual(hp.NO_WSL_DISCOVERY_ENV, "AGY_SCOPE_NO_WSL_DISCOVERY")


class LedgerTests(unittest.TestCase):
    def test_record_retries_failed_atomic_write(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "ledger.json"
            calls = []

            def flaky(path, payload, prefix=""):
                calls.append(1)
                if len(calls) < 3:
                    return False
                path.write_text(json.dumps(payload), encoding="utf-8")
                return True

            sl.record_killed_subagents(["sub-1"], lambda: [Path(td)], flaky, ledger_file=target)
            self.assertEqual(len(calls), 3)
            self.assertTrue(sl.is_killed_subagent("sub-1", lambda: [Path(td)], ledger_file=target))

    def test_file_lock_excludes(self):
        with tempfile.TemporaryDirectory() as td:
            lock = Path(td) / "x.lock"
            with sl.file_lock(lock) as got:
                self.assertTrue(got)
                with sl.file_lock(lock, timeout_s=0.1) as got2:
                    self.assertFalse(got2)
            with sl.file_lock(lock, timeout_s=0.1) as got3:
                self.assertTrue(got3)


class CompanionStateDirTests(unittest.TestCase):
    def test_existing_home_not_chmodded(self):
        with tempfile.TemporaryDirectory() as td:
            os.chmod(td, 0o755)
            hp._homes_cache = None
            with mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
                self.assertEqual(hr._companion_state_dir(), Path(td))
            self.assertEqual(stat.S_IMODE(os.stat(td).st_mode), 0o755)
            hp._homes_cache = None


class WatchdogTests(unittest.TestCase):
    def _run_hung(self, event: str) -> str:
        p = subprocess.Popen(
            [sys.executable, str(HOOK), event],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=_isolated_env.isolated_env(),
        )
        try:
            p.wait(timeout=10)
            return p.stdout.read().decode().strip()
        finally:
            p.stdin.close()
            p.stdout.close()
            if p.poll() is None:
                p.kill()

    def test_all_events_time_out_with_fallback(self):
        t0 = time.time()
        self.assertEqual(self._run_hung("PostToolUse"), "{}")
        self.assertLess(time.time() - t0, 8)
        self.assertEqual(json.loads(self._run_hung("Stop")), {"decision": "allow"})
        self.assertEqual(self._run_hung("PreToolUse"), "")


class LoopGuardTests(unittest.TestCase):
    def _payload(self, tp: Path) -> dict:
        return {"conversationId": "loop-conv", "transcriptPath": str(tp),
                "toolCall": {"name": "run_command", "args": {"CommandLine": '"ls"'}}}

    def _planner(self, name: str) -> dict:
        return {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": name, "args": {}}]}

    def test_intervening_unmatched_tool_breaks_streak(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(hr.tl, "record_and_check_tool_streak", return_value=4):
            tp = Path(td) / "transcript.jsonl"
            _write_jsonl(tp, [self._planner(n) for n in ("run_command", "grep_search", "run_command", "grep_search", "run_command")])
            self.assertNotEqual(hr.handle_pre_tool_use(self._payload(tp)).get("decision"), "deny")

    def test_true_consecutive_loop_denied(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(hr.tl, "record_and_check_tool_streak", return_value=4):
            tp = Path(td) / "transcript.jsonl"
            _write_jsonl(tp, [self._planner("grep_search")] + [self._planner("run_command") for _ in range(4)])
            out = hr.handle_pre_tool_use(self._payload(tp))
            self.assertEqual(out.get("decision"), "deny")
            self.assertIn("Identical tool call", out.get("reason", ""))


class SelfProtectTests(unittest.TestCase):
    def test_only_plugin_own_files(self):
        self.assertTrue(hr._is_self_protected_edit("edit_file", {"Path": str(ROOT / "hooks.json")}))
        self.assertTrue(hr._is_self_protected_edit("edit_file", {"Path": str(ROOT / "scripts" / "hook_runner.py")}))
        self.assertFalse(hr._is_self_protected_edit("edit_file", {"Path": "/tmp/other/project/hooks.json"}))
        self.assertFalse(hr._is_self_protected_edit("edit_file", {"Path": "hooks.json"}))

    def test_killed_subagent_still_denied_on_self_protected_edit(self):
        payload = {"conversationId": "dead", "toolCall": {"name": "edit_file", "args": {"Path": str(ROOT / "hooks.json")}}}
        out = io.StringIO()
        with mock.patch.object(hr.tm, "is_killed_subagent", return_value=True), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                mock.patch.object(sys, "stdout", out):
            hr._EMITTED[0] = False
            hr._run_pre_tool_use()
            hr._EMITTED[0] = False
        self.assertEqual(json.loads(out.getvalue())["decision"], "deny")


class SubagentIdExtractionTests(unittest.TestCase):
    def test_narrowed_scan_still_finds_ids(self):
        nodes = [
            {"type": "PLANNER_RESPONSE", "thinking": "x" * 10000, "tool_calls": [{"name": "view_file", "args": {}}]},
            {"type": "TOOL_RESULT", "tool_name": "invoke_subagent", "content": '{"conversationId": "sub-found-1"}'},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "manage_subagents", "args": {"x": '{"conversationId": "sub-found-2"}'}}]},
            {"type": "TOOL_RESULT", "tool_name": "view_file", "content": '{"conversationId": "not-a-sub"}'},
        ]
        ids = hr._extract_subagent_ids_from_nodes(nodes, conversation_id="parent")
        self.assertEqual(sorted(ids), ["sub-found-1", "sub-found-2"])

    def test_env_names(self):
        self.assertEqual(hr._NO_BACKGROUND_REFRESH_ENV, "AGY_SCOPE_NO_BACKGROUND_REFRESH")


if __name__ == "__main__":
    unittest.main()
