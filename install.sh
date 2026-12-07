#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${AGY_SCOPE_REPO:-https://github.com/quadespressos/agy-scope.git}"
TARGET_DIR="${HOME}/.gemini/config/plugins/agy-scope"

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

if command -v python3 >/dev/null 2>&1; then
  python3 "$TARGET_DIR/scripts/doctor.py"
else
  echo "WARNING: python3 not found on PATH. Install Python 3.10+ and re-run: python3 $TARGET_DIR/scripts/doctor.py"
fi

echo ""
echo "Next step: Restart Antigravity (or toggle AGY Scope in Customizations -> Installed)."
echo "Tip: Run 'python3 $TARGET_DIR/scripts/transcript_metrics.py --roi' for your 7-day cache ROI report."
