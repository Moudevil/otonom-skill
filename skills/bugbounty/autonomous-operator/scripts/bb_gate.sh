#!/usr/bin/env bash
# Deterministic "/goal gate" for an engagement. Exit 0 only when the engagement
# is genuinely complete; otherwise exit 1 with a reason that the goal loop will
# feed back as the next prompt. Usage: bb_gate.sh <program> [--root DIR]
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$here/bb.py" gate "$@"
