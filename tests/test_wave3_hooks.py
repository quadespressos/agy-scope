"""Wave-3 hook_runner regressions: daemon/noisy command position, search_web 429 shape, Windows companion
launch, whole-file-read slices, and the PreToolUse allow contract."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import hook_runner as hr  # noqa: E402
import transcript_metrics as tm  # noqa: E402


class DaemonCommandWordTests(unittest.TestCase):
    FOREGROUND_SERVERS = (
        "python -m uvicorn app:app --reload",
        "python3 -m http.server 8000",
        "cd api && python3 -m uvicorn main:app",
        ".venv/bin/uvicorn main:app",
        "/usr/bin/redis-server",
        "sudo -u www gunicorn app:app",
        "sudo -E -u www-data -- /opt/venv/bin/gunicorn app:app",
        "uv run --with x uvicorn app:app",
        "watchexec -- npm run dev",
        "timeout 3600 npm run dev",
        "timeout 5m npm run dev",
        "timeout -s KILL 600 python -m http.server",
        "npx vite",
        "poetry run flask run",
        "./node_modules/.bin/vite",
        "./node_modules/.bin/next dev",
        "env NODE_ENV=dev npm run dev",
        "nice -n 10 npm run dev",
        "C:\\Python312\\python.exe -m uvicorn app:app",
        "pipenv run gunicorn app:app",
        "npm --prefix web run dev",
        "pnpm --filter web dev",
        "npm run dev &",
    )
    NOT_DAEMONS = (
        'ps aux | grep "next dev"',
        "pip install uvicorn",
        "python -m pip install uvicorn",
        "uv add uvicorn",
        "python3 -m http.server >/dev/null &",
        "python3 -m http.server 8000 >/dev/null 2>&1 &",
        "cat > package.json <<'EOF'\n{\"scripts\": {\"dev\": \"next dev\"}}\nEOF",
        "npx vite build",
        "sudo apt install redis-server",
        "which uvicorn",
        "pkill -f uvicorn",
        "lsof -i :8000 | grep uvicorn",
        "git commit -m 'run uvicorn'",
        "timeout 30 npm run dev",
        "timeout 120s uvicorn app:app",
        "nohup npm run dev > dev.log 2>&1 &",
    )

    def test_foreground_servers_are_flagged(self):
        for cmd in self.FOREGROUND_SERVERS:
            self.assertTrue(hr._is_daemon_command(cmd), cmd)

    def test_mentions_and_bounded_runs_stay_quiet(self):
        for cmd in self.NOT_DAEMONS:
            self.assertFalse(hr._is_daemon_command(cmd), cmd)

    def test_exec_argv_normalizes_command_word(self):
        self.assertEqual(hr._exec_argv("C:\\venv\\Scripts\\pytest.exe -x")[0], "pytest")
        self.assertEqual(hr._exec_argv("sudo -u www -- python3 -u -m uvicorn a:b")[:2], ["uvicorn", "a:b"])
        self.assertEqual(hr._exec_argv("FOO=1 BAR=2 env -u X timeout 10 nice -n 5 vite")[0], "vite")
        self.assertEqual(hr._exec_argv("python -c Q"), ["python", "-c", "Q"])


class NoisyCommandWordTests(unittest.TestCase):
    NOISY = (
        "yarn jest",
        "yarn run jest",
        "pnpm vitest",
        "npm exec jest",
        "python.exe -m pytest",
        "C:\\Users\\me\\AppData\\Local\\Programs\\Python\\python.exe -m pytest",
        "pytest.exe",
        "C:\\venv\\Scripts\\pytest.exe tests",
        "uv run pytest",
        "py -m pytest",
        "timeout 30 pytest tests/",
    )
    QUIET = (
        "grep -rn pytest .",
        "git commit -m 'fix pytest'",
        "pytest --version",
        "pytest > out.txt",
        "pytest -q",
        "pytest.exe -q",
        "python.exe -m pytest > o.txt",
        "npm test --silent",
        "git log --oneline A..B",
        "pip install pytest",
        "yarn add jest",
    )

    def test_noisy_runs_flagged(self):
        for cmd in self.NOISY:
            self.assertTrue(hr._is_noisy_command(cmd), cmd)

    def test_exemptions_kept(self):
        for cmd in self.QUIET:
            self.assertFalse(hr._is_noisy_command(cmd), cmd)


class SearchWeb429ShapeTests(unittest.TestCase):
    def _flag(self, **payload) -> bool:
        return tm.is_rate_limit_error(hr._search_web_error_text(payload))

    def test_long_google_error_json_detected(self):
        body = {
            "error": {
                "code": 429,
                "message": "Quota exceeded for quota metric 'Search grounding requests'.",
                "status": "RESOURCE_EXHAUSTED",
                "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"x": "y" * 80}] * 12}],
            }
        }
        text = json.dumps(body, indent=2)
        self.assertGreater(len(text), 600)
        self.assertTrue(self._flag(toolResponse=text))
        step = "Created At: 2026-12-15T10:00:00Z\nCompleted At: 2026-12-15T10:00:01Z\n"
        step += "Encountered error in step execution: failed to generate content: 429 Too Many Requests, body: " + text
        self.assertTrue(self._flag(output=step))

    def test_long_html_429_page_detected(self):
        page = (
            "<!DOCTYPE html><html lang=en><meta charset=utf-8><title>Error 429 (Too Many Requests)!!1</title>"
            + "<style>" + "body{margin:0}" * 80 + "</style><p><b>429.</b> That's an error.</p></html>"
        )
        self.assertGreater(len(page), 600)
        self.assertTrue(self._flag(toolResponse=page))

    def test_results_quoting_429_not_flagged(self):
        results = (
            'The search for "gemini api HTTP 429 RESOURCE_EXHAUSTED" returned:\n'
            + "1. Handling HTTP 429 RESOURCE_EXHAUSTED errors - retry with exponential backoff. " * 20
        )
        self.assertFalse(self._flag(toolResponse=results))
        self.assertFalse(self._flag(result="Results:\n" + '{"error": {"code": 429}} quoted in a blog post. ' * 20))

    def test_short_error_still_detected(self):
        self.assertTrue(self._flag(toolResponse="Error: HTTP 429 Too Many Requests"))
        self.assertTrue(self._flag(error="429 Too Many Requests"))


class WindowsCompanionLaunchTests(unittest.TestCase):
    # os.name cannot be patched around pathlib, so the platform enters through _is_wsl (whose own native-Windows
    # rule is covered by test_is_wsl_false_on_native_windows).
    def _run_companion(self, state_dir: Path, *, wsl: bool, pid_alive: bool | None = None):
        env = {"AGY_SCOPE_TITLEBAR": "1"}
        if wsl:
            env["WSL_DISTRO_NAME"] = "Ubuntu"
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(hr, "_companion_state_dir", return_value=state_dir), \
                mock.patch.object(hr, "_is_wsl", return_value=wsl), \
                mock.patch("shutil.which", return_value=str(state_dir / "node.exe")), \
                mock.patch.object(hr.os, "kill", side_effect=AssertionError("os.kill must not be used")), \
                mock.patch.object(hr.subprocess, "Popen") as pop:
            if pid_alive is not None:
                with mock.patch("quota_collector.pid_exists", return_value=pid_alive) as pe:
                    hr._ensure_titlebar_companion()
                    return pop, pe
            hr._ensure_titlebar_companion()
            return pop, None

    def test_native_windows_takes_plain_node_branch(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            (sd / "node.exe").write_text("", encoding="utf-8")
            pop, _ = self._run_companion(sd, wsl=False)
            pop.assert_called_once()
            argv = pop.call_args.args[0]
            self.assertEqual(argv[0], "node")
            self.assertNotIn("wsl.localhost", " ".join(argv))
            self.assertNotIn("wsl.localhost", pop.call_args.kwargs["env"]["AGY_COMPANION_DIR"])

    def test_wsl_takes_windows_node_branch(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            (sd / "node.exe").write_text("", encoding="utf-8")
            pop, _ = self._run_companion(sd, wsl=True)
            pop.assert_called_once()
            self.assertTrue(pop.call_args.args[0][0].endswith("node.exe"))

    def test_live_pid_probe_does_not_signal(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            (sd / "agy-scope-titlebar.pid").write_text("4242", encoding="utf-8")
            pop, pe = self._run_companion(sd, wsl=False, pid_alive=True)
            pe.assert_called_once_with(4242)
            pop.assert_not_called()

    def test_is_wsl_false_on_native_windows(self):
        with mock.patch.object(hr.os, "name", "nt"), mock.patch.dict(os.environ, {"WSL_DISTRO_NAME": "Ubuntu"}):
            self.assertFalse(hr._is_wsl())


def _lines_file(p: Path, n: int) -> Path:
    p.write_text("".join(f"line {i} {'x' * 40}\n" for i in range(1, n + 1)), encoding="utf-8")
    return p


class WholeFileReadSliceTests(unittest.TestCase):
    def test_start_line_without_end_line_is_open_ended_slice(self):
        with tempfile.TemporaryDirectory() as td:
            big = _lines_file(Path(td) / "big.py", 1000)
            tail = hr._check_whole_file_read("view_file", {"AbsolutePath": str(big), "StartLine": 700})
            self.assertIsNone(tail)  # 301 lines to EOF
            head = hr._check_whole_file_read("view_file", {"AbsolutePath": str(big), "StartLine": "1"})
            self.assertIsNotNone(head)
            self.assertNotIn("without StartLine/EndLine", head)
            self.assertIn("no EndLine", head)
            self.assertIsNone(hr._check_whole_file_read("view_file", {"AbsolutePath": "/nonexistent/q.py", "StartLine": 1}))

    def test_end_line_only_reads_from_line_one(self):
        with tempfile.TemporaryDirectory() as td:
            big = _lines_file(Path(td) / "big.py", 1000)
            self.assertIsNone(hr._check_whole_file_read("view_file", {"AbsolutePath": str(big), "EndLine": 80}))
            self.assertIsNotNone(hr._check_whole_file_read("view_file", {"AbsolutePath": str(big), "EndLine": 900}))

    def test_byte_offset_applies_to_line_range(self):
        with tempfile.TemporaryDirectory() as td:
            big = _lines_file(Path(td) / "big.py", 1000)
            size = big.stat().st_size
            near_end = {"AbsolutePath": str(big), "StartLine": 1, "EndLine": 800, "ByteOffset": str(size - 100 * 48)}
            self.assertIsNone(hr._check_whole_file_read("view_file", near_end))
            from_start = {"AbsolutePath": str(big), "StartLine": 1, "EndLine": 800, "ByteOffset": "0"}
            self.assertIsNotNone(hr._check_whole_file_read("view_file", from_start))
            open_near_end = {"AbsolutePath": str(big), "StartLine": 1, "ByteOffset": size - 50 * 48}
            self.assertIsNone(hr._check_whole_file_read("view_file", open_near_end))

    def test_messages_match_400_line_cap(self):
        with tempfile.TemporaryDirectory() as td:
            big = _lines_file(Path(td) / "big.py", 1000)
            whole = hr._check_whole_file_read("view_file", {"AbsolutePath": str(big)})
            self.assertIn("<=400 lines", whole)
            self.assertNotIn("<=200 lines", whole)
            self.assertIsNone(hr._check_whole_file_read("view_file", {"AbsolutePath": str(big), "StartLine": 1, "EndLine": 400}))
            self.assertIsNotNone(hr._check_whole_file_read("view_file", {"AbsolutePath": str(big), "StartLine": 1, "EndLine": 401}))


class PreToolUseAllowContractTests(unittest.TestCase):
    def test_docstrings_describe_auto_daemon_allow(self):
        for fn in (hr.handle_pre_tool_use, hr._pre_tool_use_decision):
            doc = fn.__doc__ or ""
            self.assertNotIn("Never returns decision=allow", doc)
            self.assertIn("AUTO_DAEMON", doc)
        self.assertNotIn("never returns decision=allow", hr.__doc__ or "")

    def test_auto_daemon_returns_allow_with_overwrite(self):
        payload = {"toolCall": {"name": "run_command", "args": {"CommandLine": "python -m uvicorn app:app"}}}
        with mock.patch.dict(os.environ, {"AGY_SCOPE_AUTO_DAEMON": "1"}), \
                mock.patch.object(hr, "_record_inflight_tool_start"):
            out = hr._pre_tool_use_decision(payload)
        self.assertEqual(out, {"decision": "allow", "overwrite": {"IsDaemon": True}})


if __name__ == "__main__":
    unittest.main()
