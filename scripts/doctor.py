#!/usr/bin/env python3
"""Self-check diagnostic CLI for AGY Scope (`python3 scripts/doctor.py`)."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import transcript_metrics as tm  # noqa: E402


def _check_node_version() -> tuple[str, str]:
    node = shutil.which("node")
    if not node:
        return "warn", "node not found on PATH (only needed for optional titlebar_companion.mjs; requires Node >= 22)"
    try:
        out = subprocess.check_output([node, "-v"], text=True, timeout=3).strip()
        major = int(out.lstrip("v").split(".", 1)[0])
        if major >= 22:
            return "ok", f"Node {out} ({node})"
        return "warn", f"Node {out} found; optional titlebar_companion.mjs requires Node >= 22 (global WebSocket)"
    except Exception as exc:
        return "warn", f"Could not inspect node version: {exc}"


def run_doctor(workspace: str | None = None) -> dict[str, Any]:
    checks: list[dict[str, str]] = []

    py_ok = sys.version_info >= (3, 10)
    checks.append({
        "name": "python",
        "status": "ok" if py_ok else "fail",
        "detail": f"Python {platform.python_version()} ({sys.executable})"
        + ("" if py_ok else " — Python 3.10+ required"),
    })

    # Config files
    for fname in ("plugin.json", "mcp_config.json", "hooks.json"):
        fpath = PLUGIN_ROOT / fname
        try:
            json.loads(fpath.read_text(encoding="utf-8"))
            checks.append({"name": fname, "status": "ok", "detail": f"Valid JSON ({fpath})"})
        except Exception as exc:
            checks.append({"name": fname, "status": "fail", "detail": f"Invalid or missing {fpath}: {exc}"})

    # UI asset
    ui_path = PLUGIN_ROOT / "ui" / "viewer.html"
    checks.append({
        "name": "ui_viewer",
        "status": "ok" if ui_path.is_file() else "fail",
        "detail": f"{ui_path} ({ui_path.stat().st_size:,} bytes)" if ui_path.is_file() else f"Missing {ui_path}",
    })

    # Antigravity homes & active transcript discovery
    homes = [h for h in tm.candidate_antigravity_homes() if h.is_dir()]
    if homes:
        recent = tm.list_recent_conversations(limit=1)
        freshest = recent[0].get("transcript_path") or recent[0].get("conversation_id") if recent else None
        detail = f"{len(homes)} home(s): {', '.join(str(h) for h in homes[:3])}"
        if freshest:
            detail += f" | latest session: {freshest}"
        checks.append({"name": "antigravity_homes", "status": "ok", "detail": detail})
    else:
        checks.append({
            "name": "antigravity_homes",
            "status": "warn",
            "detail": "No Antigravity data directory found yet. Set ANTIGRAVITY_HOME if using a custom path.",
        })

    # Rule bloat snapshot
    try:
        rb = tm.audit_rule_bloat(workspace)
        est = int(rb.get("est_tokens") or 0)
        budget = int(rb.get("budget_tokens") or 20000)
        status = "warn" if rb.get("exceeds_budget") else "ok"
        checks.append({
            "name": "rule_bloat",
            "status": status,
            "detail": f"~{est:,} tokens across {rb.get('file_count', 0)} always-on rule file(s) (budget {budget:,})",
        })
    except Exception as exc:
        checks.append({"name": "rule_bloat", "status": "warn", "detail": f"Could not audit rules: {exc}"})

    # Optional Node check for titlebar companion
    n_status, n_detail = _check_node_version()
    checks.append({"name": "node_titlebar", "status": n_status, "detail": n_detail})

    has_fail = any(c["status"] == "fail" for c in checks)
    return {
        "ok": not has_fail,
        "platform": platform.platform(),
        "wsl": bool(os.environ.get("WSL_DISTRO_NAME")),
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AGY Scope environment and plugin self-check.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    parser.add_argument("--workspace", default=None, help="Optional workspace path for rule bloat audit")
    args = parser.parse_args(argv)

    report = run_doctor(workspace=args.workspace)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"AGY Scope Doctor — {report['platform']}" + (" (WSL)" if report["wsl"] else ""))
        for c in report["checks"]:
            tag = c["status"].upper().ljust(4)
            print(f"  [{tag}] {c['name']}: {c['detail']}")
        print("\nStatus:", "PASS" if report["ok"] else "FAIL")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
