"""Local SQLite telemetry learner for AGY Scope.

Records per-turn (model, context_tokens, cache_hit_pct, inter_turn_gap_s) into
~/.gemini/antigravity-insiders/agy_scope_stats.db and learns:
1. Empirical KV-cache TTL gap threshold per model (when cache-miss rate >= 50%)
2. Model cache-hit & uncached-token efficiency rankings
3. Per-conversation alert milestone cooldowns (prevents turn-by-turn 120K/140K spam)
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import home_paths as hp

# pricing_and_cost (datetime + regex compiles) is imported lazily by the cost helpers below: the PreToolUse
# hook only needs the streak table and must not pay for it.

DEFAULT_GAP_THRESHOLD_S = 120.0
DEFAULT_RAM_TTL_CLIFF_S = 300
DEFAULT_DURABLE_SSD_TTL_S = 43_200  # 12h Gemini 4 Durable Implicit Caching
MIN_SAMPLES_FOR_ADAPTIVE_GAP = 8
DEFAULT_GAP_WARN_COOLDOWN_S = 120.0
# Bump when session_prefix_cache gains columns that older rows cannot provide (forces one full rescan).
SESSION_TOTALS_VERSION = 2
# Distinct over-ceiling context observations required before the learned ceiling may exceed the default.
MIN_DISTINCT_CEILING_OBSERVATIONS = 2
_INITIALIZED_DBS: set[str] = set()
_INIT_LOCK = threading.Lock()


def cache_min_floor(model: str) -> int:
    """Return implicit context-cache minimum token threshold per model family."""
    m = (model or "").lower()
    if any(k in m for k in ("hydrogen", "carbon", "argon", "neon", "gemini-4", "gemini-3", "3.8-flash")):
        return 4_096
    if "gemini-2.5" in m:
        return 2_048
    return 15_000


def is_durable_ssd_model(model: str) -> bool:
    """Return True for Gemini 4 models supporting 12h Durable Implicit SSD Caching (neon, carbon, hydrogen)."""
    m = (model or "").lower()
    return any(k in m for k in ("neon", "carbon", "hydrogen"))


def durable_ssd_ttl_s(model: str) -> int | None:
    """Return the 12h (43,200s) durable SSD cache TTL for supported Gemini 4 models, else None."""
    if not is_durable_ssd_model(model):
        return None
    raw = os.environ.get("AGY_DURABLE_SSD_TTL_S")
    if raw is not None:
        try:
            val = int(float(raw))
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_DURABLE_SSD_TTL_S


def _candidate_antigravity_homes() -> list[Path]:
    # Honor a patched transcript_metrics.candidate_antigravity_homes (tests, embedders).
    tm_mod = sys.modules.get("transcript_metrics")
    if tm_mod is not None and hasattr(tm_mod, "candidate_antigravity_homes"):
        return list(tm_mod.candidate_antigravity_homes())
    return hp.candidate_antigravity_homes()


def default_db_path() -> Path:
    plugin_data = os.environ.get("PLUGIN_DATA")
    if plugin_data:
        base = Path(os.path.expanduser(plugin_data))
        base.mkdir(parents=True, exist_ok=True)
        return base / "agy_scope_stats.db"

    homes = _candidate_antigravity_homes()
    env_roots: list[Path] = []
    for env_key in ("ANTIGRAVITY_HOME", "GEMINI_HOME"):
        val = os.environ.get(env_key)
        if val:
            base = Path(os.path.expanduser(val))
            if base in homes:
                env_roots.extend([base, base / "antigravity-insiders", base / "antigravity"])
    search_homes = env_roots if env_roots else homes

    # 1. Prefer live plugin_data/agy-scope/agy_scope_stats.db
    for root in search_homes:
        pd_dir = root / "plugin_data" / "agy-scope"
        pd_db = pd_dir / "agy_scope_stats.db"
        if pd_db.is_file() or pd_dir.is_dir():
            return pd_db

    # 2. Fall back to legacy <home>/agy_scope_stats.db if it already exists
    for root in search_homes:
        legacy_db = root / "agy_scope_stats.db"
        if legacy_db.is_file():
            return legacy_db

    # 3. Create under first existing home's plugin_data/agy-scope/
    for root in search_homes:
        if root.is_dir():
            pd_dir = root / "plugin_data" / "agy-scope"
            pd_dir.mkdir(parents=True, exist_ok=True)
            return pd_dir / "agy_scope_stats.db"

    fallback_root = search_homes[0] if search_homes else (Path.home() / ".gemini" / "antigravity-insiders")
    pd_dir = fallback_root / "plugin_data" / "agy-scope"
    pd_dir.mkdir(parents=True, exist_ok=True)
    return pd_dir / "agy_scope_stats.db"


def _migrate_legacy_db_if_needed(target: Path) -> bool:
    """Non-destructively copy legacy context_guard_stats.db to agy_scope_stats.db if target does not exist."""
    if target.name != "agy_scope_stats.db" or target.exists():
        return False
    candidates: list[Path] = [
        target.parent / "context_guard_stats.db",
        target.parent.parent / "context-guard" / "context_guard_stats.db",
        target.parent.parent / "context_guard_stats.db",
        target.parent.parent.parent / "context_guard_stats.db",
    ]
    src: Path | None = None
    for cand in candidates:
        try:
            if not cand.is_symlink() and cand.is_file() and cand.stat().st_size > 0:
                src = cand
                break
        except OSError:
            continue
    if src is None:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    try:
        import tempfile  # noqa: PLC0415 - lazy: only the one-time legacy migration needs it (hook startup cost)

        with tempfile.NamedTemporaryFile(
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = fh.name
        src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=1.0)
        dst_conn = sqlite3.connect(tmp_path, timeout=1.0)
        src_conn.backup(dst_conn)
        dst_conn.close()
        dst_conn = None
        src_conn.close()
        src_conn = None
        if not target.exists():
            os.replace(tmp_path, target)
            tmp_path = None
            return True
    except (sqlite3.Error, OSError):
        return False
    finally:
        for c in (dst_conn, src_conn):
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return False


_SCHEMA_FINGERPRINT: list[int] = []


def _schema_fingerprint() -> int:
    """Stable positive int32 derived from _connect's DDL/migration constants.

    Any edit to the schema statements in _connect changes it, so existing DBs re-run the (idempotent)
    migration once instead of relying on a hand-bumped version number.
    """
    if not _SCHEMA_FINGERPRINT:
        import zlib  # noqa: PLC0415

        parts = [repr(c) for c in _connect.__code__.co_consts if isinstance(c, (str, tuple))]
        _SCHEMA_FINGERPRINT.append((zlib.crc32("\n".join(parts).encode("utf-8")) & 0x3FFFFFFF) | 0x40000000)
    return _SCHEMA_FINGERPRINT[0]


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = (db_path or default_db_path()).resolve()
    key = str(path)
    with _INIT_LOCK:
        needs_init = key not in _INITIALIZED_DBS or not path.exists()
        if needs_init:
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                _migrate_legacy_db_if_needed(path)
    conn = sqlite3.connect(str(path), timeout=1.5)
    # Hooks open this DB from a fresh process several times per turn. By default, closing the last connection
    # checkpoints the WAL, fsyncs and deletes it, and the next writer re-creates and syncs a new WAL header
    # (~5-6ms per open/close pair on WSL2/ext4). Leaving the WAL in place keeps that off the hot path; SQLite's
    # automatic checkpoint (every ~1000 pages) still folds it back into the main file. Python >= 3.12 only.
    _no_ckpt = getattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE", None)
    if _no_ckpt is not None and hasattr(conn, "setconfig"):
        try:
            conn.setconfig(_no_ckpt, True)
        except sqlite3.Error:
            pass
    try:
        conn.execute("PRAGMA busy_timeout=1500;")
        conn.execute("PRAGMA synchronous=NORMAL;")
    except sqlite3.Error:
        pass
    if needs_init:
        with _INIT_LOCK:
            if key in _INITIALIZED_DBS and path.exists():
                return conn
            try:
                # Every hook is a fresh process, so the in-memory _INITIALIZED_DBS set is always empty there.
                # A DB already migrated by this exact schema code carries its fingerprint in user_version:
                # skip the ~20 DDL statements (and their write transaction) on every hook invocation.
                if conn.execute("PRAGMA user_version").fetchone()[0] == _schema_fingerprint():
                    _INITIALIZED_DBS.add(key)
                    return conn
            except Exception:
                pass
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS turn_telemetry (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT DEFAULT (datetime('now')),
                        conversation_id TEXT NOT NULL,
                        model TEXT NOT NULL,
                        total_context_tokens INTEGER NOT NULL,
                        input_tokens INTEGER NOT NULL,
                        cache_read_tokens INTEGER NOT NULL,
                        cache_hit_pct REAL NOT NULL,
                        inter_turn_gap_s REAL,
                        is_cache_miss INTEGER NOT NULL,
                        output_tokens INTEGER DEFAULT 0,
                        weighted_burn_tokens INTEGER DEFAULT 0,
                        cost_usd REAL DEFAULT 0.0,
                        cache_savings_usd REAL DEFAULT 0.0
                    )
                    """
                )
                for _col_def in (
                    "output_tokens INTEGER DEFAULT 0",
                    "weighted_burn_tokens INTEGER DEFAULT 0",
                    "cost_usd REAL DEFAULT 0.0",
                    "cache_savings_usd REAL DEFAULT 0.0",
                ):
                    try:
                        conn.execute(f"ALTER TABLE turn_telemetry ADD COLUMN {_col_def}")
                    except sqlite3.OperationalError:
                        pass
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS conversation_milestones (
                        conversation_id TEXT PRIMARY KEY,
                        warned_120k INTEGER DEFAULT 0,
                        warned_140k INTEGER DEFAULT 0,
                        last_gap_warn_ts TEXT,
                        last_compaction_count INTEGER DEFAULT 0
                    )
                    """
                )
                for _cm_col in (
                    "last_compaction_count INTEGER DEFAULT 0",
                    "loop_steps INTEGER DEFAULT 0",
                    "loop_level INTEGER DEFAULT -1",
                ):
                    try:
                        conn.execute(f"ALTER TABLE conversation_milestones ADD COLUMN {_cm_col}")
                    except sqlite3.OperationalError:
                        pass
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS model_ceilings (
                        model TEXT PRIMARY KEY,
                        max_observed_tokens INTEGER DEFAULT 0,
                        last_compaction_pre_tokens INTEGER DEFAULT 0,
                        compaction_samples INTEGER DEFAULT 0,
                        compaction_history_json TEXT NOT NULL DEFAULT '[]',
                        updated_at TEXT DEFAULT (datetime('now'))
                    )
                    """
                )
                mc_cols = {r[1] for r in conn.execute("PRAGMA table_info(model_ceilings)")}
                for _mc_col in (
                    "compaction_history_json TEXT NOT NULL DEFAULT '[]'",
                    "high_water_json TEXT NOT NULL DEFAULT '[]'",
                ):
                    if _mc_col.split()[0] not in mc_cols:
                        try:
                            conn.execute(f"ALTER TABLE model_ceilings ADD COLUMN {_mc_col}")
                        except sqlite3.OperationalError:
                            pass
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS compaction_events (
                        event_key TEXT PRIMARY KEY,
                        created_at TEXT DEFAULT (datetime('now'))
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS turn_record_marks (
                        conversation_id TEXT PRIMARY KEY,
                        last_turn_ts REAL NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS session_prefix_cache (
                        conversation_id TEXT PRIMARY KEY,
                        file_size INTEGER NOT NULL,
                        mtime_ns INTEGER NOT NULL,
                        session_cost_usd REAL NOT NULL,
                        session_savings_usd REAL NOT NULL,
                        session_cold_penalty_usd REAL NOT NULL,
                        total_inp INTEGER NOT NULL,
                        total_cached INTEGER NOT NULL,
                        compaction_count INTEGER NOT NULL
                    )
                    """
                )
                existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(session_prefix_cache)")}
                for _col_def in (
                    "tail_hash TEXT NOT NULL DEFAULT ''",
                    "inode INTEGER NOT NULL DEFAULT 0",
                    "input_cost_usd REAL NOT NULL DEFAULT 0",
                    "uncached_input_cost_usd REAL NOT NULL DEFAULT 0",
                    "turn_count INTEGER NOT NULL DEFAULT 0",
                    "cold_skip_pending INTEGER NOT NULL DEFAULT 0",
                    "totals_version INTEGER NOT NULL DEFAULT 0",
                ):
                    if _col_def.split()[0] not in existing_cols:
                        try:
                            conn.execute(f"ALTER TABLE session_prefix_cache ADD COLUMN {_col_def}")
                        except sqlite3.OperationalError:
                            pass
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS pending_warnings (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        conversation_id TEXT NOT NULL,
                        category TEXT NOT NULL,
                        message TEXT NOT NULL,
                        created_at TEXT DEFAULT (datetime('now'))
                    )
                    """
                )
                conn.execute("DELETE FROM pending_warnings WHERE id NOT IN (SELECT MIN(id) FROM pending_warnings GROUP BY conversation_id, category, message)")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_pending_warnings ON pending_warnings(conversation_id, category, message)")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS tool_call_streaks (
                        conversation_id TEXT PRIMARY KEY,
                        last_sig TEXT NOT NULL,
                        streak INTEGER NOT NULL DEFAULT 1,
                        updated_at TEXT DEFAULT (datetime('now'))
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS guardrail_blocks (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT DEFAULT (datetime('now')),
                        kind TEXT NOT NULL,
                        est_tokens_saved INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute(f"PRAGMA user_version = {_schema_fingerprint()}")
                conn.commit()
                _INITIALIZED_DBS.add(key)
            except Exception:
                conn.close()
                raise
    return conn


@contextmanager
def _open_conn(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection and ensure it is explicitly closed on exit."""
    conn = _connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


def record_turn(
    *,
    conversation_id: str,
    model: str,
    total_context_tokens: int,
    input_tokens: int,
    cache_read_tokens: int,
    cache_hit_pct: float,
    inter_turn_gap_s: float | None,
    output_tokens: int = 0,
    weighted_burn_tokens: int = 0,
    db_path: Path | None = None,
    created_at_ts: float | None = None,
) -> None:
    """Persist a single turn's token/cache/gap observation.

    weighted_burn_tokens <= 0 is filled from the shared quota weighting. created_at_ts (epoch seconds) stores
    the turn's own time instead of "now", so backfilled turns land in the right quota interval.
    """
    if not conversation_id or total_context_tokens <= 0:
        return
    is_miss = 1 if (cache_read_tokens == 0 and total_context_tokens >= cache_min_floor(model)) else 0
    if weighted_burn_tokens <= 0:
        weighted_burn_tokens = weighted_burn(input_tokens, cache_read_tokens, output_tokens, model)
    with _open_conn(db_path) as conn:
        _insert_turn_row(
            conn,
            conversation_id=conversation_id,
            model=model,
            total_context_tokens=total_context_tokens,
            input_tokens=input_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_hit_pct=cache_hit_pct,
            inter_turn_gap_s=inter_turn_gap_s,
            is_miss=is_miss,
            output_tokens=output_tokens,
            weighted_burn_tokens=weighted_burn_tokens,
            created_at_ts=created_at_ts,
        )
        conn.commit()


def weighted_burn(fresh_input: int, cache_read: int, output: int, model: str | None) -> int:
    """Quota-weighted burn tokens for a turn; delegates to the single quota_collector weighting."""
    import quota_collector as qc  # noqa: PLC0415 - lazy: keeps telemetry import light

    return qc.compute_weighted_burn_tokens(fresh_input, cache_read, output, model)


def _insert_turn_row(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    model: str,
    total_context_tokens: int,
    input_tokens: int,
    cache_read_tokens: int,
    cache_hit_pct: float,
    inter_turn_gap_s: float | None,
    is_miss: int,
    output_tokens: int,
    weighted_burn_tokens: int,
    created_at_ts: float | None,
    cost_usd: float | None = None,
    cache_savings_usd: float | None = None,
) -> None:
    if cost_usd is None or cache_savings_usd is None:
        import pricing_and_cost as pc  # noqa: PLC0415 - lazy (hook startup cost)

        est_cost, est_savings, _ = pc.estimate_turn_cost(
            model or "unknown",
            max(0, int(input_tokens)),
            max(0, int(cache_read_tokens)),
            max(0, int(output_tokens)),
            _candidate_antigravity_homes,
        )
        if cost_usd is None:
            cost_usd = est_cost
        if cache_savings_usd is None:
            cache_savings_usd = est_savings
    created_sql = "datetime('now')" if created_at_ts is None else "datetime(?, 'unixepoch')"
    params: list[Any] = [] if created_at_ts is None else [float(created_at_ts)]
    conn.execute(
        f"""
        INSERT INTO turn_telemetry
        (created_at, conversation_id, model, total_context_tokens, input_tokens, cache_read_tokens, cache_hit_pct, inter_turn_gap_s, is_cache_miss, output_tokens, weighted_burn_tokens, cost_usd, cache_savings_usd)
        VALUES ({created_sql}, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            *params,
            conversation_id,
            model or "unknown",
            int(total_context_tokens),
            int(input_tokens),
            int(cache_read_tokens),
            float(cache_hit_pct),
            float(inter_turn_gap_s) if inter_turn_gap_s is not None else None,
            is_miss,
            max(0, int(output_tokens)),
            max(0, int(weighted_burn_tokens)),
            max(0.0, float(cost_usd)),
            max(0.0, float(cache_savings_usd)),
        ),
    )


def record_new_turns(
    conversation_id: str,
    recent_turns: list[dict[str, Any]],
    *,
    fallback_model: str = "",
    db_path: Path | None = None,
) -> int:
    """Persist every planner turn newer than the last one recorded for this conversation.

    recent_turns are analyze_transcript()["recent_turns"] rows (any order). A per-conversation high-water mark
    (turn created_at, epoch seconds) makes repeated calls idempotent, so turns between two hook invocations are
    not lost. Turns without a parseable timestamp are skipped. Returns the number of rows inserted.
    """
    if not conversation_id or not recent_turns:
        return 0
    import transcript_metrics as tm  # noqa: PLC0415 - lazy: transcript_metrics imports this module

    dated: list[tuple[float, dict[str, Any]]] = []
    for t in recent_turns:
        if not isinstance(t, dict):
            continue
        ts = tm.parse_timestamp(t.get("created_at"))
        if ts is not None:
            dated.append((ts, t))
    if not dated:
        return 0
    dated.sort(key=lambda x: x[0])
    inserted = 0
    with _open_conn(db_path) as conn:
        row = conn.execute(
            "SELECT last_turn_ts FROM turn_record_marks WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        last_ts = float(row[0]) if row else 0.0
        newest = last_ts
        for ts, t in dated:
            if ts <= last_ts:
                continue
            model = str(t.get("model") or fallback_model or "unknown")
            inp = max(0, int(t.get("input_tokens") or 0))
            cached = max(0, int(t.get("cache_read_tokens") or 0))
            out = max(0, int(t.get("output_tokens") or 0))
            ctx = int(t.get("total_context_tokens") or (inp + cached))
            if ctx <= 0:
                continue
            gap = t.get("gap_seconds")
            # Reuse the analyzer's per-turn cost: it already includes the cache-write surcharge and the
            # date-gated (turn created_at) multiplier, which a re-estimate from tokens alone cannot see.
            row_cost = _finite_nonneg(t.get("cost_usd"))
            row_savings = _finite_nonneg(t.get("cache_savings_usd"))
            if row_cost is None or row_savings is None:
                row_cost = row_savings = None
            _insert_turn_row(
                conn,
                conversation_id=conversation_id,
                model=model,
                total_context_tokens=ctx,
                input_tokens=inp,
                cache_read_tokens=cached,
                cache_hit_pct=float(t.get("cache_hit_pct") or (cached * 100.0 / ctx)),
                inter_turn_gap_s=float(gap) if isinstance(gap, (int, float)) else None,
                is_miss=1 if (cached == 0 and ctx >= cache_min_floor(model)) else 0,
                output_tokens=out,
                weighted_burn_tokens=weighted_burn(inp, cached, out, model),
                created_at_ts=ts,
                cost_usd=row_cost,
                cache_savings_usd=row_savings,
            )
            inserted += 1
            if ts > newest:
                newest = ts
        if newest > last_ts:
            conn.execute(
                """
                INSERT INTO turn_record_marks (conversation_id, last_turn_ts) VALUES (?, ?)
                ON CONFLICT(conversation_id) DO UPDATE SET last_turn_ts = MAX(last_turn_ts, excluded.last_turn_ts)
                """,
                (conversation_id, newest),
            )
        conn.commit()
    return inserted


def query_recent_turns_for_calibration(
    since_hours: int = 24,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Return recent turn burn rows from turn_telemetry for quota calibration."""
    try:
        with _open_conn(db_path) as conn:
            rows = conn.execute(
                """
                SELECT
                    CAST(strftime('%s', created_at) AS INTEGER) * 1000 AS epoch_ms,
                    model,
                    input_tokens,
                    cache_read_tokens,
                    COALESCE(output_tokens, 0),
                    COALESCE(weighted_burn_tokens, 0)
                FROM turn_telemetry
                WHERE created_at >= datetime('now', ?)
                ORDER BY id ASC
                """,
                (f"-{max(1, int(since_hours))} hours",),
            ).fetchall()
    except sqlite3.Error:
        return []
    out: list[dict[str, Any]] = []
    for epoch_ms, model, inp, cached, out_tok, wt in rows:
        wt_val = int(wt or 0)
        if wt_val <= 0:
            # Legacy rows predate the stored weight: recompute with the same weighting as new rows.
            wt_val = weighted_burn(int(inp or 0), int(cached or 0), int(out_tok or 0), str(model or ""))
        out.append(
            {
                "epochMs": int(epoch_ms or 0),
                "modelLabel": str(model or "unknown"),
                "freshInputTokens": int(inp or 0),
                "cacheReadTokens": int(cached or 0),
                "outputTokens": int(out_tok or 0),
                "weightedBurnTokens": wt_val,
            }
        )
    return out


def check_and_mark_milestones(
    conversation_id: str,
    total_context_tokens: int,
    *,
    warn_tokens: int = 120000,
    eof_tokens: int = 140000,
    urgent_tokens: int = 160000,
    db_path: Path | None = None,
) -> dict[str, bool]:
    """Return which milestone alerts should fire right now (once per threshold)."""
    if not conversation_id:
        return milestone_flags(total_context_tokens, warn_tokens=warn_tokens, eof_tokens=eof_tokens, urgent_tokens=urgent_tokens)

    with _open_conn(db_path) as conn:
        row = conn.execute(
            "SELECT warned_120k, warned_140k FROM conversation_milestones WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        w120, w140 = (int(row[0]), int(row[1])) if row else (0, 0)

        flags = milestone_flags(
            total_context_tokens,
            warn_tokens=warn_tokens,
            eof_tokens=eof_tokens,
            urgent_tokens=urgent_tokens,
            warned_warn=bool(w120),
            warned_eof=bool(w140),
        )
        show_120k, show_140k = flags["show_120k"], flags["show_140k"]

        new_120 = 1 if (w120 or total_context_tokens >= warn_tokens) else 0
        new_140 = 1 if (w140 or total_context_tokens >= eof_tokens) else 0

        conn.execute(
            """
            INSERT INTO conversation_milestones (conversation_id, warned_120k, warned_140k)
            VALUES (?, ?, ?)
            ON CONFLICT(conversation_id) DO UPDATE SET
                warned_120k = MAX(warned_120k, excluded.warned_120k),
                warned_140k = MAX(warned_140k, excluded.warned_140k)
            """,
            (conversation_id, new_120, new_140),
        )
        conn.commit()
    return {"show_120k": show_120k, "show_140k": show_140k}


def milestone_flags(
    total_context_tokens: int,
    *,
    warn_tokens: int,
    eof_tokens: int,
    urgent_tokens: int,
    warned_warn: bool = False,
    warned_eof: bool = False,
) -> dict[str, bool]:
    """Pure milestone rule: which of the warn ("show_120k") / EOF-chunking ("show_140k") alerts fire now.

    The two are independent milestones below urgent. When EOF sits at or above warn (200K ceiling: warn 120K,
    EOF 140K) a fresh EOF alert supersedes the warn alert; when EOF sits below warn (512K/1M ceilings: EOF
    capped at 140K, warn at 60% of ceiling) each fires at its own threshold.
    """
    ctx = int(total_context_tokens)
    below_urgent = ctx < urgent_tokens
    show_eof = below_urgent and ctx >= eof_tokens and not warned_eof
    show_warn = below_urgent and ctx >= warn_tokens and not warned_warn and not (show_eof and eof_tokens >= warn_tokens)
    return {"show_120k": show_warn, "show_140k": show_eof}


def reset_milestones_on_compaction(
    conversation_id: str,
    compaction_count: int = 1,
    *,
    db_path: Path | None = None,
) -> bool:
    """Reset 120K/140K milestone flags once per compaction event for a conversation."""
    if not conversation_id or compaction_count <= 0:
        return False
    with _open_conn(db_path) as conn:
        row = conn.execute(
            "SELECT last_compaction_count FROM conversation_milestones WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        prev_count = int(row[0] or 0) if row else 0
        if prev_count >= compaction_count:
            return False
        conn.execute(
            """
            INSERT INTO conversation_milestones (conversation_id, warned_120k, warned_140k, last_compaction_count)
            VALUES (?, 0, 0, ?)
            ON CONFLICT(conversation_id) DO UPDATE SET
                warned_120k = 0,
                warned_140k = 0,
                last_compaction_count = excluded.last_compaction_count
            """,
            (conversation_id, int(compaction_count)),
        )
        conn.commit()
    return True


def check_and_mark_loop_level(
    conversation_id: str,
    steps_since_user: int,
    level: int,
    *,
    db_path: Path | None = None,
) -> bool:
    """Return True when a runaway loop reached a higher escalation ``level`` than already alerted this run.

    ``level`` is -1 below the loop limit, else 0, 1, 2, ... (limit, 2x, 4x the base). A step count lower than the
    stored one means a new user prompt started a new run, so the run's level resets (a limit that flips between
    1x and 2x on forward progress never resets it). Writes only on transitions.
    """
    if not conversation_id:
        return level >= 0
    steps = max(0, int(steps_since_user or 0))
    with _open_conn(db_path) as conn:
        row = conn.execute(
            "SELECT loop_steps, loop_level FROM conversation_milestones WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        prev_steps = int(row[0] or 0) if row else 0
        prev_level = int(row[1]) if (row and row[1] is not None) else -1
        if steps < prev_steps:
            prev_level = -1  # a new run since the last stored step count
        fire = level >= 0 and level > prev_level
        if fire or (row and steps < prev_steps):
            conn.execute(
                """
                INSERT INTO conversation_milestones (conversation_id, warned_120k, warned_140k, loop_steps, loop_level)
                VALUES (?, 0, 0, ?, ?)
                ON CONFLICT(conversation_id) DO UPDATE SET
                    loop_steps = excluded.loop_steps,
                    loop_level = excluded.loop_level
                """,
                (conversation_id, steps, max(level, prev_level) if level >= 0 else -1),
            )
            conn.commit()
    return fire


def check_and_mark_gap_warning(
    conversation_id: str,
    *,
    cooldown_s: float = DEFAULT_GAP_WARN_COOLDOWN_S,
    now_ts: float | None = None,
    db_path: Path | None = None,
) -> bool:
    """Return True if an idle/inter-turn gap warning should fire (subject to cooldown)."""
    if not conversation_id:
        return True
    import time

    now = float(now_ts if now_ts is not None else time.time())
    with _open_conn(db_path) as conn:
        row = conn.execute(
            "SELECT last_gap_warn_ts FROM conversation_milestones WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        if row and row[0]:
            try:
                prev_ts = float(row[0])
                if (now - prev_ts) < cooldown_s:
                    return False
            except (TypeError, ValueError):
                pass
        conn.execute(
            """
            INSERT INTO conversation_milestones (conversation_id, warned_120k, warned_140k, last_gap_warn_ts)
            VALUES (?, 0, 0, ?)
            ON CONFLICT(conversation_id) DO UPDATE SET
                last_gap_warn_ts = excluded.last_gap_warn_ts
            """,
            (conversation_id, f"{now:.3f}"),
        )
        conn.commit()
    return True


def _compute_gap_threshold(rows: list[tuple[float, int]]) -> float:
    """Compute empirical KV-cache TTL gap threshold from (inter_turn_gap_s, is_cache_miss) rows."""
    if len(rows) < MIN_SAMPLES_FOR_ADAPTIVE_GAP:
        return DEFAULT_GAP_THRESHOLD_S

    # Bucket gaps to find the smallest bucket (>= 20s) where cache-miss rate >= 50%
    buckets = [(20, 35), (35, 60), (60, 120), (120, 300), (300, 1200)]
    for lo, hi in buckets:
        in_bucket = [miss for gap, miss in rows if lo <= gap < hi]
        if len(in_bucket) >= 3 and (sum(in_bucket) / len(in_bucket)) >= 0.5:
            return float(lo)

    return DEFAULT_GAP_THRESHOLD_S


def learned_gap_threshold(model: str, db_path: Path | None = None) -> float:
    """Compute empirical KV-cache TTL gap threshold for a model from local history."""
    if not model:
        return DEFAULT_GAP_THRESHOLD_S
    with _open_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT inter_turn_gap_s, is_cache_miss
            FROM turn_telemetry
            WHERE model = ? AND inter_turn_gap_s IS NOT NULL AND total_context_tokens >= 20000
            ORDER BY id DESC LIMIT 200
            """,
            (model,),
        ).fetchall()

    return _compute_gap_threshold([(float(g), int(m)) for g, m in rows])


def _ceiling_pool_key(model: str) -> str:
    """Normalize model ID by stripping thinking-effort suffixes so variants pool compaction data."""
    import pricing_and_cost as pc  # noqa: PLC0415 - lazy (hook startup cost)

    return pc.split_effort_suffix((model or "").strip().lower())[0]


def _finite_nonneg(value: Any) -> float | None:
    """float(value) when it is a finite number >= 0 (bools excluded), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) and f >= 0 else None


def _json_int_list(raw: Any) -> list[int]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []
    # json.loads accepts Infinity/NaN; int(inf) raises OverflowError, so keep finite positives only.
    return [
        int(x)
        for x in parsed
        if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0
    ]


# transcript_metrics tags the event key of a user-initiated /compact with this prefix.
MANUAL_COMPACTION_KEY_PREFIX = "manual|"
# Auto-compaction samples below this share of the model table's ceiling are discarded (a manual /compact recorded
# before manual detection existed, e.g. 150K on a 512K hydrogen window); a lone sample needs the higher share.
_MIN_COMPACTION_SAMPLE_SHARE = 0.5
_MIN_SINGLE_COMPACTION_SAMPLE_SHARE = 0.75


def _plausible_compaction_samples(samples: list[int], model: str) -> list[int]:
    """Keep the compaction samples that can be the model's automatic compaction point.

    Rows persisted before manual /compact detection may hold user-initiated compactions at any size, so samples
    far below the table ceiling are dropped, and a single remaining sample must be close to the ceiling.
    """
    if not samples:
        return []
    import pricing_and_cost as pc  # noqa: PLC0415 - lazy (hook startup cost)

    table_ceiling = pc._compaction_ceiling_for_model(_ceiling_pool_key(model) or model)[0]
    kept = [x for x in samples if x >= int(table_ceiling * _MIN_COMPACTION_SAMPLE_SHARE)]
    if len(kept) == 1 and kept[0] < int(table_ceiling * _MIN_SINGLE_COMPACTION_SAMPLE_SHARE):
        return []
    return kept


def _upsert_model_ceiling(
    conn: sqlite3.Connection,
    key: str,
    total_context_tokens: int,
    pre_tok: int,
    comp_inc: int,
) -> None:
    row = conn.execute(
        "SELECT compaction_history_json, high_water_json FROM model_ceilings WHERE model = ?",
        (key,),
    ).fetchone()
    history_json = "[]"
    if pre_tok > 0:
        hist = _json_int_list(row[0] if row else None)
        hist.append(pre_tok)
        history_json = json.dumps(hist[-20:])
    # Distinct context sizes seen above the family default ceiling: one spike alone never raises the ceiling.
    high_water = _json_int_list(row[1] if row else None)
    import pricing_and_cost as pc  # noqa: PLC0415 - lazy (hook startup cost)

    default_ceiling = pc._compaction_ceiling_for_model(key)[0]
    if total_context_tokens > int(default_ceiling * 1.05) and int(total_context_tokens) not in high_water:
        high_water = sorted(high_water + [int(total_context_tokens)])[-20:]
    high_water_json = json.dumps(high_water)

    conn.execute(
        """
        INSERT INTO model_ceilings (
            model, max_observed_tokens, last_compaction_pre_tokens,
            compaction_samples, compaction_history_json, high_water_json, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(model) DO UPDATE SET
            max_observed_tokens = MAX(model_ceilings.max_observed_tokens, excluded.max_observed_tokens),
            last_compaction_pre_tokens = CASE
                WHEN excluded.last_compaction_pre_tokens > 0 THEN excluded.last_compaction_pre_tokens
                ELSE model_ceilings.last_compaction_pre_tokens
            END,
            compaction_samples = model_ceilings.compaction_samples + excluded.compaction_samples,
            compaction_history_json = CASE
                WHEN excluded.compaction_samples > 0 THEN excluded.compaction_history_json
                ELSE model_ceilings.compaction_history_json
            END,
            high_water_json = excluded.high_water_json,
            updated_at = datetime('now')
        """,
        (key, int(total_context_tokens), pre_tok, comp_inc, history_json, high_water_json),
    )


def record_model_ceiling_observation(
    model: str,
    total_context_tokens: int,
    *,
    pre_compaction_tokens: int | None = None,
    conversation_id: str = "",
    compaction_key: str = "",
    db_path: Path | None = None,
) -> None:
    """Record observed max context and compaction drop thresholds per model (and effort-pooled family).

    Each compaction is counted once: the PostInvocation hook re-reports the same pre-compaction size on every
    turn while the compaction is inside the tail window. Events are keyed on (conversation_id, compaction_key)
    when given, else (conversation_id or model pool, pre-compaction tokens). A ``compaction_key`` starting with
    MANUAL_COMPACTION_KEY_PREFIX (a user-initiated /compact) is never learned as the auto-compaction point.
    """
    if not model or total_context_tokens <= 0:
        return
    pre_tok = int(pre_compaction_tokens) if (pre_compaction_tokens and pre_compaction_tokens >= 50000) else 0
    if str(compaction_key or "").startswith(MANUAL_COMPACTION_KEY_PREFIX):
        # A user /compact can happen at any size: it says nothing about where the model auto-compacts.
        pre_tok = 0
    pool_key = _ceiling_pool_key(model)
    with _open_conn(db_path) as conn:
        if pre_tok > 0:
            scope = conversation_id or f"pool={pool_key or model}"
            event_key = f"{scope}|{compaction_key}" if (conversation_id and compaction_key) else f"{scope}|pre={pre_tok}"
            cur = conn.execute("INSERT OR IGNORE INTO compaction_events (event_key) VALUES (?)", (event_key,))
            if cur.rowcount == 0:
                pre_tok = 0
        comp_inc = 1 if pre_tok > 0 else 0
        _upsert_model_ceiling(conn, model, total_context_tokens, pre_tok, comp_inc)
        if pool_key and pool_key != model:
            _upsert_model_ceiling(conn, pool_key, total_context_tokens, pre_tok, comp_inc)
        conn.commit()


def get_compaction_guides(
    model: str,
    default_ceiling: int,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Return learned median auto-compaction threshold and getting-heavy guide for a model family."""
    pool_key = _ceiling_pool_key(model)
    keys = [k for k in (pool_key, model) if k]
    samples_list: list[int] = []
    comp_samples = 0
    last_pre = 0
    if keys:
        with _open_conn(db_path) as conn:
            for k in keys:
                row = conn.execute(
                    """
                    SELECT last_compaction_pre_tokens, compaction_samples, compaction_history_json
                    FROM model_ceilings WHERE model = ?
                    """,
                    (k,),
                ).fetchone()
                if not row:
                    continue
                last_pre = max(last_pre, int(row[0] or 0))
                comp_samples = max(comp_samples, int(row[1] or 0))
                if row[2]:
                    cand = _json_int_list(row[2])
                    if len(cand) > len(samples_list):
                        samples_list = cand
                if samples_list:
                    break

    observed: int | None = None
    plausible = _plausible_compaction_samples(samples_list, model)
    if plausible:
        s = sorted(plausible)
        mid = len(s) // 2
        observed = s[mid] if len(s) % 2 == 1 else (s[mid - 1] + s[mid]) // 2
    elif not samples_list and comp_samples >= 1 and last_pre > 0 and _plausible_compaction_samples([last_pre], model):
        observed = last_pre

    getting_heavy = int(observed * 0.75) if observed else int(default_ceiling * 0.62)
    return {
        "pool_key": pool_key or model,
        "observed_compaction_tokens": observed,
        "getting_heavy_tokens": getting_heavy,
        "compaction_samples": max(comp_samples, len(samples_list)),
    }


def learned_compaction_ceiling(model: str, default_ceiling: int, db_path: Path | None = None) -> int:
    """Return learned compaction ceiling for a model if empirically observed higher.

    AGY_COMPACTION_CEILING, when set, is authoritative. Otherwise the ceiling rises only on repeated evidence:
    the upper median of >= 2 distinct compactions above the default, or >= MIN_DISTINCT_CEILING_OBSERVATIONS distinct
    context sizes above 1.05x the default (the second-highest is used, so a single spike never sets it).
    """
    if not model:
        return default_ceiling
    env_val = os.environ.get("AGY_COMPACTION_CEILING")
    if env_val is not None:
        try:
            return max(10_000, int(env_val))
        except ValueError:
            pass
    pool_key = _ceiling_pool_key(model)
    keys = [k for k in (pool_key, model) if k]
    row = None
    with _open_conn(db_path) as conn:
        for k in keys:
            row = conn.execute(
                "SELECT compaction_history_json, high_water_json FROM model_ceilings WHERE model = ?",
                (k,),
            ).fetchone()
            if row:
                break
    if not row:
        return default_ceiling
    hist = sorted(_plausible_compaction_samples(_json_int_list(row[0]), model))
    if len(hist) >= 2:
        upper_median = hist[len(hist) // 2]
        if upper_median > default_ceiling:
            return upper_median
    high = sorted(x for x in _json_int_list(row[1]) if x > int(default_ceiling * 1.05))
    if len(high) >= MIN_DISTINCT_CEILING_OBSERVATIONS:
        return high[-2]
    return default_ceiling


def get_session_prefix_state(
    conversation_id: str, db_path: Path | None = None
) -> dict[str, Any] | None:
    """Return the last persisted prefix-cache state (including byte offset/size) for incremental tailing."""
    if not conversation_id:
        return None
    with _open_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT file_size, mtime_ns, session_cost_usd, session_savings_usd,
                   session_cold_penalty_usd, total_inp, total_cached, compaction_count,
                   tail_hash, inode, input_cost_usd, uncached_input_cost_usd, turn_count,
                   cold_skip_pending, totals_version
            FROM session_prefix_cache
            WHERE conversation_id = ?
            """,
            (conversation_id,),
        ).fetchone()
    if not row:
        return None
    return {
        "file_size": int(row[0]),
        "mtime_ns": int(row[1]),
        "session_cost_usd": float(row[2]),
        "session_savings_usd": float(row[3]),
        "session_cold_penalty_usd": float(row[4]),
        "total_inp": int(row[5]),
        "total_cached": int(row[6]),
        "compaction_count": int(row[7]),
        "tail_hash": str(row[8] or ""),
        "inode": int(row[9] or 0),
        "input_cost_usd": float(row[10] or 0.0),
        "uncached_input_cost_usd": float(row[11] or 0.0),
        "turn_count": int(row[12] or 0),
        "cold_skip_pending": bool(row[13]),
        "totals_version": int(row[14] or 0),
    }


def save_cached_session_totals(
    conversation_id: str,
    file_size: int,
    mtime_ns: int,
    totals: dict[str, Any],
    db_path: Path | None = None,
    *,
    tail_hash: str = "",
    inode: int = 0,
) -> None:
    if not conversation_id:
        return
    with _open_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO session_prefix_cache
            (conversation_id, file_size, mtime_ns, session_cost_usd, session_savings_usd,
             session_cold_penalty_usd, total_inp, total_cached, compaction_count, tail_hash, inode,
             input_cost_usd, uncached_input_cost_usd, turn_count, cold_skip_pending, totals_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(conversation_id) DO UPDATE SET
                file_size = excluded.file_size,
                mtime_ns = excluded.mtime_ns,
                session_cost_usd = excluded.session_cost_usd,
                session_savings_usd = excluded.session_savings_usd,
                session_cold_penalty_usd = excluded.session_cold_penalty_usd,
                total_inp = excluded.total_inp,
                total_cached = excluded.total_cached,
                compaction_count = excluded.compaction_count,
                tail_hash = excluded.tail_hash,
                inode = excluded.inode,
                input_cost_usd = excluded.input_cost_usd,
                uncached_input_cost_usd = excluded.uncached_input_cost_usd,
                turn_count = excluded.turn_count,
                cold_skip_pending = excluded.cold_skip_pending,
                totals_version = excluded.totals_version
            """,
            (
                conversation_id,
                int(file_size),
                int(mtime_ns),
                float(totals["session_cost_usd"]),
                float(totals["session_savings_usd"]),
                float(totals["session_cold_penalty_usd"]),
                int(totals["total_inp"]),
                int(totals["total_cached"]),
                int(totals["compaction_count"]),
                str(tail_hash),
                int(inode),
                float(totals.get("input_cost_usd") or 0.0),
                float(totals.get("uncached_input_cost_usd") or 0.0),
                int(totals.get("turn_count") or 0),
                1 if totals.get("cold_skip_pending") else 0,
                SESSION_TOTALS_VERSION,
            ),
        )
        conn.commit()


def get_learned_insights(db_path: Path | None = None) -> dict[str, Any]:
    """Summarize learned model cache efficiency, uncached burn, and adaptive TTLs."""
    with _open_conn(db_path) as conn:
        summary_rows = conn.execute(
            """
            SELECT
                model,
                COUNT(*) AS turns,
                ROUND(AVG(cache_hit_pct), 1) AS avg_cache_hit_pct,
                ROUND(AVG(input_tokens), 0) AS avg_uncached_input,
                SUM(is_cache_miss) AS cache_misses
            FROM turn_telemetry
            GROUP BY model
            ORDER BY turns DESC
            """
        ).fetchall()
        gap_rows = conn.execute(
            """
            SELECT model, inter_turn_gap_s, is_cache_miss
            FROM turn_telemetry
            WHERE inter_turn_gap_s IS NOT NULL AND total_context_tokens >= 20000
            ORDER BY id DESC
            """
        ).fetchall()
        rollup_all_rows = conn.execute(
            """
            SELECT model, COUNT(*), SUM(input_tokens), SUM(cache_read_tokens), SUM(COALESCE(output_tokens, 0))
            FROM turn_telemetry
            GROUP BY model
            """
        ).fetchall()
        rollup_7d_rows = conn.execute(
            """
            SELECT model, COUNT(*), SUM(input_tokens), SUM(cache_read_tokens), SUM(COALESCE(output_tokens, 0))
            FROM turn_telemetry
            WHERE created_at >= datetime('now', '-7 days')
            GROUP BY model
            """
        ).fetchall()
        rollup_24h_rows = conn.execute(
            """
            SELECT model, COUNT(*), SUM(input_tokens), SUM(cache_read_tokens), SUM(COALESCE(output_tokens, 0))
            FROM turn_telemetry
            WHERE created_at >= datetime('now', '-1 day')
            GROUP BY model
            """
        ).fetchall()
        blocks_all = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(est_tokens_saved), 0) FROM guardrail_blocks"
        ).fetchone()
        blocks_7d = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(est_tokens_saved), 0) FROM guardrail_blocks WHERE created_at >= datetime('now', '-7 days')"
        ).fetchone()
        blocks_24h = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(est_tokens_saved), 0) FROM guardrail_blocks WHERE created_at >= datetime('now', '-1 day')"
        ).fetchone()

    def _compute_rollup(rows: list[tuple[Any, ...]]) -> dict[str, Any]:
        turns_sum = 0
        cost_sum = 0.0
        saved_sum = 0.0
        import pricing_and_cost as pc  # noqa: PLC0415 - lazy (hook startup cost)

        for r_model, r_turns, r_inp, r_cached, r_out in rows:
            turns_sum += int(r_turns or 0)
            c_usd, s_usd, _ = pc.estimate_turn_cost(
                str(r_model or ""),
                int(r_inp or 0),
                int(r_cached or 0),
                int(r_out or 0),
                _candidate_antigravity_homes,
            )
            cost_sum += c_usd
            saved_sum += s_usd
        reach = round((cost_sum + saved_sum) / cost_sum, 2) if cost_sum > 0 else 1.0
        return {
            "turns": turns_sum,
            "cost_usd": round(cost_sum, 4),
            "saved_usd": round(saved_sum, 4),
            "quota_reach_multiplier": reach,
        }

    usage_rollups = {
        "all_time": {
            **_compute_rollup(rollup_all_rows),
            "blocks": int(blocks_all[0] or 0) if blocks_all else 0,
            "tokens_blocked": int(blocks_all[1] or 0) if blocks_all else 0,
        },
        "last_7d": {
            **_compute_rollup(rollup_7d_rows),
            "blocks": int(blocks_7d[0] or 0) if blocks_7d else 0,
            "tokens_blocked": int(blocks_7d[1] or 0) if blocks_7d else 0,
        },
        "last_24h": {
            **_compute_rollup(rollup_24h_rows),
            "blocks": int(blocks_24h[0] or 0) if blocks_24h else 0,
            "tokens_blocked": int(blocks_24h[1] or 0) if blocks_24h else 0,
        },
    }

    gaps_by_model: dict[str, list[tuple[float, int]]] = {}
    for g_model, g_val, g_miss in gap_rows:
        bucket = gaps_by_model.setdefault(str(g_model), [])
        if len(bucket) < 200:
            bucket.append((float(g_val), int(g_miss)))

    models: list[dict[str, Any]] = []
    tiering_advisories: list[dict[str, Any]] = []
    for model, turns, avg_hit, avg_uncached, misses in summary_rows:
        hit_pct = float(avg_hit or 0.0)
        uncached_tok = int(avg_uncached or 0)
        turns_int = int(turns)
        models.append(
            {
                "model": model,
                "turns": turns_int,
                "avg_cache_hit_pct": hit_pct,
                "avg_uncached_input_tokens": uncached_tok,
                "cache_misses": int(misses or 0),
                "learned_gap_threshold_s": _compute_gap_threshold(gaps_by_model.get(str(model), [])),
                "durable_ssd_ttl_s": durable_ssd_ttl_s(str(model)),
            }
        )
        low_m = str(model).lower()
        is_medium_or_low = any(k in low_m for k in ("-low", "-medium"))
        is_heavy = any(k in low_m for k in ("high", "xhigh")) or (
            any(k in low_m for k in ("carbon", "neon", "opus")) and not is_medium_or_low
        )
        if is_heavy and turns_int >= 5 and (hit_pct < 60.0 or uncached_tok >= 10000):
            tiering_advisories.append(
                {
                    "model": model,
                    "turns": turns_int,
                    "avg_cache_hit_pct": hit_pct,
                    "avg_uncached_input_tokens": uncached_tok,
                    "kind": "over_tiered",
                    "advisory": (
                        f"Over-tiered / high-burn model '{model}' across {turns_int} turns "
                        f"(cache hit {hit_pct}%, avg uncached {uncached_tok:,} tokens). "
                        "Route routine execution to a lighter model (e.g., Hydrogen/Flash) or Medium thinking."
                    ),
                }
            )

    return {
        "total_recorded_turns": sum(m["turns"] for m in models),
        "models": models,
        "tiering_advisories": tiering_advisories,
        "usage_rollups": usage_rollups,
    }


def queue_pending_warning(
    conversation_id: str,
    category: str,
    message: str,
    db_path: Path | None = None,
) -> None:
    """Queue a warning message for delivery on the next hook invocation (deduplicated)."""
    if not conversation_id or not message:
        return
    cat = category or "general"
    with _open_conn(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO pending_warnings (conversation_id, category, message) VALUES (?, ?, ?)",
            (conversation_id, cat, message),
        )
        conn.commit()


def pop_pending_warnings(
    conversation_id: str,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Retrieve and clear all queued warnings for a conversation."""
    if not conversation_id:
        return []
    with _open_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, category, message, created_at
            FROM pending_warnings
            WHERE conversation_id = ?
            ORDER BY id ASC
            """,
            (conversation_id,),
        ).fetchall()
        if rows:
            ids = [int(r[0]) for r in rows]
            conn.execute(
                "DELETE FROM pending_warnings WHERE id IN (%s)" % ",".join("?" * len(ids)),
                ids,
            )
            conn.commit()
    return [
        {"category": str(cat), "message": str(msg), "created_at": str(ts)}
        for _, cat, msg, ts in rows
    ]


def record_and_check_tool_streak(
    conversation_id: str,
    signature: str,
    db_path: Path | None = None,
) -> int:
    """Record a PreToolUse call signature and return its consecutive streak count."""
    if not conversation_id or not signature:
        return 1
    with _open_conn(db_path) as conn:
        # Take the write lock before reading so parallel PreToolUse calls can't both read the same streak.
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT last_sig, streak FROM tool_call_streaks WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        new_streak = (int(row[1]) + 1) if (row and str(row[0]) == signature) else 1
        conn.execute(
            """
            INSERT INTO tool_call_streaks (conversation_id, last_sig, streak, updated_at)
            VALUES (?, ?, ?, datetime('now'))
            ON CONFLICT(conversation_id) DO UPDATE SET
                last_sig = excluded.last_sig,
                streak = excluded.streak,
                updated_at = datetime('now')
            """,
            (conversation_id, signature, new_streak),
        )
        conn.commit()
    return new_streak


def record_guardrail_block(
    kind: str,
    est_tokens_saved: int = 0,
    db_path: Path | None = None,
) -> None:
    """Record a blocked wasteful/loop tool call for ROI reporting."""
    if not kind:
        return
    with _open_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO guardrail_blocks (kind, est_tokens_saved) VALUES (?, ?)",
            (str(kind), max(0, int(est_tokens_saved))),
        )
        conn.commit()


def get_daily_trends(days: int = 7, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Aggregate local turn telemetry by UTC date for the last N days."""
    with _open_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                substr(created_at, 1, 10) AS day,
                COUNT(*) AS turns,
                SUM(total_context_tokens) AS total_tokens,
                SUM(input_tokens) AS uncached_tokens,
                SUM(cache_read_tokens) AS cache_read_tokens,
                ROUND(AVG(cache_hit_pct), 1) AS avg_cache_hit_pct
            FROM turn_telemetry
            WHERE created_at >= date('now', ?)
            GROUP BY day
            ORDER BY day DESC
            LIMIT ?
            """,
            (f"-{max(0, int(days) - 1)} days", max(1, int(days))),
        ).fetchall()
    return [
        {
            "date": str(day),
            "turns": int(turns or 0),
            "total_tokens": int(total_tok or 0),
            "uncached_tokens": int(uncached or 0),
            "cache_read_tokens": int(cached or 0),
            "avg_cache_hit_pct": float(avg_hit or 0.0),
        }
        for day, turns, total_tok, uncached, cached, avg_hit in rows
    ]


def _empty_period_summary(start_date: str = "", end_date: str = "") -> dict[str, Any]:
    return {
        "start_date": start_date,
        "end_date": end_date,
        "sessions": 0,
        "turns": 0,
        "total_context_tokens": 0,
        "uncached_input_tokens": 0,
        "cache_read_tokens": 0,
        "output_tokens": 0,
        "weighted_burn_tokens": 0,
        "avg_cache_hit_pct": 0.0,
        "cache_misses": 0,
        "estimated_cost_usd": 0.0,
        "cache_savings_usd": 0.0,
    }


def _row_cost_and_savings(
    model: str,
    inp: int,
    cached: int,
    out: int,
    stored_cost: float | None,
    stored_savings: float | None,
) -> tuple[float, float]:
    c = float(stored_cost or 0.0)
    s = float(stored_savings or 0.0)
    if c <= 0.0 and (inp > 0 or cached > 0 or out > 0):
        import pricing_and_cost as pc  # noqa: PLC0415 - lazy (hook startup cost)

        c, s, _ = pc.estimate_turn_cost(model, inp, cached, out, _candidate_antigravity_homes)
    return c, s


def get_weekly_report(days: int = 7, db_path: Path | None = None) -> dict[str, Any]:
    """Generate a usage report over the last `days` (default 7) with previous-period deltas.

    Aggregates persisted `turn_telemetry` rows (computing estimated cost/savings on the fly for
    legacy rows recorded before cost_usd/cache_savings_usd columns were added).
    """
    window = max(1, min(90, int(days)))
    with _open_conn(db_path) as conn:
        bounds = conn.execute(
            "SELECT substr(datetime('now', ?), 1, 10), substr(datetime('now'), 1, 10)",
            (f"-{window} days",),
        ).fetchone()
        cur_start = str(bounds[0]) if bounds and bounds[0] else ""
        cur_end = str(bounds[1]) if bounds and bounds[1] else ""
        prev_bounds = conn.execute(
            "SELECT substr(datetime('now', ?), 1, 10), substr(datetime('now', ?), 1, 10)",
            (f"-{window * 2} days", f"-{window} days"),
        ).fetchone()
        prev_start = str(prev_bounds[0]) if prev_bounds and prev_bounds[0] else ""
        prev_end = str(prev_bounds[1]) if prev_bounds and prev_bounds[1] else ""

        cur_rows = conn.execute(
            """
            SELECT created_at, conversation_id, model, total_context_tokens, input_tokens,
                   cache_read_tokens, cache_hit_pct, is_cache_miss, output_tokens,
                   weighted_burn_tokens, cost_usd, cache_savings_usd
            FROM turn_telemetry
            WHERE created_at >= datetime('now', ?)
            ORDER BY created_at DESC
            """,
            (f"-{window} days",),
        ).fetchall()

        prev_rows = conn.execute(
            """
            SELECT conversation_id, model, total_context_tokens, input_tokens,
                   cache_read_tokens, cache_hit_pct, is_cache_miss, output_tokens,
                   weighted_burn_tokens, cost_usd, cache_savings_usd
            FROM turn_telemetry
            WHERE created_at >= datetime('now', ?) AND created_at < datetime('now', ?)
            """,
            (f"-{window * 2} days", f"-{window} days"),
        ).fetchall()

    cur_summary = _empty_period_summary(cur_start, cur_end)
    cur_convs: set[str] = set()
    cur_hit_sum = 0.0
    daily_map: dict[str, dict[str, Any]] = {}
    daily_convs: dict[str, set[str]] = {}
    model_map: dict[str, dict[str, Any]] = {}
    model_convs: dict[str, set[str]] = {}
    session_map: dict[str, dict[str, Any]] = {}

    for (
        created_at, conv_id, model, total_ctx, inp, cached,
        hit_pct, is_miss, out, wburn, stored_cost, stored_sav,
    ) in cur_rows:
        cid = str(conv_id or "")
        m = str(model or "unknown")
        day = str(created_at or "")[:10]
        t_ctx = max(0, int(total_ctx or 0))
        t_inp = max(0, int(inp or 0))
        t_cached = max(0, int(cached or 0))
        t_out = max(0, int(out or 0))
        t_wburn = max(0, int(wburn or 0))
        t_hit = float(hit_pct or 0.0)
        t_miss = 1 if int(is_miss or 0) else 0
        c_usd, s_usd = _row_cost_and_savings(m, t_inp, t_cached, t_out, stored_cost, stored_sav)

        if cid:
            cur_convs.add(cid)
        cur_summary["turns"] += 1
        cur_summary["total_context_tokens"] += t_ctx
        cur_summary["uncached_input_tokens"] += t_inp
        cur_summary["cache_read_tokens"] += t_cached
        cur_summary["output_tokens"] += t_out
        cur_summary["weighted_burn_tokens"] += t_wburn
        cur_summary["cache_misses"] += t_miss
        cur_summary["estimated_cost_usd"] += c_usd
        cur_summary["cache_savings_usd"] += s_usd
        cur_hit_sum += t_hit

        if day:
            d_rec = daily_map.setdefault(
                day,
                {
                    "date": day,
                    "turns": 0,
                    "sessions": 0,
                    "total_tokens": 0,
                    "uncached_tokens": 0,
                    "cache_read_tokens": 0,
                    "avg_cache_hit_pct": 0.0,
                    "_hit_sum": 0.0,
                    "estimated_cost_usd": 0.0,
                    "cache_savings_usd": 0.0,
                },
            )
            d_rec["turns"] += 1
            d_rec["total_tokens"] += t_ctx
            d_rec["uncached_tokens"] += t_inp
            d_rec["cache_read_tokens"] += t_cached
            d_rec["_hit_sum"] += t_hit
            d_rec["estimated_cost_usd"] += c_usd
            d_rec["cache_savings_usd"] += s_usd
            if cid:
                daily_convs.setdefault(day, set()).add(cid)

        m_rec = model_map.setdefault(
            m,
            {
                "model": m,
                "turns": 0,
                "sessions": 0,
                "avg_cache_hit_pct": 0.0,
                "_hit_sum": 0.0,
                "cache_misses": 0,
                "estimated_cost_usd": 0.0,
                "cache_savings_usd": 0.0,
            },
        )
        m_rec["turns"] += 1
        m_rec["_hit_sum"] += t_hit
        m_rec["cache_misses"] += t_miss
        m_rec["estimated_cost_usd"] += c_usd
        m_rec["cache_savings_usd"] += s_usd
        if cid:
            model_convs.setdefault(m, set()).add(cid)

        if cid:
            s_rec = session_map.setdefault(
                cid,
                {
                    "conversation_id": cid,
                    "turns": 0,
                    "max_context_tokens": 0,
                    "avg_cache_hit_pct": 0.0,
                    "_hit_sum": 0.0,
                    "estimated_cost_usd": 0.0,
                    "cache_savings_usd": 0.0,
                    "last_active": str(created_at or ""),
                },
            )
            s_rec["turns"] += 1
            s_rec["max_context_tokens"] = max(s_rec["max_context_tokens"], t_ctx)
            s_rec["_hit_sum"] += t_hit
            s_rec["estimated_cost_usd"] += c_usd
            s_rec["cache_savings_usd"] += s_usd
            if str(created_at or "") > s_rec["last_active"]:
                s_rec["last_active"] = str(created_at or "")

    cur_summary["sessions"] = len(cur_convs)
    if cur_summary["turns"] > 0:
        cur_summary["avg_cache_hit_pct"] = round(cur_hit_sum / cur_summary["turns"], 1)
    cur_summary["estimated_cost_usd"] = round(cur_summary["estimated_cost_usd"], 4)
    cur_summary["cache_savings_usd"] = round(cur_summary["cache_savings_usd"], 4)

    prev_summary = _empty_period_summary(prev_start, prev_end)
    prev_convs: set[str] = set()
    prev_hit_sum = 0.0
    for (
        conv_id, model, total_ctx, inp, cached,
        hit_pct, is_miss, out, wburn, stored_cost, stored_sav,
    ) in prev_rows:
        cid = str(conv_id or "")
        m = str(model or "unknown")
        t_inp = max(0, int(inp or 0))
        t_cached = max(0, int(cached or 0))
        t_out = max(0, int(out or 0))
        c_usd, s_usd = _row_cost_and_savings(m, t_inp, t_cached, t_out, stored_cost, stored_sav)
        if cid:
            prev_convs.add(cid)
        prev_summary["turns"] += 1
        prev_summary["total_context_tokens"] += max(0, int(total_ctx or 0))
        prev_summary["uncached_input_tokens"] += t_inp
        prev_summary["cache_read_tokens"] += t_cached
        prev_summary["output_tokens"] += t_out
        prev_summary["weighted_burn_tokens"] += max(0, int(wburn or 0))
        prev_summary["cache_misses"] += 1 if int(is_miss or 0) else 0
        prev_summary["estimated_cost_usd"] += c_usd
        prev_summary["cache_savings_usd"] += s_usd
        prev_hit_sum += float(hit_pct or 0.0)

    prev_summary["sessions"] = len(prev_convs)
    if prev_summary["turns"] > 0:
        prev_summary["avg_cache_hit_pct"] = round(prev_hit_sum / prev_summary["turns"], 1)
    prev_summary["estimated_cost_usd"] = round(prev_summary["estimated_cost_usd"], 4)
    prev_summary["cache_savings_usd"] = round(prev_summary["cache_savings_usd"], 4)

    daily_breakdown = []
    for day in sorted(daily_map.keys(), reverse=True):
        d = daily_map[day]
        n = max(1, d["turns"])
        daily_breakdown.append({
            "date": d["date"],
            "turns": d["turns"],
            "sessions": len(daily_convs.get(day, set())),
            "total_tokens": d["total_tokens"],
            "uncached_tokens": d["uncached_tokens"],
            "cache_read_tokens": d["cache_read_tokens"],
            "avg_cache_hit_pct": round(d["_hit_sum"] / n, 1),
            "estimated_cost_usd": round(d["estimated_cost_usd"], 4),
            "cache_savings_usd": round(d["cache_savings_usd"], 4),
        })

    by_model = []
    for m, rec in model_map.items():
        n = max(1, rec["turns"])
        by_model.append({
            "model": m,
            "turns": rec["turns"],
            "sessions": len(model_convs.get(m, set())),
            "avg_cache_hit_pct": round(rec["_hit_sum"] / n, 1),
            "cache_misses": rec["cache_misses"],
            "estimated_cost_usd": round(rec["estimated_cost_usd"], 4),
            "cache_savings_usd": round(rec["cache_savings_usd"], 4),
        })
    by_model.sort(key=lambda r: (-r["turns"], r["model"]))

    top_sessions = []
    for cid, rec in session_map.items():
        n = max(1, rec["turns"])
        top_sessions.append({
            "conversation_id": cid,
            "turns": rec["turns"],
            "max_context_tokens": rec["max_context_tokens"],
            "avg_cache_hit_pct": round(rec["_hit_sum"] / n, 1),
            "estimated_cost_usd": round(rec["estimated_cost_usd"], 4),
            "cache_savings_usd": round(rec["cache_savings_usd"], 4),
            "last_active": rec["last_active"],
        })
    top_sessions.sort(key=lambda r: (-r["estimated_cost_usd"], -r["max_context_tokens"]))
    top_sessions = top_sessions[:5]

    turns_delta = cur_summary["turns"] - prev_summary["turns"]
    turns_pct = (
        round((turns_delta / prev_summary["turns"]) * 100.0, 1)
        if prev_summary["turns"] > 0
        else None
    )
    deltas = {
        "sessions_delta": cur_summary["sessions"] - prev_summary["sessions"],
        "turns_delta": turns_delta,
        "turns_pct_change": turns_pct,
        "cost_delta_usd": round(cur_summary["estimated_cost_usd"] - prev_summary["estimated_cost_usd"], 4),
        "cache_hit_delta_pct": round(cur_summary["avg_cache_hit_pct"] - prev_summary["avg_cache_hit_pct"], 1),
    }

    md_lines = [
        f"## AGY Scope {window}-Day Usage Report ({cur_start} to {cur_end})",
        "",
        f"- **Sessions:** {cur_summary['sessions']} ({deltas['sessions_delta']:+d} vs prior {window}d)",
        f"- **Turns:** {cur_summary['turns']} ({deltas['turns_delta']:+d} vs prior {window}d)",
        f"- **Avg Cache Hit:** {cur_summary['avg_cache_hit_pct']:.1f}% ({deltas['cache_hit_delta_pct']:+.1f} pts vs prior {window}d)",
        f"- **Estimated Cost:** ${cur_summary['estimated_cost_usd']:.4f} ({deltas['cost_delta_usd']:+.4f} vs prior {window}d)",
        f"- **Cache Savings:** ${cur_summary['cache_savings_usd']:.4f}",
        f"- **Cache Misses:** {cur_summary['cache_misses']}",
    ]
    if by_model:
        md_lines.append("")
        md_lines.append("### By Model")
        for m in by_model[:6]:
            md_lines.append(
                f"- `{m['model']}`: {m['turns']} turns across {m['sessions']} session(s) · "
                f"{m['avg_cache_hit_pct']:.1f}% cache hit · ${m['estimated_cost_usd']:.4f} "
                f"(saved ${m['cache_savings_usd']:.4f})"
            )
    if daily_breakdown:
        md_lines.append("")
        md_lines.append("### Daily Breakdown")
        for d in daily_breakdown:
            md_lines.append(
                f"- {d['date']}: {d['turns']} turns ({d['sessions']} sessions) · "
                f"{d['avg_cache_hit_pct']:.1f}% cache · ${d['estimated_cost_usd']:.4f}"
            )

    return {
        "window_days": window,
        "current_period": cur_summary,
        "previous_period": prev_summary,
        "deltas": deltas,
        "daily_breakdown": daily_breakdown,
        "by_model": by_model,
        "top_sessions": top_sessions,
        "markdown": "\n".join(md_lines),
    }
