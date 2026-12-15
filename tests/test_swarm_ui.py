"""Static + node-backed checks for the dashboard (ui/viewer.html) and titlebar companion.

- Inline <script> blocks and scripts/titlebar_companion.mjs parse (``node --check``).
- Every literal ``getElementById('x')`` used by the viewer JS has a matching element.
- Transcript-derived fields (titles, tool/model names, paths, ...) interpolated into
  template literals are wrapped in ``esc()`` unless explicitly reviewed below.
- Pure helpers (esc / fmtUsd / fmtIdle / fmtSecs / normalizeMetrics) behave on
  null / NaN / hostile input.

Node-dependent tests are skipped when node is not installed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME for the whole run)

ROOT = Path(__file__).resolve().parents[1]
VIEWER = ROOT / "ui" / "viewer.html"
COMPANION = ROOT / "scripts" / "titlebar_companion.mjs"


def _find_node() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    # HOME is redirected by _isolated_env; look in the real user's ~/.local/bin too.
    try:
        import pwd

        real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError, AttributeError):
        return None
    cand = real_home / ".local" / "bin" / "node"
    return str(cand) if cand.is_file() and os.access(cand, os.X_OK) else None


NODE = _find_node()
HTML = VIEWER.read_text(encoding="utf-8")
SCRIPTS = re.findall(r"<script>(.*?)</script>", HTML, re.S)
MAIN_JS = max(SCRIPTS, key=len) if SCRIPTS else ""


def _extract_function(js: str, name: str) -> str:
    m = re.search(r"\n\s*(?:async\s+)?function " + re.escape(name) + r"\(", js)
    if not m:
        raise AssertionError(f"function {name} not found in viewer JS")
    start = m.start() + 1
    i = js.index("{", m.end())
    depth = 0
    while i < len(js):
        ch = js[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return js[start : i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces in {name}")


# Interpolations of transcript-derived fields that were reviewed as safe because the
# result is later passed through esc(), assigned via textContent, or copied as text.
REVIEWED_UNESCAPED = {
    "String(why.kind || 'spike').replace(/[^a-z0-9_-]/gi, '')",
    "String(roi.repeated_tool)",
    "roi.repeated_tool ? ` (${String(roi.repeated_tool)})` : ''",
    "s.role",
    "s.phase",
    "safeNum(t.turn, 0)",
    "a.name || '?'",
    "a.model || ''",
    "b.label",
    "c.conversation_id.slice(0, 14)",
    "c.conversation_id.slice(0, 8)",
    "m.model || 'unknown'",
    "prev.label",
}
SENSITIVE_FIELD = re.compile(
    r"\.(title|name|model|label|path|conversation_id|tool|advisory|detail|kind|role|phase|repeated_tool|status|reset|date|cause)\b"
)
INTERP = re.compile(r"\$\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}")


class ViewerStaticTests(unittest.TestCase):
    def test_has_inline_scripts(self) -> None:
        self.assertGreaterEqual(len(SCRIPTS), 2)
        self.assertIn("function renderAll", MAIN_JS)

    def test_referenced_ids_exist(self) -> None:
        ids = set(re.findall(r"getElementById\('([^']+)'\)", MAIN_JS))
        # Created at runtime by the JS itself.
        dynamic = {"stripHandoffBtn", "stripCompactBtn", "toggleAlertsBtn"}
        missing = sorted(i for i in ids - dynamic if f'id="{i}"' not in HTML)
        self.assertEqual(missing, [], f"JS references ids missing from the markup: {missing}")
        for required in ("alertsList", "turnsBody", "subagentsBody", "quotaPills", "trendSvg", "convList", "snackbar"):
            self.assertIn(f'id="{required}"', HTML)

    def test_no_duplicate_ids(self) -> None:
        markup = re.sub(r"<script>.*?</script>", "", HTML, flags=re.S)
        ids = re.findall(r'\sid="([^"$]+)"', markup)
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        self.assertEqual(dupes, [])

    def test_transcript_fields_are_escaped(self) -> None:
        offenders = []
        for n, line in enumerate(MAIN_JS.split("\n"), 1):
            if "textContent" in line or line.strip().startswith("//"):
                continue
            for m in INTERP.finditer(line):
                expr = m.group(1).strip()
                if not SENSITIVE_FIELD.search(expr) or expr.startswith("esc("):
                    continue
                if expr in REVIEWED_UNESCAPED:
                    continue
                # Outer map() whose per-item fields are escaped inside.
                if expr.startswith("srvs.map(") and "esc(s.name" in expr:
                    continue
                offenders.append(f"{n}: {expr[:120]}")
        self.assertEqual(offenders, [], "Unescaped transcript-derived interpolations (wrap in esc()):\n" + "\n".join(offenders))

    def test_hidden_attribute_wins(self) -> None:
        self.assertRegex(HTML, r"\[hidden\]\s*\{\s*display:\s*none\s*!important")

    def test_reduced_motion_respected(self) -> None:
        self.assertIn("prefers-reduced-motion: reduce", HTML)
        self.assertNotIn("behavior: 'smooth'", MAIN_JS)

    def test_poll_backoff_present(self) -> None:
        refresh = _extract_function(MAIN_JS, "refresh")
        self.assertIn("nextPollAt", refresh)
        self.assertIn("console.warn", refresh)

    def test_icon_buttons_have_accessible_names(self) -> None:
        for m in re.finditer(r'<button[^>]*class="icon-btn[^"]*"[^>]*>', HTML):
            self.assertIn("aria-label=", m.group(0), m.group(0))


@unittest.skipUnless(NODE, "node not available")
class ViewerNodeTests(unittest.TestCase):
    def _node(self, args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([NODE, *args], input=stdin, capture_output=True, text=True, timeout=60)

    def test_inline_scripts_parse(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for i, src in enumerate(SCRIPTS):
                p = Path(td) / f"s{i}.js"
                p.write_text(src, encoding="utf-8")
                res = self._node(["--check", str(p)])
                self.assertEqual(res.returncode, 0, f"script #{i} failed to parse:\n{res.stderr}")

    def test_companion_parses(self) -> None:
        res = self._node(["--check", str(COMPANION)])
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_companion_inject_script_parses(self) -> None:
        src = COMPANION.read_text(encoding="utf-8")
        self.assertIn("\nvoid main();", src)
        with tempfile.TemporaryDirectory() as td:
            mod = Path(td) / "comp.mjs"
            mod.write_text(src.replace("\nvoid main();", "\nexport { buildInjectScript, PROBE_SCRIPT };"), encoding="utf-8")
            check = Path(td) / "check.mjs"
            check.write_text(
                "import { buildInjectScript, PROBE_SCRIPT } from './comp.mjs';\n"
                "for (const snap of [\n"
                "  { found: true, title: '</script><img src=x onerror=1>', model: 'm`${x}`', totalContextTokens: 1234567,\n"
                "    compactionCeiling: 1048576, contextPct: null, cacheHitPct: null, gapSeconds: null, latestTps: null,\n"
                "    status: 'warn', alerts: ['\\u2028<b>'] },\n"
                "  { found: false, title: '' },\n"
                "]) new Function(buildInjectScript(snap));\n"
                "new Function(PROBE_SCRIPT);\nconsole.log('ok');\n",
                encoding="utf-8",
            )
            res = self._node([str(check)])
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("ok", res.stdout)

    def test_helpers_tolerate_bad_values(self) -> None:
        names = ["safeNum", "esc", "fmtIdle", "fmtSecs", "fmtUsd", "objArr", "isObj", "idStr", "normalizeMetrics"]
        body = "\n".join(_extract_function(MAIN_JS, n) for n in names)
        probe = body + r"""
const out = {
  esc: esc('<img src=x onerror="a">&\''),
  usd: [fmtUsd(null), fmtUsd('abc'), fmtUsd(NaN), fmtUsd(0.005), fmtUsd(0.5), fmtUsd(12.3456), fmtUsd(-2), fmtUsd(12345.6)],
  idle: [fmtIdle(30), fmtIdle(600), fmtIdle(7384), fmtIdle(33078 * 60), fmtIdle(null)],
  secs: [fmtSecs(3.21), fmtSecs(42), fmtSecs(425), fmtSecs(25619), fmtSecs('x')],
  norm: normalizeMetrics({ recent_turns: [null, 1, { turn: 1 }], subagents: 'x', alerts: [null, 'a', 5], degraded: 'oops', conversation_id: { a: 1 }, model: 7 }),
  normBad: normalizeMetrics(null),
};
console.log(JSON.stringify(out));
"""
        res = self._node(["-e", probe])
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(out["esc"], "&lt;img src=x onerror=&quot;a&quot;&gt;&amp;&#39;")
        for v in out["usd"]:
            self.assertNotIn("NaN", v)
        self.assertEqual(out["usd"][1], "$0.0000")
        self.assertEqual(out["usd"][5], "$12.35")
        self.assertTrue(out["usd"][6].startswith("-$"))
        self.assertEqual(out["idle"], ["0m", "10m", "2h 3m", "22d 23h", "0m"])
        self.assertEqual(out["secs"], ["3.2s", "42s", "7m 05s", "7h 06m", "0s"])
        norm = out["norm"]
        self.assertEqual(norm["recent_turns"], [{"turn": 1}])
        self.assertEqual(norm["subagents"], [])
        self.assertEqual(norm["alerts"], ["a", "5"])
        self.assertEqual(norm["degraded"], [])
        self.assertEqual(norm["conversation_id"], "")
        self.assertEqual(norm["model"], "7")
        self.assertEqual(out["normBad"], {"found": False})


if __name__ == "__main__":
    unittest.main()
