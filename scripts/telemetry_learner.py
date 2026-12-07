"""Local SQLite telemetry learner for AGY Scope.

Records per-turn (model, context_tokens, cache_hit_pct, inter_turn_gap_s) into
~/.gemini/antigravity-insiders/agy_scope_stats.db and learns:
1. Empirical KV-cache TTL gap threshold per model (when cache-miss rate >= 50%)
2. Model cache-hit & uncached-token efficiency rankings
3. Per-conversation alert milestone cooldowns (prevents turn-by-turn 120K/140K spam)
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pricing_and_cost as pc

import home_paths as hp

DEFAULT_GAP_THRESHOLD_S = 120.0
MIN_SAMPLES_FOR_ADAPTIVE_GAP = 8
DEFAULT_GAP_WARN_COOLDOWN_S = 120.0
_INITIALIZED_DBS: set[str] = set()


def cache_min_floor(model: str) -> int:
    """Return implicit context-cache minimum token threshold per model family."""
    m = (model or "").lower()
    if any(k in m for k in ("hydrogen", "carbon", "argon", "neon", "gemini-4", "gemini-3", "3.8-flash")):
        return 4_096
    if "gemini-2.5" in m:
        return 2_048
    return 15_000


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


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = (db_path or default_db_path()).resolve()
    key = str(path)
    needs_init = key not in _INITIALIZED_DBS or not path.exists()
    if needs_init:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=1.0)
    if needs_init:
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
                    weighted_burn_tokens INTEGER DEFAULT 0
                )
                """
            )
            for _col_def in ("output_tokens INTEGER DEFAULT 0", "weighted_burn_tokens INTEGER DEFAULT 0"):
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
            try:
                conn.execute("ALTER TABLE conversation_milestones ADD COLUMN last_compaction_count INTEGER DEFAULT 0")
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
            if "compaction_history_json" not in mc_cols:
                conn.execute("ALTER TABLE model_ceilings ADD COLUMN compaction_history_json TEXT NOT NULL DEFAULT '[]'")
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
            if "tail_hash" not in existing_cols:
                conn.execute("ALTER TABLE session_prefix_cache ADD COLUMN tail_hash TEXT NOT NULL DEFAULT ''")
            if "inode" not in existing_cols:
                conn.execute("ALTER TABLE session_prefix_cache ADD COLUMN inode INTEGER NOT NULL DEFAULT 0")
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
) -> None:
    """Persist a single turn's token/cache/gap observation."""
    if not conversation_id or total_context_tokens <= 0:
        return
    is_miss = 1 if (cache_read_tokens == 0 and total_context_tokens >= cache_min_floor(model)) else 0
    with _open_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO turn_telemetry
            (conversation_id, model, total_context_tokens, input_tokens, cache_read_tokens, cache_hit_pct, inter_turn_gap_s, is_cache_miss, output_tokens, weighted_burn_tokens)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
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
            ),
        )
        conn.commit()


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
            wt_val = round(max(0, int(inp or 0)) + max(0, int(cached or 0)) * 0.1 + max(0, int(out_tok or 0)) * 4.0)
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
        return {"show_120k": warn_tokens <= total_context_tokens < eof_tokens, "show_140k": total_context_tokens >= eof_tokens}

    with _open_conn(db_path) as conn:
        row = conn.execute(
            "SELECT warned_120k, warned_140k FROM conversation_milestones WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        w120, w140 = (int(row[0]), int(row[1])) if row else (0, 0)

        show_120k = total_context_tokens >= warn_tokens and total_context_tokens < eof_tokens and w120 == 0
        show_140k = total_context_tokens >= eof_tokens and total_context_tokens < urgent_tokens and w140 == 0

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
    m = (model or "").strip().lower()
    if not m:
        return ""
    for sep in ("-", "_"):
        for lvl in ("xhigh", "minimal", "medium", "high", "low"):
            suffix = f"{sep}{lvl}"
            if m.endswith(suffix):
                return m[: -len(suffix)]
    return m


def _upsert_model_ceiling(
    conn: sqlite3.Connection,
    key: str,
    total_context_tokens: int,
    pre_tok: int,
    comp_inc: int,
) -> None:
    history_json = "[]"
    if pre_tok > 0:
        row = conn.execute(
            "SELECT compaction_history_json FROM model_ceilings WHERE model = ?",
            (key,),
        ).fetchone()
        hist: list[int] = []
        if row and row[0]:
            try:
                parsed = json.loads(row[0])
                if isinstance(parsed, list):
                    hist = [int(x) for x in parsed if isinstance(x, (int, float)) and x > 0]
            except Exception:
                hist = []
        hist.append(pre_tok)
        history_json = json.dumps(hist[-20:])

    conn.execute(
        """
        INSERT INTO model_ceilings (
            model, max_observed_tokens, last_compaction_pre_tokens,
            compaction_samples, compaction_history_json, updated_at
        )
        VALUES (?, ?, ?, ?, ?, datetime('now'))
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
            updated_at = datetime('now')
        """,
        (key, int(total_context_tokens), pre_tok, comp_inc, history_json),
    )


def record_model_ceiling_observation(
    model: str,
    total_context_tokens: int,
    *,
    pre_compaction_tokens: int | None = None,
    db_path: Path | None = None,
) -> None:
    """Record observed max context and compaction drop thresholds per model (and effort-pooled family)."""
    if not model or total_context_tokens <= 0:
        return
    pre_tok = int(pre_compaction_tokens) if (pre_compaction_tokens and pre_compaction_tokens >= 50000) else 0
    comp_inc = 1 if pre_tok > 0 else 0
    pool_key = _ceiling_pool_key(model)
    with _open_conn(db_path) as conn:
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
                    try:
                        parsed = json.loads(row[2])
                        if isinstance(parsed, list):
                            cand = [int(x) for x in parsed if isinstance(x, (int, float)) and x > 0]
                            if len(cand) > len(samples_list):
                                samples_list = cand
                    except Exception:
                        pass
                if samples_list:
                    break

    observed: int | None = None
    if samples_list:
        s = sorted(samples_list)
        mid = len(s) // 2
        observed = s[mid] if len(s) % 2 == 1 else (s[mid - 1] + s[mid]) // 2
    elif comp_samples >= 1 and last_pre > 0:
        observed = last_pre

    getting_heavy = int(observed * 0.75) if observed else int(default_ceiling * 0.62)
    return {
        "pool_key": pool_key or model,
        "observed_compaction_tokens": observed,
        "getting_heavy_tokens": getting_heavy,
        "compaction_samples": max(comp_samples, len(samples_list)),
    }


def learned_compaction_ceiling(model: str, default_ceiling: int, db_path: Path | None = None) -> int:
    """Return learned compaction ceiling for a model if empirically observed higher."""
    if not model:
        return default_ceiling
    with _open_conn(db_path) as conn:
        row = conn.execute(
            "SELECT max_observed_tokens, last_compaction_pre_tokens, compaction_samples FROM model_ceilings WHERE model = ?",
            (model,),
        ).fetchone()
    if not row:
        return default_ceiling
    max_obs, last_pre, samples = int(row[0] or 0), int(row[1] or 0), int(row[2] or 0)
    if samples >= 2 and last_pre > default_ceiling:
        return last_pre
    if max_obs > int(default_ceiling * 1.05):
        return max_obs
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
                   tail_hash, inode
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
    }


def get_cached_session_totals(
    conversation_id: str, file_size: int, mtime_ns: int, db_path: Path | None = None
) -> dict[str, Any] | None:
    if not conversation_id:
        return None
    with _open_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT session_cost_usd, session_savings_usd, session_cold_penalty_usd,
                   total_inp, total_cached, compaction_count
            FROM session_prefix_cache
            WHERE conversation_id = ? AND file_size = ? AND mtime_ns = ?
            """,
            (conversation_id, int(file_size), int(mtime_ns)),
        ).fetchone()
    if not row:
        return None
    return {
        "session_cost_usd": float(row[0]),
        "session_savings_usd": float(row[1]),
        "session_cold_penalty_usd": float(row[2]),
        "total_inp": int(row[3]),
        "total_cached": int(row[4]),
        "compaction_count": int(row[5]),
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
             session_cold_penalty_usd, total_inp, total_cached, compaction_count, tail_hash, inode)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                inode = excluded.inode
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
        blocks_24h = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(est_tokens_saved), 0) FROM guardrail_blocks WHERE created_at >= datetime('now', '-1 day')"
        ).fetchone()

    def _compute_rollup(rows: list[tuple[Any, ...]]) -> dict[str, Any]:
        turns_sum = 0
        cost_sum = 0.0
        saved_sum = 0.0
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
            WHERE created_at >= datetime('now', ?)
            GROUP BY day
            ORDER BY day DESC
            LIMIT ?
            """,
            (f"-{max(1, int(days))} days", max(1, int(days))),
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
