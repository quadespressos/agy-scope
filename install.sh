#!/usr/bin/env bash
set -euo pipefail

if [ -z "${HOME:-}" ] || [ "$HOME" = "/" ]; then
  echo "ERROR: HOME is unset or '/'; refusing to run." >&2
  exit 1
fi

REPO_URL="${AGY_SCOPE_REPO:-https://github.com/quadespressos/agy-scope.git}"
TARGET_DIR="${HOME}/.gemini/config/plugins/agy-scope"
LEGACY_DIR="${HOME}/.gemini/config/plugins/antigravity-context-guard"

# Antigravity data directories where AGY Scope keeps its local stats/state files.
data_dirs() {
  if [ -n "${ANTIGRAVITY_HOME:-}" ]; then
    echo "$ANTIGRAVITY_HOME"
  fi
  echo "${HOME}/.gemini/antigravity-insiders"
  echo "${HOME}/.gemini/antigravity"
}

# Directory holding the scrubbed error ring buffer written by scripts/diagnostics.py.
diag_dir() {
  if [ -n "${AGY_SCOPE_TELEMETRY_DIR:-}" ]; then
    echo "$AGY_SCOPE_TELEMETRY_DIR"
  else
    echo "${HOME}/.agy-scope"
  fi
}

# Print (one per line) the agy_scope_* data files that exist in the Antigravity home(s), plus
# the diagnostics error log. Only regular files (never symlinks or directories) are listed.
list_data_files() {
  local d f
  while IFS= read -r d; do
    [ -d "$d" ] || continue
    for f in "$d"/agy_scope_* \
             "$d"/inflight_tools.json "$d"/inflight_tools.json.lock \
             "$d"/tool_timings.jsonl "$d"/tool_timings.jsonl.lock \
             "$d"/pre_invocation_dedup.json "$d"/pre_invocation_dedup.json.lock; do
      if [ -f "$f" ] && [ ! -L "$f" ]; then echo "$f"; fi
    done
    # Antigravity's per-plugin data dir (stats DB, UI prefs) belongs to AGY Scope alone.
    if [ -d "$d/plugin_data/agy-scope" ] && [ ! -L "$d/plugin_data/agy-scope" ]; then
      for f in "$d"/plugin_data/agy-scope/*; do
        if [ -f "$f" ] && [ ! -L "$f" ]; then echo "$f"; fi
      done
    fi
  done < <(data_dirs | awk '!seen[$0]++')
  d="$(diag_dir)"
  if [ -d "$d" ]; then
    for f in "$d"/recent_errors.json "$d"/recent_errors.json.lock "$d"/agy_err_*.tmp; do
      if [ -f "$f" ] && [ ! -L "$f" ]; then echo "$f"; fi
    done
  fi
  return 0
}

# Print the version from plugin.json (or "unknown").
plugin_version() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("version", "unknown"))' \
    "$1/plugin.json" 2>/dev/null || echo "unknown"
}

usage() {
  echo "Usage: $0 [--uninstall [--purge-data]]"
  echo "  Install or update AGY Scope into $TARGET_DIR."
  echo "  --uninstall   Remove $TARGET_DIR."
  echo "  --purge-data  With --uninstall, also delete AGY Scope's local agy_scope_* stats/state"
  echo "                files (SQLite DB + JSON) from the Antigravity home directory and its"
  echo "                diagnostics error log (~/.agy-scope/recent_errors.json)."
}

UNINSTALL=0
PURGE=0
for arg in "$@"; do
  case "$arg" in
    --uninstall) UNINSTALL=1 ;;
    --purge-data) PURGE=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 1 ;;
  esac
done
if [ "$PURGE" = "1" ] && [ "$UNINSTALL" = "0" ]; then
  echo "ERROR: --purge-data is only valid together with --uninstall." >&2
  usage >&2
  exit 1
fi

if [ "$UNINSTALL" = "1" ]; then
  if [ -L "$TARGET_DIR" ]; then
    # A symlinked (developer) checkout: remove only the link, never the linked repository.
    echo "Removing AGY Scope link $TARGET_DIR (linked checkout left untouched)..."
    rm -f -- "$TARGET_DIR"
    echo "AGY Scope uninstalled."
  elif [ -e "$TARGET_DIR" ]; then
    echo "Removing AGY Scope from $TARGET_DIR..."
    rm -rf -- "$TARGET_DIR"
    echo "AGY Scope uninstalled."
  else
    echo "AGY Scope is not installed at $TARGET_DIR."
  fi
  DATA_FILES="$(list_data_files)"
  if [ -n "$DATA_FILES" ]; then
    if [ "$PURGE" = "1" ]; then
      echo "Removing AGY Scope data files:"
      while IFS= read -r f; do
        echo "  $f"
        rm -f -- "$f"
      done <<< "$DATA_FILES"
      if [ -z "${AGY_SCOPE_TELEMETRY_DIR:-}" ]; then
        rmdir -- "${HOME}/.agy-scope" 2>/dev/null || true  # only if now empty
      fi
      while IFS= read -r d; do
        rmdir -- "$d/plugin_data/agy-scope" 2>/dev/null || true  # only if now empty
      done < <(data_dirs | awk '!seen[$0]++')
    else
      echo ""
      echo "AGY Scope's local stats/state files were kept:"
      while IFS= read -r f; do echo "  $f"; done <<< "$DATA_FILES"
      echo "Re-run with '--uninstall --purge-data' to delete them."
    fi
  fi
  echo "Next step: Restart Antigravity (or remove AGY Scope in Customizations -> Installed)."
  exit 0
fi

if ! command -v git >/dev/null 2>&1; then
  echo "ERROR: git not found on PATH. Install git and re-run." >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: python3 not found on PATH. Install Python 3.10+ and re-run." >&2
  exit 1
fi

if ! python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"; then
  PY_VER="$(python3 -c 'import platform; print(platform.python_version())' 2>/dev/null || echo 'unknown')"
  echo "ERROR: Python 3.10+ is required (found Python ${PY_VER}). Upgrade Python and re-run." >&2
  exit 1
fi

mkdir -p "$(dirname "$TARGET_DIR")"

if [ -L "$TARGET_DIR" ]; then
  echo "AGY Scope at $TARGET_DIR is a symlink to $(readlink "$TARGET_DIR") (developer checkout); not updating it. Running doctor..."
elif [ -d "$TARGET_DIR/.git" ]; then
  echo "Updating existing AGY Scope install at $TARGET_DIR..."
  OLD_VERSION="$(plugin_version "$TARGET_DIR")"
  git -C "$TARGET_DIR" pull --ff-only
  NEW_VERSION="$(plugin_version "$TARGET_DIR")"
  if [ "$OLD_VERSION" != "$NEW_VERSION" ]; then
    echo "Updated AGY Scope v$OLD_VERSION -> v$NEW_VERSION. What changed: $TARGET_DIR/CHANGELOG.md"
  else
    echo "AGY Scope is up to date (v$NEW_VERSION)."
  fi
elif [ -e "$TARGET_DIR" ]; then
  echo "AGY Scope already exists at $TARGET_DIR (not a git clone); running doctor..."
else
  echo "Installing AGY Scope into $TARGET_DIR..."
  git clone --depth 1 "$REPO_URL" "$TARGET_DIR"
fi

if [ -e "$LEGACY_DIR" ]; then
  echo ""
  echo "WARNING: Legacy plugin detected at $LEGACY_DIR."
  echo "  Disable 'antigravity-context-guard' in Customizations -> Installed or remove"
  echo "  $LEGACY_DIR so duplicate lifecycle hooks do not fire."
  echo ""
fi

DOCTOR_RC=0
python3 "$TARGET_DIR/scripts/doctor.py" || DOCTOR_RC=$?

echo ""
if [ "$DOCTOR_RC" -ne 0 ]; then
  echo "WARNING: AGY Scope doctor reported failures (exit $DOCTOR_RC); see the [FAIL] lines above."
fi
echo "Next step: Restart Antigravity (or toggle AGY Scope in Customizations -> Installed)."
echo "Tip: Run 'python3 $TARGET_DIR/scripts/transcript_metrics.py --roi' for your 7-day cache ROI report."
exit "$DOCTOR_RC"
