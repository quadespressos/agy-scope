"""Live Language Server quota collector & pool capacity calibration for AGY Scope.

Polls the local Antigravity Language Server (`GetUserStatus`) with a short
debounce, appends changes to `qa_quota_snapshots.jsonl` (shared schema with
antigravity-qa), and calibrates each quota pool's capacity in weighted tokens.
"""

from __future__ import annotations

import json
import os
import re
import time
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

QUOTA_SNAPSHOTS_FILENAME = "qa_quota_snapshots.jsonl"
POLL_STAMP_FILENAME = "qa_quota_poll_stamp.json"
DEFAULT_HEARTBEAT_S = 300.0
DEFAULT_POLL_INTERVAL_S = 30.0
MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024
KEEP_SNAPSHOT_LINES = 4000

# Empirically calibrated pool capacities (2026-12-04 probes):
# - Gemini 4: ~393.3M Hydrogen-Medium weighted tokens (1 : 0.05 : 5)
# - Claude:   ~5.00M Sonnet-Medium weighted tokens per 5h window (Sonnet=1x, Opus=2x)
CALIBRATED_POOL_CAPACITY_WT: dict[str, int] = {
    "Gemini 4": 393_309_591,
    "Claude": 5_004_193,
}


def estimate_pool_runway(
    pool_name: str,
    remaining_pct: float,
    model_label: str | None = None,
) -> dict[str, int | float] | None:
    """Return calibrated remaining weighted tokens and model-equivalent tokens for a pool."""
    cap = CALIBRATED_POOL_CAPACITY_WT.get(pool_name)
    try:
        pct = float(remaining_pct)
    except (TypeError, ValueError):
        return None
    if not cap or pct != pct or pct < 0:  # pct != pct: NaN would make round() raise
        return None
    rem_wt = round(cap * (min(pct, 100.0) / 100.0))
    mult = get_model_quota_multiplier(model_label) if model_label else 1.0
    if pool_name == "Claude" and model_label and "opus" in model_label.lower():
        mult = 2.0
    elif pool_name == "Claude":
        mult = 1.0
    rem_model_tokens = round(rem_wt / max(0.1, mult))
    return {
        "poolCapacityWt": cap,
        "remainingWt": rem_wt,
        "modelMultiplier": mult,
        "remainingModelFreshEq": rem_model_tokens,
    }


def _candidate_homes() -> list[Path]:
    import sys

    tm_mod = sys.modules.get("transcript_metrics")
    if tm_mod is not None and hasattr(tm_mod, "candidate_antigravity_homes"):
        return list(tm_mod.candidate_antigravity_homes())
    import home_paths as hp

    return hp.candidate_antigravity_homes()


def classify_quota_pool(model_label: str | None) -> str:
    lower = (model_label or "").lower()
    if "claude" in lower or "opus" in lower or "sonnet" in lower or "haiku" in lower:
        return "Claude"
    if any(k in lower for k in ("gemini", "carbon", "hydrogen", "neon", "argon", "orchestrator")):
        return "Gemini 4"
    return "Other"


def get_model_quota_multiplier(model_label: str | None) -> float:
    if not model_label:
        return 1.0
    eff = model_label.strip().lower()
    is_high = "(high)" in eff or eff.endswith("-high") or "tiered-high" in eff
    is_low = "(low)" in eff or eff.endswith("-low")
    if "opus" in eff:
        return 2.5 if is_high else 2.0
    if "flash" in eff or "haiku" in eff or "lite" in eff:
        return 0.35 if is_high else 0.25
    if "carbon" in eff or "argon" in eff:
        return 8.0
    if "neon" in eff:
        return 2.0
    if "hydrogen" in eff:
        return 0.5 if is_low else 1.0
    if is_low:
        return 0.5
    return 1.0


def compute_weighted_burn_tokens(
    fresh_input: int,
    cache_read: int,
    output: int,
    model_label: str | None = None,
    *,
    cache_write: int = 0,
    as_of_date: str | None = None,
) -> int:
    write_mult = 1.0
    if cache_write > 0 and model_label:
        import pricing_and_cost as pc

        write_mult = pc.cache_write_multiplier(model_label, as_of_date=as_of_date)
    base = (
        max(0, int(fresh_input)) * 1.0
        + max(0, int(cache_read)) * 0.05
        + max(0, int(cache_write)) * write_mult
        + max(0, int(output)) * 5.0
    )
    return round(base * get_model_quota_multiplier(model_label))


def _is_pid_alive(pid: int, *, hub_path: Path | str | None = None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if hub_path is not None:
        norm = str(hub_path).replace("\\", "/")
        if norm.startswith("/mnt/") and len(norm) > 6 and norm[6] == "/":
            # Windows LS hub inspected from WSL2: Windows PIDs do not exist in Linux /proc,
            # so os.kill(pid, 0) would falsely reject a live Windows Language Server.
            return True
    return pid_exists(pid)


def _win_pid_exists(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    process_query_limited_information = 0x1000
    error_access_denied = 5
    still_active = 259
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        # Access denied means the process exists but belongs to another user/elevation level.
        return ctypes.get_last_error() == error_access_denied
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == still_active
    finally:
        kernel32.CloseHandle(handle)


def pid_exists(pid: int) -> bool:
    """Side-effect-free liveness probe.

    On Windows ``os.kill(pid, 0)`` is not a probe: signal 0 is ``CTRL_C_EVENT``, which is delivered to the
    process group (and any other value calls TerminateProcess), so query the process handle instead.
    """
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            return _win_pid_exists(pid)
        except (OSError, AttributeError, ValueError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def find_live_ls_hub(roots: list[Path] | None = None) -> dict[str, Any] | None:
    search_roots = roots if roots is not None else _candidate_homes()
    candidates: list[dict[str, Any]] = []
    for root in search_roots:
        daemon_dir = root / "daemon"
        if not daemon_dir.is_dir():
            continue
        try:
            entries = list(daemon_dir.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not (entry.is_file() and entry.name.startswith("hub_") and entry.name.endswith(".json")):
                continue
            try:
                st = entry.stat()
                parsed = json.loads(entry.read_text(encoding="utf-8"))
                pid = parsed.get("pid")
                https_port = parsed.get("httpsPort")
                csrf = parsed.get("csrfToken")
                if (
                    isinstance(pid, int)
                    and isinstance(https_port, int)
                    and https_port > 0
                    and isinstance(csrf, str)
                    and csrf
                    and _is_pid_alive(pid, hub_path=entry)
                ):
                    candidates.append(
                        {
                            "pid": pid,
                            "httpsPort": https_port,
                            "lsVersion": parsed.get("lsVersion"),
                            "csrfToken": csrf,
                            "mtime": st.st_mtime,
                            "root": root,
                        }
                    )
            except (OSError, ValueError, TypeError):
                continue
    if not candidates:
        return None
    candidates.sort(key=lambda c: c["mtime"], reverse=True)
    return candidates[0]


def parse_user_status_quota_response(
    raw_json: Any,
    *,
    captured_at: str | None = None,
    ls_version: str | None = None,
    ls_pid: int | None = None,
) -> dict[str, Any] | None:
    if not isinstance(raw_json, dict):
        return None
    user_status = raw_json.get("userStatus")
    if not isinstance(user_status, dict):
        return None
    cascade = user_status.get("cascadeModelConfigData")
    if not isinstance(cascade, dict):
        return None
    configs = cascade.get("clientModelConfigs")
    if not isinstance(configs, list) or not configs:
        return None

    pool_map: dict[str, dict[str, Any]] = {}
    for item in configs:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        qi = item.get("quotaInfo")
        if not label or not isinstance(qi, dict):
            continue
        frac = qi.get("remainingFraction")
        if not isinstance(frac, (int, float)):
            continue
        frac_f = float(frac)
        if frac_f != frac_f:  # NaN
            continue
        frac_f = max(0.0, min(1.0, frac_f))
        pool_name = classify_quota_pool(label)
        reset_iso = qi.get("resetTime") if isinstance(qi.get("resetTime"), str) else None
        existing = pool_map.get(pool_name)
        if existing is None:
            pool_map[pool_name] = {
                "remainingFraction": frac_f,
                "resetTimeIso": reset_iso,
                "modelLabels": [label],
            }
        else:
            if label not in existing["modelLabels"]:
                existing["modelLabels"].append(label)
            if frac_f < existing["remainingFraction"]:
                existing["remainingFraction"] = frac_f
                if reset_iso:
                    existing["resetTimeIso"] = reset_iso
            elif reset_iso and not existing["resetTimeIso"]:
                existing["resetTimeIso"] = reset_iso

    if not pool_map:
        return None

    pools = [
        {
            "poolName": name,
            "remainingFraction": round(data["remainingFraction"], 7),
            "remainingPct": round(data["remainingFraction"] * 100.0, 4),
            "resetTimeIso": data["resetTimeIso"],
            "modelLabels": data["modelLabels"],
        }
        for name, data in pool_map.items()
    ]
    return {
        "capturedAt": captured_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "lsVersion": ls_version,
        "lsPid": ls_pid,
        "pools": pools,
    }


def parse_user_quota_summary_response(raw_json: Any) -> dict[str, list[dict[str, Any]]] | None:
    """Parse `RetrieveUserQuotaSummary` response into `weeklyPools` and `fiveHourPools`."""
    if not isinstance(raw_json, dict):
        return None
    body = raw_json.get("response") if isinstance(raw_json.get("response"), dict) else raw_json
    groups = body.get("groups")
    if not isinstance(groups, list) or not groups:
        return None

    weekly_pools: list[dict[str, Any]] = []
    five_hour_pools: list[dict[str, Any]] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        display_name = str(group.get("displayName") or "").strip()
        pool_name = classify_quota_pool(display_name)
        if pool_name == "Other" and display_name:
            pool_name = display_name
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            frac = bucket.get("remainingFraction")
            if not isinstance(frac, (int, float)):
                continue
            frac_f = max(0.0, min(1.0, float(frac)))
            window = str(bucket.get("window") or "").strip().lower()
            reset_iso = bucket.get("resetTime") if isinstance(bucket.get("resetTime"), str) else None
            entry = {
                "poolName": pool_name,
                "displayName": display_name or pool_name,
                "bucketId": str(bucket.get("bucketId") or "").strip(),
                "window": window,
                "remainingFraction": round(frac_f, 7),
                "remainingPct": round(frac_f * 100.0, 4),
                "resetTimeIso": reset_iso,
            }
            if window == "weekly":
                weekly_pools.append(entry)
            elif window == "5h":
                five_hour_pools.append(entry)

    if not weekly_pools and not five_hour_pools:
        return None
    return {"weeklyPools": weekly_pools, "fiveHourPools": five_hour_pools}


def _call_ls_rpc(
    opener: Any,
    port: int,
    csrf_token: str,
    method: str,
    body: bytes,
    timeout_s: float,
) -> dict[str, Any] | None:
    import urllib.error
    import urllib.request

    url = f"https://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/{method}"
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "X-Codeium-Csrf-Token": csrf_token,
        },
    )
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            if resp.status < 200 or resp.status >= 300:
                return None
            raw = resp.read(1024 * 1024).decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def fetch_live_ls_quota(
    roots: list[Path] | None = None,
    timeout_s: float = 0.6,
) -> tuple[dict[str, Any] | None, Path | None]:
    hub = find_live_ls_hub(roots)
    if not hub:
        return None, None

    import ssl  # lazy: ~50ms import cost, only needed when a live LS hub exists
    import urllib.request

    ctx = ssl._create_unverified_context()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ctx),
    )
    body = json.dumps({"metadata": {"ideName": "antigravity"}}).encode("utf-8")
    parsed = _call_ls_rpc(opener, hub["httpsPort"], hub["csrfToken"], "GetUserStatus", body, timeout_s)
    snap = (
        parse_user_status_quota_response(
            parsed,
            ls_version=hub.get("lsVersion"),
            ls_pid=hub.get("pid"),
        )
        if parsed is not None
        else None
    )

    summary_raw = _call_ls_rpc(opener, hub["httpsPort"], hub["csrfToken"], "RetrieveUserQuotaSummary", b"{}", timeout_s)
    summary = parse_user_quota_summary_response(summary_raw) if summary_raw is not None else None
    if summary is not None:
        if snap is None and summary["fiveHourPools"]:
            snap = {
                "capturedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "lsVersion": hub.get("lsVersion"),
                "lsPid": hub.get("pid"),
                "pools": summary["fiveHourPools"],
            }
        if snap is not None and summary["weeklyPools"]:
            snap["weeklyPools"] = summary["weeklyPools"]

    return snap, hub["root"]


def _parse_iso_ms(iso_str: Any) -> float | None:
    """Epoch milliseconds for an ISO/epoch timestamp via the shared transcript_metrics.parse_timestamp."""
    import transcript_metrics as tm  # noqa: PLC0415 - lazy: transcript_metrics imports this module lazily too

    sec = tm.parse_timestamp(iso_str)
    return sec * 1000.0 if sec is not None else None


_RESET_TOLERANCE_MS = 1000.0


def _reset_window_rolled(
    prev_reset: Any,
    reset: Any,
    captured_ms: float | None,
    prev_frac: float | None = None,
    frac: float | None = None,
) -> bool:
    """True when two snapshots of one pool belong to different quota windows.

    A differing resetTime alone is not a new window: while a pool sits unused at 100% the Language Server
    reports a rolling reset (now + 5h) that drifts on every poll, and a lockout can push the reset out
    without refilling anything. The window has rolled only when the previous reset time has passed by
    the later capture, or the remaining fraction went up (a refill). Unparseable reset times keep the
    old string-inequality behaviour.
    """
    pr = str(prev_reset or "")
    nr = str(reset or "")
    if not pr or not nr or pr == nr:
        return False
    pr_ms = _parse_iso_ms(pr)
    if pr_ms is None or captured_ms is None:
        return True
    if pr_ms <= captured_ms + _RESET_TOLERANCE_MS:
        return True
    if prev_frac is not None and frac is not None and frac > prev_frac + 1e-6:
        return True
    return False


def _pool_list_changed(prev_list: Any, nxt_list: Any) -> bool:
    prev_items = [p for p in (prev_list or []) if isinstance(p, dict)]
    nxt_items = [p for p in (nxt_list or []) if isinstance(p, dict)]
    if not nxt_items:
        return False
    prev_by_pool = {p.get("poolName"): p for p in prev_items}
    for np in nxt_items:
        pp = prev_by_pool.get(np.get("poolName"))
        if pp is None:
            return True
        if (pp.get("resetTimeIso") or "") != (np.get("resetTimeIso") or ""):
            return True
        try:
            if abs(float(pp.get("remainingFraction", 0.0)) - float(np.get("remainingFraction", 0.0))) >= 0.00001:
                return True
        except (TypeError, ValueError):
            return True
    return False


def _snapshots_have_meaningful_delta(prev: dict[str, Any], nxt: dict[str, Any]) -> bool:
    if (prev.get("lsVersion") or "") != (nxt.get("lsVersion") or ""):
        return True
    return _pool_list_changed(prev.get("pools"), nxt.get("pools")) or _pool_list_changed(
        prev.get("weeklyPools"), nxt.get("weeklyPools")
    )


def _read_last_snapshot(file_path: Path, max_read: int = 256 * 1024) -> dict[str, Any] | None:
    """Last parseable snapshot record, skipping a torn/corrupt tail line.

    Reads a growing tail window (8 KB up to max_read) so one snapshot line longer than the window, or a
    half-written last line left by a crashed writer, does not hide the previous good record (which would
    defeat the dedupe and append a duplicate on every poll).
    """
    try:
        if not file_path.is_file():
            return None
        size = file_path.stat().st_size
        if size == 0:
            return None
        read_size = min(size, 8192)
        while True:
            with file_path.open("rb") as f:
                f.seek(size - read_size)
                chunk = f.read(read_size).decode("utf-8", errors="replace")
            lines = chunk.splitlines()
            if read_size < size and lines:
                lines = lines[1:]  # first line of a mid-file window is partial
            for line in reversed(lines):
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    return rec
            if read_size >= size or read_size >= max_read:
                return None
            read_size = min(size, read_size * 4, max_read)
    except OSError:
        return None


def _file_ends_with_newline(file_path: Path) -> bool:
    try:
        size = file_path.stat().st_size
        if size == 0:
            return True
        with file_path.open("rb") as f:
            f.seek(size - 1)
            return f.read(1) == b"\n"
    except OSError:
        return True


def append_quota_snapshot_if_changed(
    snapshot: dict[str, Any],
    primary_root: Path | None = None,
    heartbeat_s: float = DEFAULT_HEARTBEAT_S,
) -> bool:
    root = primary_root
    if root is None:
        homes = _candidate_homes()
        root = next((h for h in homes if h.is_dir()), homes[0] if homes else None)
    if root is None:
        return False

    file_path = root / QUOTA_SNAPSHOTS_FILENAME
    try:
        import subagent_ledger as _sl

        lock_ctx = _sl.file_lock(str(file_path) + ".lock")
        replace_fn = _sl.replace_with_retry
    except Exception:
        from contextlib import nullcontext

        lock_ctx = nullcontext()
        replace_fn = os.replace

    try:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_ctx:
            prev = _read_last_snapshot(file_path)
            if prev is not None:
                prev_ms = _parse_iso_ms(prev.get("capturedAt"))
                next_ms = _parse_iso_ms(snapshot.get("capturedAt"))
                elapsed_s = ((next_ms - prev_ms) / 1000.0) if (prev_ms and next_ms) else heartbeat_s
                # A backwards wall clock (NTP step, WSL2 resume) gives a negative elapsed time; without this
                # the heartbeat would stay suppressed until the clock caught up with the last record.
                if elapsed_s < 0:
                    elapsed_s = heartbeat_s
                if not _snapshots_have_meaningful_delta(prev, snapshot) and elapsed_s < heartbeat_s:
                    return False

            if file_path.is_file() and file_path.stat().st_size > MAX_SNAPSHOT_BYTES:
                lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()[-KEEP_SNAPSHOT_LINES:]
                tmp_path = file_path.with_suffix(file_path.suffix + f".tmp.{os.getpid()}")
                try:
                    tmp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    replace_fn(tmp_path, file_path)
                finally:
                    try:
                        if tmp_path.exists():
                            tmp_path.unlink()
                    except OSError:
                        pass

            # A torn last line (crash mid-write) must not swallow this record into the same line.
            lead = "" if _file_ends_with_newline(file_path) else "\n"
            with file_path.open("a", encoding="utf-8") as f:
                f.write(lead + json.dumps(snapshot, separators=(",", ":")) + "\n")
            return True
    except OSError:
        return False


def poll_and_record_quota(
    min_poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    timeout_s: float = 0.6,
    roots: list[Path] | None = None,
) -> dict[str, Any] | None:
    """Poll the live LS quota at most once per `min_poll_interval_s` and log changes."""
    homes = roots if roots is not None else _candidate_homes()
    primary = next((h for h in homes if h.is_dir()), homes[0] if homes else None)
    if primary is None:
        return None

    stamp_path = primary / POLL_STAMP_FILENAME
    now = time.time()
    try:
        if stamp_path.is_file() and (now - stamp_path.stat().st_mtime) < min_poll_interval_s:
            return None
        stamp_path.write_text(str(now), encoding="utf-8")
    except OSError:
        pass

    snap, hub_root = fetch_live_ls_quota(roots=homes, timeout_s=timeout_s)
    if snap is not None:
        append_quota_snapshot_if_changed(snap, primary_root=hub_root or primary)
    return snap


def load_quota_snapshots(roots: list[Path] | None = None, limit: int = 1000) -> list[dict[str, Any]]:
    search_roots = roots if roots is not None else _candidate_homes()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for root in search_roots:
        fp = root / QUOTA_SNAPSHOTS_FILENAME
        if not fp.is_file():
            continue
        try:
            lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict) or not isinstance(rec.get("pools"), list):
                continue
            key = f"{rec.get('capturedAt', '')}::{rec.get('lsVersion', '')}"
            if key in seen:
                continue
            seen.add(key)
            out.append(rec)
    out.sort(key=lambda r: _parse_iso_ms(r.get("capturedAt")) or 0.0)
    return out


def compute_quota_calibration(
    snapshots: list[dict[str, Any]],
    turns: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if len(snapshots) < 2 or not turns:
        return []

    sorted_snaps = sorted(snapshots, key=lambda s: _parse_iso_ms(s.get("capturedAt")) or 0.0)
    sorted_turns = sorted(turns, key=lambda t: float(t.get("epochMs") or 0.0))
    turn_epochs = [float(t.get("epochMs") or 0.0) for t in sorted_turns]
    turn_pools = [classify_quota_pool(t.get("modelLabel")) for t in sorted_turns]

    agg: dict[str, dict[str, Any]] = {}
    latest_pool_state: dict[str, dict[str, Any]] = {}
    for snap in sorted_snaps:
        for p in snap.get("pools") or []:
            if isinstance(p, dict) and p.get("poolName"):
                latest_pool_state[p["poolName"]] = p

    for i in range(len(sorted_snaps) - 1):
        s1, s2 = sorted_snaps[i], sorted_snaps[i + 1]
        t1 = _parse_iso_ms(s1.get("capturedAt"))
        t2 = _parse_iso_ms(s2.get("capturedAt"))
        if t1 is None or t2 is None or t2 <= t1:
            continue
        s2_pools = {p.get("poolName"): p for p in (s2.get("pools") or []) if isinstance(p, dict)}
        for p1 in s1.get("pools") or []:
            if not isinstance(p1, dict):
                continue
            pool_name = p1.get("poolName")
            p2 = s2_pools.get(pool_name)
            if not pool_name or not p2:
                continue
            try:
                f1 = float(p1.get("remainingFraction", 0.0))
                f2 = float(p2.get("remainingFraction", 0.0))
            except (TypeError, ValueError):
                continue
            if _reset_window_rolled(p1.get("resetTimeIso"), p2.get("resetTimeIso"), t2, f1, f2):
                continue
            drop_frac = f1 - f2
            if drop_frac <= 0.00001:
                continue

            wt_sum = 0
            fresh_sum = 0
            cached_sum = 0
            out_sum = 0
            for idx in range(bisect_right(turn_epochs, t1), bisect_right(turn_epochs, t2)):
                if turn_pools[idx] != pool_name:
                    continue
                turn = sorted_turns[idx]
                turn_wt = int(turn.get("weightedBurnTokens") or 0)
                if turn_wt <= 0:
                    turn_wt = compute_weighted_burn_tokens(
                        int(turn.get("freshInputTokens") or 0),
                        int(turn.get("cacheReadTokens") or 0),
                        int(turn.get("outputTokens") or 0),
                        turn.get("modelLabel"),
                    )
                wt_sum += turn_wt
                fresh_sum += int(turn.get("freshInputTokens") or 0)
                cached_sum += int(turn.get("cacheReadTokens") or 0)
                out_sum += int(turn.get("outputTokens") or 0)

            if wt_sum <= 0:
                continue

            ls_ver = s2.get("lsVersion") or s1.get("lsVersion") or "unknown"
            key = f"{pool_name}::{ls_ver}"
            acc = agg.setdefault(
                key,
                {
                    "poolName": pool_name,
                    "lsVersion": ls_ver,
                    "sampleIntervals": 0,
                    "quotaPctDropped": 0.0,
                    "weightedBurnTokens": 0,
                    "freshInputTokens": 0,
                    "cacheReadTokens": 0,
                    "outputTokens": 0,
                },
            )
            acc["sampleIntervals"] += 1
            acc["quotaPctDropped"] += drop_frac * 100.0
            acc["weightedBurnTokens"] += wt_sum
            acc["freshInputTokens"] += fresh_sum
            acc["cacheReadTokens"] += cached_sum
            acc["outputTokens"] += out_sum

    rows: list[dict[str, Any]] = []
    for acc in agg.values():
        if acc["quotaPctDropped"] <= 0.001 or acc["weightedBurnTokens"] <= 0:
            continue
        pct_per_1m = (acc["quotaPctDropped"] / acc["weightedBurnTokens"]) * 1_000_000.0
        cap_wt = round(acc["weightedBurnTokens"] / (acc["quotaPctDropped"] / 100.0))
        latest_p = latest_pool_state.get(acc["poolName"], {})
        rem_frac = float(latest_p.get("remainingFraction") or 0.0)
        rows.append(
            {
                "poolName": acc["poolName"],
                "lsVersion": acc["lsVersion"],
                "sampleIntervals": acc["sampleIntervals"],
                "quotaPctDropped": round(acc["quotaPctDropped"], 3),
                "weightedBurnTokens": acc["weightedBurnTokens"],
                "quotaPctPer1MWtTokens": round(pct_per_1m, 3),
                "estimatedPoolCapacityWtTokens": cap_wt,
                "estimatedRemainingWtTokens": round(cap_wt * rem_frac),
                "remainingPct": latest_p.get("remainingPct"),
                "resetTimeIso": latest_p.get("resetTimeIso"),
            }
        )
    rows.sort(key=lambda r: (r["poolName"], -r["sampleIntervals"]))
    return rows


_LS_LIGHT_SAFETY_RE = re.compile(r"\b(?:sir_flash_lite|agy_tool_safety)\b")
_LS_HEAVY_SAFETY_RE = re.compile(r"\b(?:severe_internal_risks_agy|gemini-4-hydrogen-sonar)\b")
_LS_TRIGGERED_TRUE_RE = re.compile(r'triggered\s*[=:]\s*true\b', re.IGNORECASE)
_LS_FTS_CORTEX_RE = re.compile(r"CORTEX_TRAJECTORY|conversations_fts", re.IGNORECASE)


def scan_language_server_log(
    roots: list[Path] | None = None,
    tail_bytes: int = 262_144,
) -> dict[str, Any]:
    """Tail-scan language_server.log for background safety-monitor tax and FTS indexing loops."""
    search_roots = roots if roots is not None else _candidate_homes()
    candidates: list[Path] = []
    for root in search_roots:
        if not root.is_dir():
            continue
        for rel in (
            "language_server.log",
            "logs/language_server.log",
            "daemon/language_server.log",
        ):
            fp = root / rel
            if fp.is_file() and not fp.is_symlink():
                candidates.append(fp)

    if not candidates:
        return {
            "found": False,
            "log_path": None,
            "safety_light_calls": 0,
            "safety_heavy_calls": 0,
            "safety_total_calls": 0,
            "safety_triggered_true": 0,
            "fts_cortex_loop_count": 0,
            "alerts": [],
        }

    def _safe_mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0

    candidates.sort(key=_safe_mtime, reverse=True)
    target = candidates[0]
    try:
        size = target.stat().st_size
        with target.open("rb") as fh:
            if size > tail_bytes:
                fh.seek(size - tail_bytes)
            raw = fh.read(tail_bytes)
        text = raw.decode("utf-8", errors="replace")
    except OSError:
        return {
            "found": False,
            "log_path": str(target),
            "safety_light_calls": 0,
            "safety_heavy_calls": 0,
            "safety_total_calls": 0,
            "safety_triggered_true": 0,
            "fts_cortex_loop_count": 0,
            "alerts": [],
        }

    light_calls = 0
    heavy_calls = 0
    triggered_true = 0
    fts_loop_count = 0
    for line in text.splitlines():
        has_light = bool(_LS_LIGHT_SAFETY_RE.search(line))
        has_heavy = bool(_LS_HEAVY_SAFETY_RE.search(line))
        if has_light:
            light_calls += 1
        if has_heavy:
            heavy_calls += 1
        if (has_light or has_heavy) and _LS_TRIGGERED_TRUE_RE.search(line):
            triggered_true += 1
        if _LS_FTS_CORTEX_RE.search(line) and (
            "fail" in line.lower() or "error" in line.lower() or "retry" in line.lower()
        ):
            fts_loop_count += 1

    total_safety = light_calls + heavy_calls
    alerts: list[str] = []
    if (heavy_calls >= 10 or total_safety >= 30) and triggered_true == 0:
        alerts.append(
            f"Background safety monitor overhead: {total_safety} calls "
            f"({light_calls} light, {heavy_calls} heavy escalations) in language_server.log tail with 0 true positives."
        )
    if fts_loop_count >= 5:
        alerts.append(
            f"Desktop indexer loop suspected: {fts_loop_count} CORTEX_TRAJECTORY/conversations_fts entries in language_server.log."
        )

    return {
        "found": True,
        "log_path": str(target),
        "safety_light_calls": light_calls,
        "safety_heavy_calls": heavy_calls,
        "safety_total_calls": total_safety,
        "safety_triggered_true": triggered_true,
        "fts_cortex_loop_count": fts_loop_count,
        "alerts": alerts,
    }


POOL_COMPRESSION_RATIO_THRESHOLD = 5.0
RATIO_MIN_5H_DROP_PCT = 0.5
RATIO_MIN_WEEKLY_DROP_PCT = 0.1
IDLE_DRAIN_MIN_DROP_PCT = 2.0


def _extract_pool_remaining_pct(pool: dict[str, Any]) -> float | None:
    raw_pct = pool.get("remainingPct")
    if isinstance(raw_pct, bool) or not isinstance(raw_pct, (int, float)):
        raw_pct = pool.get("remaining_pct")
    if not isinstance(raw_pct, bool) and isinstance(raw_pct, (int, float)):
        return max(0.0, min(100.0, float(raw_pct)))
    raw_frac = pool.get("remainingFraction")
    if isinstance(raw_frac, bool) or not isinstance(raw_frac, (int, float)):
        raw_frac = pool.get("remaining_fraction")
    if not isinstance(raw_frac, bool) and isinstance(raw_frac, (int, float)):
        return max(0.0, min(100.0, float(raw_frac) * 100.0))
    return None


def _index_snapshot_pools(snap: dict[str, Any], keys: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    for key in keys:
        items = snap.get(key)
        if isinstance(items, list) and items:
            indexed: dict[str, dict[str, Any]] = {}
            for item in items:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("poolName") or item.get("name") or "").strip()
                if name:
                    indexed[name] = item
            if indexed:
                return indexed
    return {}


def compute_quota_anomalies(
    snapshots: list[dict[str, Any]],
    local_turns_since_prev: int | None = None,
) -> dict[str, Any]:
    """Detect weekly-to-5h pool compression (<=5.0x) and phantom/idle drain (>=2% drop with 0 local turns)."""
    empty: dict[str, Any] = {
        "weekly_to_5h_ratio": None,
        "pool_compression_alert": False,
        "pool_compression_detail": None,
        "idle_drain_detected": False,
        "idle_drain_detail": None,
        "by_pool": {},
    }
    valid_snaps = [s for s in (snapshots or []) if isinstance(s, dict)]
    if len(valid_snaps) < 2:
        return empty

    parsed_ts = [_parse_iso_ms(s.get("capturedAt")) for s in valid_snaps]
    if all(ts is not None for ts in parsed_ts):
        ordered = [s for _, s in sorted(zip(parsed_ts, valid_snaps), key=lambda pair: pair[0] or 0.0)]
    else:
        ordered = valid_snaps

    by_pool: dict[str, dict[str, Any]] = {}
    latest_ratio: float | None = None

    def _ensure_pool(name: str) -> dict[str, Any]:
        return by_pool.setdefault(
            name,
            {
                "weekly_to_5h_ratio": None,
                "pool_compression_alert": False,
                "pool_compression_detail": None,
                "idle_drain_detected": False,
                "idle_drain_detail": None,
            },
        )

    for i in range(len(ordered) - 1):
        s1, s2 = ordered[i], ordered[i + 1]
        p5_1 = _index_snapshot_pools(s1, ("pools", "fiveHourPools"))
        p5_2 = _index_snapshot_pools(s2, ("pools", "fiveHourPools"))
        pw_1 = _index_snapshot_pools(s1, ("weeklyPools", "weekly_remaining_pools", "weekly_pools"))
        pw_2 = _index_snapshot_pools(s2, ("weeklyPools", "weekly_remaining_pools", "weekly_pools"))

        t2_ms = _parse_iso_ms(s2.get("capturedAt"))
        for pool_name in sorted(set(p5_1.keys()) & set(p5_2.keys()) & set(pw_1.keys()) & set(pw_2.keys())):
            pct_5h_1 = _extract_pool_remaining_pct(p5_1[pool_name])
            pct_5h_2 = _extract_pool_remaining_pct(p5_2[pool_name])
            pct_w_1 = _extract_pool_remaining_pct(pw_1[pool_name])
            pct_w_2 = _extract_pool_remaining_pct(pw_2[pool_name])
            if pct_5h_1 is None or pct_5h_2 is None or pct_w_1 is None or pct_w_2 is None:
                continue
            if _reset_window_rolled(
                p5_1[pool_name].get("resetTimeIso"), p5_2[pool_name].get("resetTimeIso"), t2_ms, pct_5h_1, pct_5h_2
            ):
                continue
            if _reset_window_rolled(
                pw_1[pool_name].get("resetTimeIso"), pw_2[pool_name].get("resetTimeIso"), t2_ms, pct_w_1, pct_w_2
            ):
                continue

            delta_5h = pct_5h_1 - pct_5h_2
            delta_weekly = pct_w_1 - pct_w_2
            if delta_5h > RATIO_MIN_5H_DROP_PCT and delta_weekly > RATIO_MIN_WEEKLY_DROP_PCT:
                ratio = round(delta_5h / delta_weekly, 2)
                compressed = ratio <= POOL_COMPRESSION_RATIO_THRESHOLD
                detail = (
                    f"{pool_name}: observed weekly pool is {ratio:.2f}x 5h window "
                    f"(<=5.0x compressed; 5h -{delta_5h:.1f}% vs 7d -{delta_weekly:.1f}%)"
                    if compressed
                    else None
                )
                entry = _ensure_pool(pool_name)
                entry["weekly_to_5h_ratio"] = ratio
                entry["pool_compression_alert"] = compressed
                entry["pool_compression_detail"] = detail
                latest_ratio = ratio

    if local_turns_since_prev is not None and local_turns_since_prev == 0:
        s_prev, s_curr = ordered[-2], ordered[-1]
        curr_ms = _parse_iso_ms(s_curr.get("capturedAt"))
        best_drop_by_pool: dict[str, tuple[float, str]] = {}
        for win_label, keys in (
            ("5h", ("pools", "fiveHourPools")),
            ("7d", ("weeklyPools", "weekly_remaining_pools", "weekly_pools")),
        ):
            m_prev = _index_snapshot_pools(s_prev, keys)
            m_curr = _index_snapshot_pools(s_curr, keys)
            for pool_name in sorted(set(m_prev.keys()) & set(m_curr.keys())):
                p1 = _extract_pool_remaining_pct(m_prev[pool_name])
                p2 = _extract_pool_remaining_pct(m_curr[pool_name])
                if p1 is None or p2 is None:
                    continue
                if _reset_window_rolled(
                    m_prev[pool_name].get("resetTimeIso"), m_curr[pool_name].get("resetTimeIso"), curr_ms, p1, p2
                ):
                    continue
                drop_pct = p1 - p2
                if drop_pct >= IDLE_DRAIN_MIN_DROP_PCT - 1e-9:
                    prev_best = best_drop_by_pool.get(pool_name)
                    if prev_best is None or drop_pct > prev_best[0]:
                        best_drop_by_pool[pool_name] = (
                            drop_pct,
                            f"{pool_name} ({win_label}) dropped {drop_pct:.1f}% with 0 local turns "
                            "(possible Google One Family Group sharing or another device/subagent)",
                        )
        for pool_name, (_, detail) in best_drop_by_pool.items():
            entry = _ensure_pool(pool_name)
            entry["idle_drain_detected"] = True
            entry["idle_drain_detail"] = detail

    compressed_entries = [
        (name, info) for name, info in by_pool.items() if info.get("pool_compression_alert")
    ]
    idle_entries = [
        (name, info) for name, info in by_pool.items() if info.get("idle_drain_detected")
    ]

    top_ratio = latest_ratio
    top_comp_alert = bool(compressed_entries)
    top_comp_detail: str | None = None
    if compressed_entries:
        compressed_entries.sort(key=lambda pair: float(pair[1]["weekly_to_5h_ratio"]))
        top_ratio = compressed_entries[0][1]["weekly_to_5h_ratio"]
        top_comp_detail = "; ".join(
            str(info["pool_compression_detail"]) for _, info in compressed_entries if info.get("pool_compression_detail")
        )

    top_idle_detected = bool(idle_entries)
    top_idle_detail: str | None = None
    if idle_entries:
        top_idle_detail = "; ".join(
            str(info["idle_drain_detail"]) for _, info in idle_entries if info.get("idle_drain_detail")
        )

    return {
        "weekly_to_5h_ratio": top_ratio,
        "pool_compression_alert": top_comp_alert,
        "pool_compression_detail": top_comp_detail,
        "idle_drain_detected": top_idle_detected,
        "idle_drain_detail": top_idle_detail,
        "by_pool": by_pool,
    }


def compute_weekly_quota_summary(
    snapshots: list[dict[str, Any]] | None = None,
    *,
    days: int = 7,
    db_path: Path | None = None,
    now_ms: float | None = None,
    local_turns_since_prev: int | None = None,
) -> list[dict[str, Any]]:
    """Aggregate 7-day quota pool usage from 5h-window snapshot drops and turn_telemetry.

    Language Server `GetUserStatus` only exposes the current 5-hour rolling window, so
    weekly pool usage is derived by summing positive percentage drops across 5h windows
    in `qa_quota_snapshots.jsonl` and pairing them with 7d weighted burn from SQLite.
    """
    window_days = max(1, min(90, int(days)))
    ref_ms = float(now_ms) if now_ms is not None else time.time() * 1000.0
    cutoff_ms = ref_ms - (window_days * 86_400_000.0)

    raw_snaps = snapshots if snapshots is not None else load_quota_snapshots(limit=4000)
    recent_snaps: list[tuple[float, dict[str, Any]]] = []
    for snap in raw_snaps:
        if not isinstance(snap, dict):
            continue
        ts_ms = _parse_iso_ms(snap.get("capturedAt"))
        if ts_ms is None or ts_ms < cutoff_ms or ts_ms > ref_ms + 60_000.0:
            continue
        recent_snaps.append((ts_ms, snap))
    recent_snaps.sort(key=lambda pair: pair[0])

    pct_used: dict[str, float] = {}
    snap_counts: dict[str, int] = {}
    # 5h windows that contributed usage, keyed by a per-pool window sequence number. Counting distinct
    # resetTimeIso strings instead inflated this to hundreds per week: an idle pool's reset rolls forward
    # on every poll.
    used_windows: dict[str, set[int]] = {}
    window_seq: dict[str, int] = {}
    prev_by_pool: dict[str, tuple[float, str]] = {}

    for ts_ms, snap in recent_snaps:
        for pool in snap.get("pools") or []:
            if not isinstance(pool, dict):
                continue
            name = str(pool.get("poolName") or pool.get("name") or "").strip()
            if not name:
                continue
            try:
                frac = float(pool.get("remainingFraction"))
            except (TypeError, ValueError):
                raw_pct = pool.get("remainingPct")
                if isinstance(raw_pct, (int, float)):
                    frac = float(raw_pct) / 100.0
                else:
                    continue
            frac = max(0.0, min(1.0, frac))
            reset_iso = str(pool.get("resetTimeIso") or "")
            snap_counts[name] = snap_counts.get(name, 0) + 1
            pct_used.setdefault(name, 0.0)
            window_seq.setdefault(name, 0)

            if name in prev_by_pool:
                prev_frac, prev_reset = prev_by_pool[name]
                if _reset_window_rolled(prev_reset, reset_iso, ts_ms, prev_frac, frac):
                    window_seq[name] += 1
                    if frac < 1.0 - 1e-6:
                        # New 5h window started with some quota already consumed.
                        pct_used[name] += (1.0 - frac) * 100.0
                        used_windows.setdefault(name, set()).add(window_seq[name])
                elif frac < prev_frac - 1e-6:
                    pct_used[name] += (prev_frac - frac) * 100.0
                    used_windows.setdefault(name, set()).add(window_seq[name])
            prev_by_pool[name] = (frac, reset_iso)

    db_pools: dict[str, dict[str, Any]] = {}
    effective_turns_since_prev: int | None = local_turns_since_prev
    try:
        import telemetry_learner as tl  # noqa: PLC0415

        with tl._open_conn(db_path) as conn:
            rows = conn.execute(
                """
                SELECT model, COUNT(*), COALESCE(SUM(weighted_burn_tokens), 0), COALESCE(SUM(cost_usd), 0)
                FROM turn_telemetry
                WHERE created_at >= datetime('now', ?)
                GROUP BY model
                """,
                (f"-{window_days} days",),
            ).fetchall()
            if effective_turns_since_prev is None and now_ms is None and len(recent_snaps) >= 2:
                prev_ms, curr_ms = recent_snaps[-2][0], recent_snaps[-1][0]
                if curr_ms > prev_ms and (ref_ms - curr_ms) <= 86_400_000.0:
                    prev_utc = datetime.fromtimestamp(prev_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                    curr_utc = datetime.fromtimestamp(curr_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                    cnt_row = conn.execute(
                        "SELECT COUNT(*) FROM turn_telemetry WHERE created_at > ? AND created_at <= ?",
                        (prev_utc, curr_utc),
                    ).fetchone()
                    if cnt_row is not None:
                        effective_turns_since_prev = int(cnt_row[0] or 0)
        for model, turns_cnt, wburn, cost_usd in rows:
            p_name = classify_quota_pool(str(model or ""))
            if p_name == "Other" and int(wburn or 0) <= 0:
                continue
            rec = db_pools.setdefault(p_name, {"turns": 0, "wt": 0, "cost": 0.0})
            rec["turns"] += int(turns_cnt or 0)
            rec["wt"] += max(0, int(wburn or 0))
            rec["cost"] += max(0.0, float(cost_usd or 0.0))
    except Exception:
        pass

    anomalies = compute_quota_anomalies(
        [s for _, s in recent_snaps],
        local_turns_since_prev=effective_turns_since_prev,
    )
    anomalies_by_pool = anomalies.get("by_pool") or {}

    all_names = set(pct_used.keys()) | set(db_pools.keys())
    if not all_names:
        return []

    order_rank = {"Gemini 4": 0, "Claude": 1}
    sorted_names = sorted(all_names, key=lambda n: (order_rank.get(n, 99), n))

    out: list[dict[str, Any]] = []
    for name in sorted_names:
        used_pct = round(pct_used.get(name, 0.0), 2)
        db_rec = db_pools.get(name, {})
        pool_anom = anomalies_by_pool.get(name) or {}
        out.append(
            {
                "poolName": name,
                "windowDays": window_days,
                "pctUsed": used_pct,
                "fiveHrPoolsUsed": round(used_pct / 100.0, 2),
                "windowCount": len(used_windows.get(name, set())),
                "snapshotCount": snap_counts.get(name, 0),
                "weightedBurnTokens": int(db_rec.get("wt", 0)),
                "turns": int(db_rec.get("turns", 0)),
                "estimatedCostUsd": round(float(db_rec.get("cost", 0.0)), 4),
                "weekly_to_5h_ratio": pool_anom.get("weekly_to_5h_ratio"),
                "pool_compression_alert": bool(pool_anom.get("pool_compression_alert", False)),
                "pool_compression_detail": pool_anom.get("pool_compression_detail"),
                "idle_drain_detected": bool(pool_anom.get("idle_drain_detected", False)),
                "idle_drain_detail": pool_anom.get("idle_drain_detail"),
            }
        )
    return out
