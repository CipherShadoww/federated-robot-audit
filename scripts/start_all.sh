#!/usr/bin/env bash
# Start the whole stack: Hardhat node -> IPFS (Kubo) -> deploy contract -> Node backend (serves dashboard).
# Every run deploys a FRESH contract (a new, empty audit log); the backend switches to it automatically.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOGS="$ROOT/logs"; mkdir -p "$LOGS" "$ROOT/data"
NUM_ROBOTS="${NUM_ROBOTS:-5}"
IPFS_BIN="$ROOT/ipfs/node_modules/kubo/kubo/ipfs"
export IPFS_PATH="$ROOT/ipfs/.ipfs"

up()   { nc -z 127.0.0.1 "$1" >/dev/null 2>&1; }
wait_port() { for _ in $(seq 1 120); do up "$1" && return 0; sleep 0.5; done; echo "✗ port $1 did not open (see $LOGS)"; exit 1; }

echo "▸ 1/4 Ethereum node (Hardhat, chainId 31337) on :8545"
if up 8545; then echo "  already running"; else
  (cd "$ROOT/contracts" && nohup npx hardhat node > "$LOGS/hardhat.log" 2>&1 < /dev/null & disown)
  wait_port 8545; echo "  started (log: logs/hardhat.log)"
fi

echo "▸ 2/4 IPFS node (Kubo) API on :5001"
if up 5001; then echo "  already running"; elif [ -x "$IPFS_BIN" ]; then
  if [ ! -d "$IPFS_PATH" ]; then
    "$IPFS_BIN" init --empty-repo > "$LOGS/ipfs-init.log" 2>&1
    "$IPFS_BIN" config Addresses.API /ip4/127.0.0.1/tcp/5001
    "$IPFS_BIN" config Addresses.Gateway /ip4/127.0.0.1/tcp/8089
    "$IPFS_BIN" config --json Addresses.Swarm '["/ip4/127.0.0.1/tcp/4011"]'
    "$IPFS_BIN" bootstrap rm --all > /dev/null
  fi
  # --offline: a private local node (no public DHT); add/cat/pin work exactly the same.
  (nohup "$IPFS_BIN" daemon --offline > "$LOGS/ipfs.log" 2>&1 < /dev/null & disown)
  wait_port 5001; echo "  started (repo: ipfs/.ipfs, log: logs/ipfs.log)"
else
  echo "  Kubo not installed (cd ipfs && npm install) → simulator falls back to local content-addressed store"
fi

echo "▸ 3/4 Deploy RobotAuditLog + register $NUM_ROBOTS robots"
(cd "$ROOT/contracts" && NUM_ROBOTS="$NUM_ROBOTS" npx hardhat run scripts/deploy.js --network localhost | sed 's/^/  /')

echo "▸ 4/4 Backend + dashboard on :4000"
[ -d "$ROOT/dashboard/dist" ] || (cd "$ROOT/dashboard" && npx vite build > "$LOGS/vite-build.log" 2>&1)
if up 4000; then echo "  already running (picks up the new deployment automatically)"; else
  (cd "$ROOT/backend" && nohup node server.js > "$LOGS/backend.log" 2>&1 < /dev/null & disown)
  wait_port 4000; echo "  started (log: logs/backend.log)"
fi
echo
echo "Dashboard: http://127.0.0.1:4000"
echo "Next:      cd robots && .venv/bin/python run_simulation.py --step-delay 0.05"
