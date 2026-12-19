#!/usr/bin/env bash
# Stop Hardhat (:8545), IPFS (:5001) and the backend (:4000).
for port in 4000 5001 8545; do
  pids=$(lsof -ti "tcp:$port" -sTCP:LISTEN 2>/dev/null || true)
  if [ -n "$pids" ]; then kill $pids 2>/dev/null && echo "stopped :$port ($pids)"; fi
done
