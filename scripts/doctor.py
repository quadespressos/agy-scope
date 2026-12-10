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


def _check_hooks_health(plugin_root: Path | None = None) -> tuple[str, str]:
    root = plugin_root or Path(__file__).resolve().parent.parent
    hooks_path = root / "hooks.json"
    if not hooks_path.is_file():
        return "fail", f"Missing {hooks_path}"
    try:
        data = json.loads(hooks_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return "fail", f"Invalid hooks.json: {exc}"
    valid_events = {"SessionStart", "PreInvocation", "PostInvocation", "PreToolUse", "PostToolUse", "Stop"}
    if not isinstance(data, dict) or not data:
        return "fail", "hooks.json must be a non-empty object"
    hook_count = 0
    for ns, events in data.items():
        if not isinstance(events, dict):
            return "fail", f"hooks.json[{ns!r}] must be an object"
        for ev, entries in events.items():
            if ev not in valid_events:
                return "warn", f"Unknown hook event {ev!r} in hooks.json"
            if not isinstance(entries, list) or not entries:
                return "fail", f"hooks.json[{ns!r}][{ev!r}] must be a non-empty list"
            for item in entries:
                if isinstance(item, dict) and "hooks" in item:
                    sub_hooks = item.get("hooks")
                    if not isinstance(sub_hooks, list):
                        return "fail", f"hooks.json[{ns!r}][{ev!r}].hooks must be a list"
                else:
                    sub_hooks = [item]
                for h in sub_hooks:
                    if not isinstance(h, dict) or not h.get("command"):
                        return "fail", f"Missing command in {ev} hook entry"
                    hook_count += 1
    runner = root / "scripts" / "hook_runner.py"
    if not runner.is_file():
        return "fail", f"Missing hook runner script: {runner}"
    return "ok", f"hooks.json valid ({hook_count} hook entries across {len(data)} namespace)"


def _check_python_launcher() -> tuple[str, str]:
    """hooks.json / mcp_config.json / sidecar.json launch `python3`; Windows installs often only ship `python`/`py`."""
    names = ("python3", "python", "py") if os.name == "nt" else ("python3",)
    found = {n: shutil.which(n) for n in names}
    if found.get("python3"):
        return "ok", f"python3 on PATH ({found['python3']})"
    alt = [f"{n} ({p})" for n, p in found.items() if p]
    if alt:
        return "warn", (
            "python3 not on PATH but plugin configs launch `python3`; found " + ", ".join(alt)
            + ". Add a python3 alias/shim or edit the configs' command."
        )
    return "fail", "python3 not found on PATH; hooks, MCP server and sidecar launch `python3`."


def run_doctor(workspace: str | None = None) -> dict[str, Any]:
    checks: list[dict[str, str]] = []

    py_ok = sys.version_info >= (3, 10)
    checks.append({
        "name": "python",
        "status": "ok" if py_ok else "fail",
        "detail": f"Python {platform.python_version()} ({sys.executable})"
        + ("" if py_ok else " — Python 3.10+ required"),
    })
    launcher_status, launcher_detail = _check_python_launcher()
    checks.append({"name": "python_launcher", "status": launcher_status, "detail": launcher_detail})

    # Config files
    for fname in (
        "plugin.json",
        "mcp_config.json",
        "hooks.json",
        "gemini-extension.json",
        "sidecars/monitor/sidecar.json",
    ):
        fpath = PLUGIN_ROOT / fname
        try:
            json.loads(fpath.read_text(encoding="utf-8"))
            checks.append({"name": fname, "status": "ok", "detail": f"Valid JSON ({fpath})"})
        except Exception as exc:
            checks.append({"name": fname, "status": "fail", "detail": f"Invalid or missing {fpath}: {exc}"})

    # UI asset
    ui_path = PLUGIN_ROOT / "ui" / "viewer.html"
    try:
        ui_stat = ui_path.stat() if ui_path.is_file() else None
    except OSError:
        ui_stat = None
    checks.append({
        "name": "ui_viewer",
        "status": "ok" if ui_stat is not None else "fail",
        "detail": f"{ui_path} ({ui_stat.st_size:,} bytes)" if ui_stat is not None else f"Missing {ui_path}",
    })

    # Antigravity homes & active transcript discovery
    homes = [h for h in tm.candidate_antigravity_homes() if h.is_dir()]
    if homes:
        try:
            recent = tm.list_recent_conversations(limit=1)
        except Exception:
            recent = []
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
        file_count = rb.get("file_count", len(rb.get("files", [])))
        status = "warn" if rb.get("exceeds_budget") else "ok"
        checks.append({
            "name": "rule_bloat",
            "status": status,
            "detail": f"~{est:,} tokens across {file_count} always-on rule file(s) (budget {budget:,})",
        })
    except Exception as exc:
        checks.append({"name": "rule_bloat", "status": "warn", "detail": f"Could not audit rules: {exc}"})

    # Legacy plugin coexistence check
    legacy_dir = Path.home() / ".gemini" / "config" / "plugins" / "antigravity-context-guard"
    if legacy_dir.exists():
        checks.append({
            "name": "legacy_plugin",
            "status": "warn",
            "detail": (
                f"Legacy plugin found at {legacy_dir}. Disable it in Customizations -> Installed "
                f"or remove {legacy_dir} so duplicate lifecycle hooks do not fire."
            ),
        })
    else:
        checks.append({
            "name": "legacy_plugin",
            "status": "ok",
            "detail": "No conflicting legacy antigravity-context-guard plugin detected",
        })

    # Hooks kill-switch check
    env_disabled = os.environ.get("AGY_HOOKS_DISABLED") == "1"
    kill_files = [str(h / "hooks_disabled") for h in homes if (h / "hooks_disabled").exists()]
    if env_disabled or kill_files:
        reasons: list[str] = []
        if env_disabled:
            reasons.append("AGY_HOOKS_DISABLED=1")
        if kill_files:
            reasons.append(f"kill-switch file(s): {', '.join(kill_files)}")
        checks.append({
            "name": "hooks_kill_switch",
            "status": "warn",
            "detail": f"All AGY Scope hooks are currently disabled ({'; '.join(reasons)}).",
        })
    else:
        checks.append({
            "name": "hooks_kill_switch",
            "status": "ok",
            "detail": "Hooks active (no AGY_HOOKS_DISABLED or hooks_disabled kill-switch detected)",
        })

    # Hooks health lint
    h_status, h_detail = _check_hooks_health()
    checks.append({"name": "hooks_health", "status": h_status, "detail": h_detail})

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
