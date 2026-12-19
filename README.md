# Federated Multi-Robot Learning with Tamper-Evident Audit Logs

A fleet of simulated robots learns one shared driving policy with **federated learning**. Raw sensor
data never leaves a robot. Every model update, every global model version and every robot decision is
committed to an **Ethereum smart contract**, signed by the robot that made it. The model weights and
decision batches live on **IPFS**. A **Node.js + React** dashboard shows the whole fleet live over
**WebSockets**, and an independent **auditor** re-verifies everything from the chain and IPFS alone.

```
 ┌──────────────── Robot k (Python) ────────────────┐
 │ sensors ─► local MLP (inference) ─► action        │   5 robots, each in its own arena
 │   └► labelled local data ─► train E epochs ─► w_k │   with its own situation mix (non-IID)
 │      h_k = SHA-256(canonical(w_k))                │
 └──────┬──────────────────────────┬─────────────────┘
        │ add w_k → CID            │ signed txs (robot's own key):
        ▼                          │   submitUpdate(base, h_k, cid_k, n_k)
   ┌──────────┐                    │   logDecision(modelHash, trigger, action, sensorDigest)
   │   IPFS   │                    │   or anchorDecisionBatch(merkleRoot, count, cid)
   │  (Kubo)  │              ┌─────▼──────────────────────┐    eth_getLogs    ┌───────────────┐  Socket.IO  ┌──────────┐
   └────┬─────┘              │ RobotAuditLog.sol (Hardhat)│ ────────────────► │ Node backend  │ ──────────► │ React UI │
        │ cat cid_k          └─────▲──────────────────────┘                   │ indexer + API │  (WebSocket)└──────────┘
        ▼                          │ recordVerification / publishGlobal       └───────────────┘
   ┌───────────────────────────────┴──────────┐                                     ▲ telemetry (positions, off-chain)
   │ Coordinator: re-hash == on-chain h_k ?    │
   │ norm screen → FedAvg → evaluate → publish │        verify_audit.py: replays everything from chain + IPFS
   └───────────────────────────────────────────┘
```

## Results (from `scripts/e2e_test.sh`)

| What | Result |
|---|---|
| Federated model, 8 rounds, test arenas never seen | **92.6%** accuracy |
| Same robots, each trained **alone** (no federation) | 81.4% mean; the specialists reach only 69.8–88.7% |
| Centralized (all raw data pooled; privacy-violating reference) | 95.9% |
| Update altered between robot and IPFS (`--tamper robot-2:3`) | **detected** (hash mismatch), rejected on-chain |
| Poisoning robot (`--malicious robot-4`) with the norm screen | rejected in all 8 rounds; model still 92.6% |
| Same poisoning attack, defences **off** | model collapses to **25.4%** |
| Gas per decision, logged individually | 36,498 |
| Gas per decision, Merkle-batched (25 per batch) | 3,333 (**11× cheaper**) |
| Independent audit | 1,000 decisions, 0 sequence gaps; 8/8 aggregations replayed bit-for-bit |
| Tests | 8 Solidity tests, 33 Python tests, end-to-end suite: all pass |

## Folder layout

| Path | What it is |
|---|---|
| `contracts/contracts/RobotAuditLog.sol` | The audit-log smart contract (Solidity 0.8.24) |
| `contracts/test/RobotAuditLog.test.js` | Contract tests (Hardhat, Mocha/Chai, ethers.js) |
| `contracts/scripts/deploy.js` | Deploys the contract, registers robots, writes `deployments/localhost.json` |
| `robots/fedrobots/env.py` | Arena, ray-cast sensors, expert teacher, motion, per-robot situation mixes |
| `robots/fedrobots/model.py` | NumPy MLP (8→32→4), SGD training, canonical weight file format |
| `robots/fedrobots/fingerprint.py` | SHA-256 fingerprint of canonical weights; sensor digests |
| `robots/fedrobots/fl.py` | FedAvg, trimmed mean, coordinate median, norm-outlier screen |
| `robots/fedrobots/merkle.py` | Merkle tree with domain separation (matches the contract) |
| `robots/fedrobots/ipfs.py` | Kubo HTTP client + CIDv1 computation (+ local fallback store) |
| `robots/fedrobots/chain.py` | web3.py client; per-robot signing; async audit logger with retries |
| `robots/fedrobots/robot.py` | A robot: sync, sense→infer→act, log, train, submit |
| `robots/fedrobots/coordinator.py` | Aggregator: verify, screen, aggregate, evaluate, publish |
| `robots/run_simulation.py` | Runs the fleet (CLI flags for attacks and modes) |
| `robots/verify_audit.py` | Independent auditor (chain + IPFS only) |
| `robots/tamper_demo.py` | Three attack demos: edited database, rogue model, stolen key |
| `backend/server.js` | Node.js indexer + REST API + Socket.IO + serves the dashboard |
| `dashboard/src/` | React dashboard (Vite) |
| `ipfs/` | Project-local Kubo (IPFS) binary via npm; repo in `ipfs/.ipfs` |
| `scripts/` | `setup.sh`, `start_all.sh`, `stop_all.sh`, `demo.sh`, `e2e_test.sh` |

## Run it

```bash
scripts/setup.sh          # one-time: npm installs, Kubo binary, Python 3.12 venv (uv)
scripts/demo.sh           # starts everything, opens http://127.0.0.1:4000, runs a slowed fleet with attacks
scripts/e2e_test.sh       # the full test suite (≈1–2 min); leaves the stack running
scripts/stop_all.sh
```

Manual control:
```bash
scripts/start_all.sh                                  # Hardhat :8545, IPFS :5001, deploy, backend :4000
cd robots
.venv/bin/python run_simulation.py --step-delay 0.05  # watch it on the dashboard
.venv/bin/python run_simulation.py --tamper robot-2:3 --malicious robot-4
.venv/bin/python run_simulation.py --log-mode batch
.venv/bin/python run_simulation.py --malicious robot-4 --no-norm-screen   # see poisoning succeed
.venv/bin/python run_simulation.py --aggregator trimmed_mean
.venv/bin/python verify_audit.py
.venv/bin/python tamper_demo.py
```
Every `start_all.sh` deploys a **fresh** contract (a new, empty audit log), and the backend switches to it automatically.

## What happens in one round

1. Each robot reads `latestVersion`, `globalModelHash` and `globalModelCid` from the contract, downloads the
   model from IPFS, and **refuses it unless its SHA-256 fingerprint equals the on-chain hash**.
2. **Sense → infer → act** for 25 steps. Each decision is logged with the robot's own key:
   `logDecision(modelHash, trigger, action, sensorDigest)`. The contract assigns a per-robot sequence number
   and flags whether `modelHash` is an official model. Logging runs on a background thread, so the control
   loop never waits for the chain.
3. The robot labels the states it visited (expert teacher, DAgger-style) plus extra samples from its own
   arena, then trains 5 local epochs.
4. It fingerprints the new weights, adds them to IPFS (getting a CID), and calls
   `submitUpdate(baseVersion, hash, cid, numSamples)`.
5. The coordinator reads the submissions from the chain, fetches each CID, **re-hashes it** (mismatch →
   reject), screens out norm outliers (likely poisoning), and records every verdict with `recordVerification`.
6. **FedAvg** over the accepted updates (`w = Σ n_k/n · w_k`). It evaluates on held-out arenas, then
   publishes the new model with `publishGlobal(hash, cid, accuracyBps, numUpdates)`. The model file on IPFS
   lists its exact inputs and aggregation rule, so anyone can recompute it.

## The contract (`RobotAuditLog.sol`)

| Function | Who | Purpose |
|---|---|---|
| `registerRobot(addr, name)` / `deactivateRobot(addr, reason)` | owner | allowlist; revocation for stolen keys |
| `publishGlobal(hash, cid, accuracyBps, numUpdates)` | owner | new global model version; marks the hash official |
| `submitUpdate(baseVersion, hash, cid, numSamples)` | robot | commit to an update (one per round, latest version only) |
| `recordVerification(robot, baseVersion, accepted, reason)` | owner | the aggregator's verdict, on the record |
| `logDecision(modelHash, trigger, action, sensorDigest)` | robot | one decision; on-chain sequence number + official-model flag |
| `anchorDecisionBatch(root, count, cid)` | robot | scalable mode: one Merkle root per batch |
| `verifyDecisionInclusion(batchId, leaf, proof, leftBits)` | anyone | on-chain Merkle proof check |

Design choices:
- **Events for records, storage only for what the contract checks** (allowlist, official hashes,
  one-update-per-round). Events cost about 10× less than storage.
- **No update/delete functions**: append-only by construction.
- **Custom errors** instead of revert strings, for lower gas and typed failures.
- The **Merkle tree** uses `0x00`/`0x01` prefixes for leaves vs nodes, which stops second-preimage tricks.

## What the auditor checks (`verify_audit.py`)
1. Every block's `parentHash` links to the previous block.
2. Every global model's bytes hash to its CID, and its weights hash to the on-chain fingerprint.
3. Every aggregation, **re-run from the declared inputs, reproduces the published fingerprint** bit-for-bit.
4. Every update has exactly one verdict. Accepted updates re-hash correctly; rejected-for-mismatch updates really mismatch.
5. Per-robot decision sequence numbers are contiguous across individual logs and batches (no hidden deletions).
6. Every decision references an official model.
7. Batch roots rebuild from their IPFS records, and a Merkle proof verifies **on-chain** while a forged record fails.

## Honest limitations (and the fix for each)
- **Local single-node chain.** Hardhat has no real consensus, so tamper-evidence relies on hash links
  plus anyone keeping block hashes. In production: a permissioned multi-party chain (e.g. Hyperledger
  Fabric) or anchoring Merkle roots to a public chain.
- **The hash proves integrity, not quality.** Poisoning is caught by the norm screen / trimmed mean, not by hashing.
- **A robot can log false claims.** The chain records them faithfully but can't check them against reality
  (that would need trusted hardware or cross-checks). Sensor digests make claims checkable later.
- **Weights on IPFS are public.** In production: encrypt them, or use secure aggregation / differential privacy.
- **The coordinator is a single party**, but every input and output is public and replayable, so it
  can't cheat undetected.
- Keys come from Hardhat's public test mnemonic. **Test-only.** Real robots would keep keys in a TPM/HSM.
