"""Regression tests for transcript_metrics fixes found by sweeping real Antigravity transcripts.

Covers: errored/blocked PLANNER_RESPONSE attempts (no usage) zeroing live context, subagents listing their
own parent as a child, JSON-quoted tool-call arguments, raw U+0085 inside JSONL records, and Python 3.10
fromisoformat fraction lengths in parse_timestamp.
"""

import json
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import transcript_metrics as tm  # noqa: E402

T0 = datetime(2026, 12, 8, 3, 40, 0, tzinfo=timezone.utc)
PARENT = "b774ad79-fa5e-4363-a478-003cc05aea2d"
CHILD = "00195858-a53d-41cc-b941-437828ba4e6e"


def _ts(seconds: int) -> str:
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _user(step: int, text: str = "do the thing") -> dict:
    return {
        "step_index": step,
        "source": "USER_EXPLICIT",
        "type": "USER_INPUT",
        "status": "DONE",
        "created_at": _ts(step),
        "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>",
    }


def _planner(step: int, inp: int, cached: int, out: int = 200, tool_calls=None) -> dict:
    node = {
        "step_index": step,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "created_at": _ts(step),
        "model": "gemini-4-hydrogen-medium",
        "input_tokens": inp,
        "cache_read_tokens": cached,
        "output_tokens": out,
    }
    if tool_calls is not None:
        node["tool_calls"] = tool_calls
    return node


def _blocked(step: int) -> dict:
    # Verbatim shape from a real transcript: a safety-filter-blocked attempt carries no usage fields.
    return {
        "step_index": step,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "ERROR",
        "error": "response was blocked by content safety filters: The prompt could not be submitted.",
        "created_at": _ts(step),
        "model": "gemini-4-hydrogen-medium",
    }


def _write_jsonl(path: Path, nodes: list, *, ensure_ascii: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(n, ensure_ascii=ensure_ascii) + "\n" for n in nodes), encoding="utf-8")
    return path


def _brain_transcript(brain: Path, conv_id: str) -> Path:
    return brain / conv_id / ".system_generated" / "logs" / "transcript.jsonl"


class _TmpDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class BlockedPlannerAttempts(_TmpDirCase):
    """Real session c6e48c1b: 9 billed turns then 20 blocked retries reported 0 context and 29 turns."""

    def _transcript(self) -> Path:
        nodes = [
            _user(0),
            _planner(5, 25126, 0),
            _planner(8, 2732, 23077),
            _planner(12, 2228, 25800),
            _user(30, "try again"),
        ]
        step = 31
        for _ in range(6):
            nodes.append(_blocked(step))
            nodes.append(
                {"step_index": step + 1, "source": "SYSTEM", "type": "ERROR_MESSAGE", "status": "DONE",
                 "created_at": _ts(step + 1), "error": "A response attempt was blocked by content safety filters"}
            )
            step += 2
        return _write_jsonl(self.root / "conv" / "transcript.jsonl", nodes)

    def test_is_unbilled_planner_node(self) -> None:
        self.assertTrue(tm._is_unbilled_planner_node(_blocked(1)))
        self.assertFalse(tm._is_unbilled_planner_node(_planner(1, 10, 0)))
        errored_with_usage = {**_planner(1, 10, 0), "status": "ERROR", "error": "late failure"}
        self.assertFalse(tm._is_unbilled_planner_node(errored_with_usage))
        self.assertFalse(tm._is_unbilled_planner_node({"type": "PLANNER_RESPONSE", "status": "DONE"}))

    def test_analyze_keeps_last_billed_context(self) -> None:
        path = self._transcript()
        res = tm.analyze_transcript(transcript_path=path, include_subagents=False, include_quota=False)
        self.assertTrue(res["has_planner_data"])
        self.assertEqual(res["total_context_tokens"], 2228 + 25800)
        self.assertEqual(res["turn_count"], 3)
        self.assertEqual(res["blocked_planner_attempts"], 6)
        self.assertEqual(res["steps_since_user_turn"], 0)
        self.assertGreater(res["cache_hit_pct"], 90)
        self.assertFalse(any("Context spike" in str(a) for a in res.get("alerts") or []))
        self.assertTrue(all(t["total_context_tokens"] > 0 for t in res["recent_turns"]))

    def test_fast_path_and_incremental_totals_skip_blocked(self) -> None:
        path = self._transcript()
        summary = tm.get_latest_context_summary(transcript_path=path)
        self.assertEqual(summary["total_context_tokens"], 2228 + 25800)
        totals, _ = tm._scan_transcript_totals_range(path)
        self.assertEqual(totals["turn_count"], 3)

    def test_blocked_attempt_followed_by_real_turn_is_not_a_spike(self) -> None:
        nodes = [_user(0), _planner(1, 2000, 60000), _blocked(2), _planner(3, 1500, 61000)]
        path = _write_jsonl(self.root / "c2" / "transcript.jsonl", nodes)
        res = tm.analyze_transcript(transcript_path=path, include_subagents=False, include_quota=False)
        self.assertEqual(res["latest_turn_delta_tokens"], (1500 + 61000) - (2000 + 60000))
        self.assertFalse(any("Context spike" in str(a) for a in res.get("alerts") or []))


class SubagentParentNotChild(_TmpDirCase):
    """A child receives "[Message] sender=<parent>"; it used to list its parent as its own subagent."""

    def _tree(self) -> tuple[Path, Path]:
        brain = self.root / "brain"
        parent_path = _write_jsonl(
            _brain_transcript(brain, PARENT),
            [
                _user(0),
                _planner(1, 3000, 0, tool_calls=[{"name": "invoke_subagent", "args": {"Role": '"Forum Analyst"', "TypeName": '"self"'}}]),
                {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE", "created_at": _ts(2),
                 "content": f'Created the following subagent:\n{{\n  "conversationId":  "{CHILD}"\n}}'},
                {"step_index": 3, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "status": "DONE", "created_at": _ts(3),
                 "content": f"<SYSTEM_MESSAGE>\n[Message] timestamp={_ts(3)} sender={CHILD} priority=HIGH content=done\n</SYSTEM_MESSAGE>"},
            ],
        )
        spawn = brain / PARENT / ".system_generated" / "subagents" / f"{CHILD}.json"
        spawn.parent.mkdir(parents=True, exist_ok=True)
        spawn.write_text(json.dumps({"conversationId": CHILD, "state": "SUBAGENT_STATE_ALIVE"}), encoding="utf-8")
        child_path = _write_jsonl(
            _brain_transcript(brain, CHILD),
            [
                {"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "status": "DONE", "created_at": _ts(4),
                 "content": f'<agy-scope>call open_agy_scope {{"conversation_id": "{CHILD}"}}</agy-scope>'},
                _planner(5, 4000, 0),
                {"step_index": 6, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "status": "DONE", "created_at": _ts(6),
                 "content": f"<SYSTEM_MESSAGE>\n[Message] timestamp={_ts(6)} sender={PARENT} priority=HIGH content=check X\n</SYSTEM_MESSAGE>"},
            ],
        )
        return parent_path, child_path

    def test_child_does_not_list_parent(self) -> None:
        parent_path, child_path = self._tree()
        self.assertEqual(tm.extract_subagent_ids_from_transcript(transcript_path=child_path, conversation_id=CHILD), [])
        # conversation_id omitted: the self id comes from the brain path and is never listed either.
        self.assertEqual(tm.extract_subagent_ids_from_transcript(transcript_path=child_path), [])
        self.assertEqual(tm.extract_subagent_ids_from_transcript(transcript_path=parent_path, conversation_id=PARENT), [CHILD])

    def test_unknown_sender_without_spawn_record_is_still_listed(self) -> None:
        _, child_path = self._tree()
        (self.root / "brain" / PARENT / ".system_generated" / "subagents" / f"{CHILD}.json").unlink()
        self.assertEqual(tm.extract_subagent_ids_from_transcript(transcript_path=child_path, conversation_id=CHILD), [PARENT])

    def test_roles_are_unquoted(self) -> None:
        parent_path, _ = self._tree()
        roles = tm.extract_subagent_roles_from_transcript(transcript_path=parent_path, conversation_id=PARENT)
        self.assertEqual(roles[CHILD], {"role": "Forum Analyst", "type_name": "self"})


class QuotedToolArgs(_TmpDirCase):
    """Antigravity stores every string tool arg JSON-encoded, e.g. "Path": "\\"/a/b.py\\""."""

    def test_tool_arg_str(self) -> None:
        self.assertEqual(tm._tool_arg_str('"/home/dev/a.py"'), "/home/dev/a.py")
        self.assertEqual(tm._tool_arg_str('"C:\\\\Users\\\\me\\\\a.py"'), "C:\\Users\\me\\a.py")
        self.assertEqual(tm._tool_arg_str(" /plain/path "), "/plain/path")
        self.assertEqual(tm._tool_arg_str('"unterminated \\'), '"unterminated \\')
        self.assertEqual(tm._tool_arg_str(None), "")
        self.assertEqual(tm._tool_arg_str(12), "12")

    def test_handoff_files_unquoted_and_deduped(self) -> None:
        nodes = [
            _user(0, "refactor the parser"),
            _planner(1, 3000, 0, tool_calls=[{"name": "edit_file", "args": {"Path": '"/repo/src/parser.py"'}}]),
            _planner(2, 3000, 2000, tool_calls=[{"name": "write_file", "args": {"Path": "/repo/src/parser.py"}}]),
            _planner(3, 3000, 4000, tool_calls=[{"name": "replace_file_content", "args": {"TargetFile": '"/repo/README.md"'}}]),
        ]
        path = _write_jsonl(self.root / "h" / "transcript.jsonl", nodes)
        ctx = tm.extract_handoff_context(transcript_path=path)
        self.assertEqual(ctx["goal_summary"], "refactor the parser")
        self.assertEqual(ctx["files_touched"], ["/repo/README.md", "/repo/src/parser.py"])
        self.assertFalse(any('"' in f for f in ctx["files_touched"]))

    def test_quoted_kill_all_resets_collision_window(self) -> None:
        invoke = {"name": "invoke_subagent", "args": {"Role": '"Worker"', "TypeName": '"self"', "Workspace": '"inherit"'}}
        nodes = [
            _user(0),
            _planner(1, 3000, 0, tool_calls=[invoke, invoke, invoke]),
            _planner(2, 3000, 2000, tool_calls=[{"name": "manage_subagents", "args": {"Action": '"kill_all"'}}]),
        ]
        path = _write_jsonl(self.root / "k" / "transcript.jsonl", nodes)
        scan = tm._scan_recent_nodes(max_nodes=120, path=path)
        self.assertEqual(scan.invoke_subagent_in_window, 0)

    def test_quoted_workspace_share_is_not_a_collision(self) -> None:
        invoke = {"name": "invoke_subagent", "args": {"TypeName": '"self"', "Workspace": '"share"'}}
        path = _write_jsonl(self.root / "w" / "transcript.jsonl", [_user(0), _planner(1, 3000, 0, tool_calls=[invoke, invoke])])
        self.assertEqual(tm._scan_recent_nodes(max_nodes=120, path=path).invoke_subagent_in_window, 0)


class RawLineSeparatorsInRecords(_TmpDirCase):
    """Real transcripts contain raw U+0085 (NEL) inside JSON strings; str.splitlines() cuts records there."""

    def test_last_user_step_ts_with_nel_in_user_record(self) -> None:
        nodes = [_user(0), _planner(1, 3000, 0), _user(50, "pasted\u0085text"), _planner(51, 3000, 2000)]
        path = _write_jsonl(self.root / "n" / "transcript.jsonl", nodes, ensure_ascii=False)
        self.assertIn("\u0085", path.read_text(encoding="utf-8"))
        self.assertEqual(tm.last_user_step_ts(path), tm.parse_timestamp(_ts(50)))

    def test_is_subagent_session_with_nel_in_first_user_record(self) -> None:
        nodes = [_user(0, "line one\u0085line two"), _planner(1, 3000, 0)]
        path = _write_jsonl(self.root / "s" / "transcript.jsonl", nodes, ensure_ascii=False)
        self.assertFalse(tm.is_subagent_session(transcript_path=path))


class ParseTimestampFractions(unittest.TestCase):
    """Python 3.10 fromisoformat accepts only 3- or 6-digit fractions; inputs are normalized to 6."""

    def test_fraction_lengths(self) -> None:
        base = datetime(2026, 12, 15, 5, 39, 33, tzinfo=timezone.utc).timestamp()
        cases = {
            "2026-12-15T05:39:33.355633031Z": base + 0.355633,
            "2026-12-15T05:39:33.1234567Z": base + 0.123456,
            "2026-12-15T05:39:33.12Z": base + 0.12,
            "2026-12-15T05:39:33.1Z": base + 0.1,
            "2026-12-15T05:39:33.12345+00:00": base + 0.12345,
            "2026-12-15T05:39:33.1234567": base + 0.123456,
            "2026-12-15T10:39:33.12+05:00": base + 0.12,
            "2026-12-15T05:39:33Z": base,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertAlmostEqual(tm.parse_timestamp(text), expected, places=5)

    def test_normalized_string_is_py310_compatible(self) -> None:
        # Exactly what parse_timestamp hands to fromisoformat must use a 6-digit fraction.
        for text, want in (("05:39:33.355633031+00:00", "05:39:33.355633+00:00"), ("05:39:33.12", "05:39:33.120000")):
            self.assertEqual(tm._normalize_iso_fraction(text), want)

    def test_non_timestamps_unchanged(self) -> None:
        self.assertIsNone(tm.parse_timestamp("not a date"))
        self.assertIsNone(tm.parse_timestamp(""))
        self.assertEqual(tm.parse_timestamp(1797313173), 1797313173.0)
        self.assertEqual(tm.parse_timestamp("1797313173000"), 1797313173.0)


class ContextWindowReconciliation(_TmpDirCase):
    """Real session 8557b696: claude-sonnet-5-5 sent 744K-token prompts against a 200K table entry."""

    def test_reconcile_helper(self) -> None:
        self.assertEqual(tm._reconcile_context_window(200_000, 200_000, 150_000), (200_000, 200_000, False))
        self.assertEqual(tm._reconcile_context_window(200_000, 200_000, 744_014), (1_048_576, 1_048_576, True))
        self.assertEqual(tm._reconcile_context_window(200_000, 200_000, 1_500_000), (1_500_000, 1_500_000, True))

    def test_env_ceiling_override_is_respected(self) -> None:
        with unittest.mock.patch.dict("os.environ", {"AGY_COMPACTION_CEILING": "300000"}):
            self.assertEqual(tm._reconcile_context_window(300_000, 200_000, 744_014), (300_000, 1_048_576, True))

    def test_analyze_and_fast_path_never_report_context_above_window(self) -> None:
        nodes = [_user(0), _planner(1, 1805, 736088), _planner(2, 940, 743074)]
        for n in nodes[1:]:
            n["model"] = "claude-sonnet-5-5-medium"
        path = _write_jsonl(self.root / "big" / "transcript.jsonl", nodes)
        res = tm.analyze_transcript(transcript_path=path, include_subagents=False, include_quota=False)
        self.assertEqual(res["total_context_tokens"], 744_014)
        self.assertTrue(res["context_window_inferred"])
        self.assertGreaterEqual(res["native_context_limit"], res["total_context_tokens"])
        self.assertGreaterEqual(res["compaction_ceiling"], res["total_context_tokens"])
        self.assertGreater(res["headroom_tokens"], 0)
        # Real Sonnet 5.5 sessions run healthily at 744K: the silent-bloat guard follows the reconciled window.
        self.assertFalse(any("CRITICAL SILENT BLOAT" in str(x) for x in res["alerts"]))
        fast = tm.get_latest_context_summary(transcript_path=path)
        self.assertGreaterEqual(fast["compaction_ceiling"], fast["total_context_tokens"])

    def test_small_claude_session_keeps_table_window(self) -> None:
        node = _planner(1, 2000, 50000)
        node["model"] = "claude-sonnet-5-5-medium"
        path = _write_jsonl(self.root / "small" / "transcript.jsonl", [_user(0), node])
        res = tm.analyze_transcript(transcript_path=path, include_subagents=False, include_quota=False)
        self.assertFalse(res["context_window_inferred"])
        self.assertEqual(res["native_context_limit"], tm._compaction_ceiling_for_model("claude-sonnet-5-5-medium")[1])


class KilledLedgerReadPath(_TmpDirCase):
    """is_killed_subagent is a read: resolving the ledger must never create directories."""

    def test_lookup_does_not_create_home(self) -> None:
        missing = self.root / "no-home-here"
        with unittest.mock.patch.object(tm, "candidate_antigravity_homes", lambda: [missing]), \
                unittest.mock.patch.object(tm.Path, "home", lambda: missing):
            self.assertFalse(tm.is_killed_subagent("sub-1"))
            tm._ledger_path()
        self.assertFalse(missing.exists())

    def test_record_then_lookup_roundtrip(self) -> None:
        ledger = self.root / "fresh" / "dir" / "ledger.json"
        tm.record_killed_subagents(["sub-dead"], ledger_file=ledger)
        self.assertTrue(tm.is_killed_subagent("sub-dead", ledger_file=ledger))
        self.assertFalse(tm.is_killed_subagent("sub-alive", ledger_file=ledger))


if __name__ == "__main__":
    unittest.main()
