#!/usr/bin/env bash
# Full end-to-end test. Runs every layer and three scenarios on fresh contracts:
#   A. individual logging + in-transit tampering + a poisoning robot (defended)
#   B. Merkle-batched logging (gas comparison)
#   C. poisoning with defences OFF (shows why robust aggregation matters)
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/robots/.venv/bin/python"
OUT="$ROOT/data/e2e"; mkdir -p "$OUT"
FAIL=0
step() { echo; echo "══════════ $* ══════════"; }
check() { if [ "$1" -eq 0 ]; then echo "→ PASS: $2"; else echo "→ FAIL: $2"; FAIL=$((FAIL+1)); fi; }

step "0. unit tests (Solidity + Python)"
(cd "$ROOT/contracts" && npx hardhat test 2>&1 | tail -16); check ${PIPESTATUS[0]} "contract tests"
(cd "$ROOT/robots" && "$PY" -m pytest -q tests 2>&1 | tail -3); check ${PIPESTATUS[0]} "python tests"

step "1. start stack (fresh contract)"
"$ROOT/scripts/start_all.sh"; check $? "stack started"

step "2. IPFS: Kubo CIDs == locally computed CIDs"
(cd "$ROOT/robots" && "$PY" e2e_checks.py ipfs); check $? "ipfs CID agreement"

step "3. scenario A: 5 robots, 8 rounds, tamper robot-2 @ round 3, poisoning robot-4, FedAvg + norm screen"
(cd "$ROOT/robots" && "$PY" run_simulation.py --rounds 8 --tamper robot-2:3 --malicious robot-4 --summary "$OUT/A_summary.json"); check $? "simulation A"
(cd "$ROOT/robots" && "$PY" verify_audit.py --out "$OUT/A_audit.json"); check $? "independent audit A"
cp "$OUT/A_audit.json" "$ROOT/data/audit_report.json"; cp "$OUT/A_summary.json" "$ROOT/data/run_summary.json"
(cd "$ROOT/robots" && "$PY" e2e_checks.py api); check $? "dashboard index == chain"
node "$ROOT/scripts/check_socket.cjs"; check $? "websocket push"

step "4. attack demos: edited database, rogue model, stolen key"
(cd "$ROOT/robots" && "$PY" tamper_demo.py); check $? "tamper demos"
(cd "$ROOT/robots" && "$PY" verify_audit.py --out "$OUT/A_audit_after_demos.json" | tail -4); check ${PIPESTATUS[0]} "audit after demos (warn, not fail)"

step "5. scenario B: Merkle-batched decision logging (fresh contract)"
"$ROOT/scripts/start_all.sh" > /dev/null
(cd "$ROOT/robots" && "$PY" run_simulation.py --rounds 4 --log-mode batch --summary "$OUT/B_summary.json" | tail -9); check ${PIPESTATUS[0]} "simulation B"
(cd "$ROOT/robots" && "$PY" verify_audit.py --out "$OUT/B_audit.json"); check $? "independent audit B (incl. on-chain Merkle proof)"

step "6. scenario C: poisoning robot with defences OFF (fresh contract)"
"$ROOT/scripts/start_all.sh" > /dev/null
(cd "$ROOT/robots" && "$PY" run_simulation.py --rounds 8 --malicious robot-4 --no-norm-screen --summary "$OUT/C_summary.json" | tail -9); check ${PIPESTATUS[0]} "simulation C"

step "7. re-deploy scenario A for the dashboard"
"$ROOT/scripts/start_all.sh" > /dev/null
(cd "$ROOT/robots" && "$PY" run_simulation.py --rounds 8 --tamper robot-2:3 --malicious robot-4 > /dev/null && "$PY" verify_audit.py > /dev/null); check $? "dashboard scenario loaded"

step "RESULT"
"$PY" - "$OUT" <<'PYEOF'
import json, sys, pathlib
out = pathlib.Path(sys.argv[1])
A, B, C = (json.loads((out / f"{k}_summary.json").read_text()) for k in "ABC")
lo = A["local_only_accuracy"]
print(f"A  federated {A['final_accuracy']:.1%} | centralized {A['centralized_accuracy']:.1%} | local-only mean {sum(lo.values())/len(lo):.1%} (worst {min(lo.values()):.1%})")
print(f"A  {A['decisions_logged']} decisions individually logged, {A['gas_per_decision']} gas each")
print(f"B  {B['decisions_logged']} decisions in Merkle batches, {B['gas_per_decision']} gas each  → {A['gas_per_decision']/B['gas_per_decision']:.1f}x cheaper")
print(f"C  poisoning, no defence: final {C['final_accuracy']:.1%} (vs {A['final_accuracy']:.1%} defended)")
PYEOF
echo
if [ "$FAIL" -eq 0 ]; then echo "E2E: ALL CHECKS PASSED"; else echo "E2E: $FAIL CHECK(S) FAILED"; fi
echo "Stack left running → http://127.0.0.1:4000   (scripts/stop_all.sh to stop)"
exit $FAIL
