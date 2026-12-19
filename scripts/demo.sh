#!/usr/bin/env bash
# Watchable demo: start everything, open the dashboard, run a slowed-down simulation with attacks.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
"$ROOT/scripts/start_all.sh"
command -v open >/dev/null && open "http://127.0.0.1:4000" || true
cd "$ROOT/robots"
.venv/bin/python run_simulation.py --rounds 10 --step-delay 0.06 --tamper robot-2:3 --malicious robot-4 "$@"
.venv/bin/python verify_audit.py
