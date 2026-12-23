#!/usr/bin/env bash
# Install the autonomous-operator skill into your Hermes skills directory.
# Safe to re-run (idempotent). Does NOT touch your config.yaml automatically —
# it prints the exact merge step so you stay in control of approvals/network.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
SKILLS_DIR="$HERMES_HOME/skills/bugbounty"
DST="$SKILLS_DIR/autonomous-operator"

# The three skills this package ships. Only these are (re)installed, so your
# OWN existing skills under ~/.hermes/skills/bugbounty/ are never touched.
SKILLS="autonomous-operator finding-validation finding-audit"

echo ">> Hermes home:   $HERMES_HOME"
echo ">> Skills dir:    $SKILLS_DIR"

mkdir -p "$SKILLS_DIR"
for s in $SKILLS; do
  src="$HERE/skills/bugbounty/$s"
  if [ ! -d "$src" ]; then
    echo "!! source skill not found at $src" >&2
    exit 1
  fi
  rm -rf "$SKILLS_DIR/$s"           # replace this skill only
  cp -R "$src" "$SKILLS_DIR/"
  echo "   installed $s"
done
chmod +x "$DST/scripts/"*.sh "$DST/scripts/"*.py 2>/dev/null || true

echo ">> Installed. Verifying engine..."
if command -v python3 >/dev/null 2>&1; then
  python3 "$DST/scripts/bb.py" --help >/dev/null && echo "   bb.py OK"
else
  echo "!! python3 not found on PATH — the engine needs it." >&2
fi

cat <<EOF

Next steps
----------
1) Merge the unattended config into your Hermes config:
     less "$HERE/config/hermes-autonomous.config.yaml"
     \$EDITOR "$HERMES_HOME/config.yaml"      # merge the keys by hand
   (Key ones: approvals.cron_mode/unattended_mode/single_query_mode = approve,
    and terminal.backend: docker for a safe sandbox.)

2) Tell Hermes about the skill (if it doesn't auto-index):
     hermes skills list | grep autonomous-operator  || hermes skills check

3) Create your first engagement and fill the scope:
     python3 "$DST/scripts/bb.py" init <program>
     \$EDITOR "$HERMES_HOME/bugbounty/engagements/<program>/scope.yaml"
     python3 "$DST/scripts/bb.py" scope-show <program>    # verify the parse

4) Launch it. See docs/RUNBOOK.md. Quick start (cron, survives reboots):
     hermes gateway install
     hermes cron create "every 10m" \\
       "Advance the autonomous bug-bounty engagement for program <program> by one step per the autonomous-operator skill. Never ask questions; pick safe in-scope defaults and log them." \\
       --skill autonomous-operator --name "bb-<program>"

EOF
echo ">> Done."
