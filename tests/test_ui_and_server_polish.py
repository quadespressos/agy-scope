"""Unit tests for UI 12h SSD formatting, MCP ETag caching, sidecar error detail, and hooks alignment."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import hook_runner as hr  # noqa: E402
import mcp_server as ms  # noqa: E402
import sidecar_server as ss  # noqa: E402


def _extract_update_cache_warmth_js(html: str) -> str:
    m = re.search(
        r"function updateCacheWarmth\(\) \{.*?\n    \}\n",
        html,
        re.DOTALL,
    )
    if not m:
        raise AssertionError("updateCacheWarmth() not found in ui/viewer.html")
    return m.group(0)


class TestUiAndServerPolish(unittest.TestCase):
    def test_viewer_12h_cliff_label_and_cold_state_in_node(self) -> None:
        html = (ROOT / "ui" / "viewer.html").read_text(encoding="utf-8")
        fn_js = _extract_update_cache_warmth_js(html)
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")

        driver = f"""
const elements = {{
  cacheSub: {{ textContent: '' }},
  cacheBadge: {{ textContent: '', className: '' }},
  cacheHit: {{ classList: {{ toggle() {{}}, remove() {{}} }} }},
  cacheTtlFill: {{ style: {{ width: '' }}, className: '' }},
}};
const document = {{
  hidden: false,
  getElementById(id) {{ return elements[id] || null; }},
}};
function setChipLabel(el, text) {{ el.textContent = text; }}
const state = {{ proMode: true, metrics: {{}} }};
{fn_js}
const now = 1700000000;
Date.now = () => now * 1000;

function runCase(metrics, elapsedS) {{
  state.metrics = Object.assign({{
    found: true,
    has_planner_data: true,
    learned_gap_threshold_s: 40,
    steps_since_user_turn: 2,
    cache_hit_pct: 90,
    session_cache_hit_pct: 90,
    zero_cache_streak: 0,
    latest_turn_ts: now - elapsedS,
  }}, metrics);
  updateCacheWarmth();
  return {{
    sub: elements.cacheSub.textContent,
    badge: elements.cacheBadge.textContent,
    fillClass: elements.cacheTtlFill.className,
  }};
}}

console.log(JSON.stringify({{
  cold12h: runCase({{ cache_ttl_cliff_s: 43200, durable_cache_ttl_s: 0 }}, 43500),
  expired12h: runCase({{ cache_ttl_cliff_s: 43200, durable_cache_ttl_s: 0 }}, 44040),
  cold5m: runCase({{ cache_ttl_cliff_s: 300, durable_cache_ttl_s: 0 }}, 350),
  expired5m: runCase({{ cache_ttl_cliff_s: 300, durable_cache_ttl_s: 0 }}, 1140),
  ssdWarm: runCase({{ cache_ttl_cliff_s: 300, durable_cache_ttl_s: 43200 }}, 600),
}}));
"""
        proc = subprocess.run([node, "-e", driver], capture_output=True, text=True, check=True)
        res = json.loads(proc.stdout)

        self.assertIn("12h cliff", res["cold12h"]["sub"])
        self.assertNotIn("720m", res["cold12h"]["sub"])
        self.assertTrue(res["cold12h"]["sub"].startswith("Cold ("))
        self.assertEqual(res["cold12h"]["fillClass"], "ttl-bar-fill cold")

        self.assertIn("12h cache TTL", res["expired12h"]["sub"])
        self.assertTrue(res["expired12h"]["sub"].startswith("Expired ("))
        self.assertEqual(res["expired12h"]["fillClass"], "ttl-bar-fill expired")

        self.assertIn("5m cliff", res["cold5m"]["sub"])
        self.assertEqual(res["cold5m"]["fillClass"], "ttl-bar-fill cold")
        self.assertEqual(res["expired5m"]["fillClass"], "ttl-bar-fill expired")

        self.assertIn("12h SSD", res["ssdWarm"]["sub"])
        self.assertEqual(res["ssdWarm"]["fillClass"], "ttl-bar-fill warm")

    def test_mcp_compute_etag_caches_swarm_members_when_members_json_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conv_dir = Path(tmp) / "conv-123"
            logs_dir = conv_dir / ".system_generated" / "logs"
            swarm_dir = conv_dir / ".system_generated" / "swarm"
            logs_dir.mkdir(parents=True)
            swarm_dir.mkdir(parents=True)
            tpath = logs_dir / "transcript.jsonl"
            tpath.write_text('{"role":"user","text":"hi"}\n', encoding="utf-8")
            members_file = swarm_dir / "members.json"
            members_file.write_text('{"worker-1":{"name":"worker-1"}}', encoding="utf-8")

            with ms._CACHE_LOCK:
                ms._SWARM_MEMBERS_CACHE.clear()
                ms._SUBAGENT_IDS_CACHE.clear()

            with (
                mock.patch.object(ms.tm, "find_transcript_path", return_value=tpath),
                mock.patch.object(
                    ms.tm,
                    "extract_swarm_members_from_transcript",
                    return_value=(1, {"worker-1": {"name": "worker-1"}}),
                ) as mock_extract_members,
                mock.patch.object(ms.tm, "extract_subagent_ids_from_transcript", return_value=[]),
            ):
                etag1 = ms._compute_etag({"transcript_path": str(tpath)})
                etag2 = ms._compute_etag({"transcript_path": str(tpath)})
                self.assertEqual(etag1, etag2)
                self.assertEqual(mock_extract_members.call_count, 1)

                # Changing members.json invalidates the cache key.
                members_file.write_text('{"worker-1":{"name":"worker-1"},"worker-2":{"name":"worker-2"}}', encoding="utf-8")
                os.utime(members_file, ns=(members_file.stat().st_atime_ns, members_file.stat().st_mtime_ns + 1_000_000))
                etag3 = ms._compute_etag({"transcript_path": str(tpath)})
                self.assertNotEqual(etag1, etag3)
                self.assertEqual(mock_extract_members.call_count, 2)

    def test_sidecar_shim_preserves_json_error_detail(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")

        shim = ss._sidecar_shim_script("tok-123", "conv-abc")
        js = re.sub(r"^<script>\n|\n</script>\n$", "", shim)
        driver = f"""
const window = {{
  fetch: async (_url, _opts) => ({{
    ok: false,
    status: 403,
    json: async () => ({{ error: 'tool not allowed: evil' }}),
  }}),
}};
{js}
(async () => {{
  const out = {{}};
  try {{
    await window.__agyScopeSidecarCall('evil', {{}});
  }} catch (e) {{
    out.jsonErr = e.message;
  }}
  window.__AGY_SCOPE_SIDECAR__ = window.__AGY_SCOPE_SIDECAR__;
  // Re-evaluate with non-JSON error body by replacing origFetch via a second shim test.
  console.log(JSON.stringify(out));
}})();
"""
        proc = subprocess.run([node, "-e", driver], capture_output=True, text=True, check=True)
        out = json.loads(proc.stdout)
        self.assertEqual(out["jsonErr"], "HTTP 403: tool not allowed: evil")

        driver_non_json = f"""
const window = {{
  fetch: async (_url, _opts) => ({{
    ok: false,
    status: 502,
    json: async () => {{ throw new SyntaxError('Unexpected token'); }},
  }}),
}};
{js}
(async () => {{
  try {{
    await window.__agyScopeSidecarCall('get_dashboard_data', {{}});
  }} catch (e) {{
    console.log(e.message);
  }}
}})();
"""
        proc2 = subprocess.run([node, "-e", driver_non_json], capture_output=True, text=True, check=True)
        self.assertEqual(proc2.stdout.strip(), "HTTP 502")

    def test_hooks_json_subagent_matchers_align_with_hook_runner(self) -> None:
        cfg = json.loads((ROOT / "hooks.json").read_text(encoding="utf-8"))["agy-scope"]
        pre_matcher = set(cfg["PreToolUse"][0]["matcher"].split("|"))
        post_matcher = set(cfg["PostToolUse"][0]["matcher"].split("|"))

        self.assertEqual(pre_matcher, set(hr.PRE_TOOL_USE_TOOLS))
        self.assertEqual(post_matcher, set(hr.POST_TOOL_USE_TOOLS))
        self.assertIn("invoke_subagent", pre_matcher)
        self.assertNotIn("manage_subagents", pre_matcher)
        self.assertIn("manage_subagents", post_matcher)
        self.assertNotIn("invoke_subagent", post_matcher)


if __name__ == "__main__":
    unittest.main()
