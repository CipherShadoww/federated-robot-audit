#!/usr/bin/env bash
# One-time install of every component.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
(cd "$ROOT/contracts" && npm install)
(cd "$ROOT/backend" && npm install)
(cd "$ROOT/dashboard" && npm install && npx vite build)
(cd "$ROOT/ipfs" && npm install)   # downloads the Kubo (go-ipfs) binary into ipfs/node_modules
cd "$ROOT/robots"
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
echo "setup done → scripts/start_all.sh"
