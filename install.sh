#!/usr/bin/env bash
set -euo pipefail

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

# Print (one per line) the agy_scope_* data files that exist in the Antigravity home(s).
list_data_files() {
  local d f
  while IFS= read -r d; do
    [ -d "$d" ] || continue
    for f in "$d"/agy_scope_*; do
      [ -f "$f" ] && echo "$f"
    done
  done < <(data_dirs | awk '!seen[$0]++')
  return 0
}

usage() {
  echo "Usage: $0 [--uninstall [--purge-data]]"
  echo "  Install or update AGY Scope into $TARGET_DIR."
  echo "  --uninstall   Remove $TARGET_DIR."
  echo "  --purge-data  With --uninstall, also delete AGY Scope's local agy_scope_* stats/state"
  echo "                files (SQLite DB + JSON) from the Antigravity home directory."
}

if [ "${1:-}" = "--uninstall" ]; then
  PURGE=0
  if [ "${2:-}" = "--purge-data" ]; then
    PURGE=1
  elif [ -n "${2:-}" ]; then
    usage >&2
    exit 1
  fi
  if [ -e "$TARGET_DIR" ]; then
    echo "Removing AGY Scope from $TARGET_DIR..."
    rm -rf "$TARGET_DIR"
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

if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then
  usage
  exit 0
fi

if [ -n "${1:-}" ]; then
  usage >&2
  exit 1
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

if [ -d "$TARGET_DIR/.git" ]; then
  echo "Updating existing AGY Scope install at $TARGET_DIR..."
  git -C "$TARGET_DIR" pull --ff-only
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

python3 "$TARGET_DIR/scripts/doctor.py"

echo ""
echo "Next step: Restart Antigravity (or toggle AGY Scope in Customizations -> Installed)."
echo "Tip: Run 'python3 $TARGET_DIR/scripts/transcript_metrics.py --roi' for your 7-day cache ROI report."
