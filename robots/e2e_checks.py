#!/usr/bin/env python3
"""End-to-end consistency checks used by scripts/e2e_test.sh.

  ipfs     : Kubo's CID for a blob == our own CIDv1 computation (anyone can recompute CIDs)
  api      : the backend's index (what the dashboard shows) == the chain (source of truth)
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from fedrobots.chain import Chain, load_deployment  # noqa: E402
from fedrobots.ipfs import KuboClient, cid_v1_raw  # noqa: E402
from fedrobots.model import init_weights, serialize  # noqa: E402

PROJECT = ROOT.parent


def check_ipfs() -> bool:
    k = KuboClient()
    if not k.available():
        print("ipfs: Kubo not running → skipped")
        return True
    blobs = [b"hello world", serialize(init_weights(1), {"kind": "e2e"}), bytes(range(256)) * 100]
    ok = True
    for b in blobs:
        cid = k.add(b)
        mine = cid_v1_raw(b)
        same = cid == mine and k.cat(cid) == b
        ok &= same
        print(f"ipfs: {len(b):>6} bytes → kubo {cid[:20]}… local {mine[:20]}… {'match' if same else 'MISMATCH'}")
    return ok


def check_api(backend: str = "http://127.0.0.1:4000") -> bool:
    dep = load_deployment(PROJECT / "deployments" / "localhost.json")
    chain = Chain(dep)
    # wait for the indexer to catch up with the chain head
    head = chain.w3.eth.block_number
    for _ in range(60):
        s = requests.get(f"{backend}/api/summary", timeout=3).json()
        if s.get("contract") == dep["address"] and (s.get("indexedBlock") or 0) >= head:
            break
        time.sleep(0.5)
    else:
        print(f"api: indexer did not catch up (indexed {s.get('indexedBlock')}, head {head})")
        return False

    on_chain_decisions = sum(chain.call("robots", r["address"])[2] for r in dep["robots"])
    subs = chain.events("ModelUpdateSubmitted")
    verdicts = chain.events("UpdateVerified")
    checks = {
        "contract": (s["contract"], dep["address"]),
        "robots": (s["robots"], len(dep["robots"])),
        "model versions": ((s["modelVersion"] or 0) + 1, chain.call("modelsPublished")),
        "decisions": (s["decisions"], on_chain_decisions),
        "updates accepted": (s["updatesAccepted"], sum(v["args"]["accepted"] for v in verdicts)),
        "updates rejected": (s["updatesRejected"], sum(not v["args"]["accepted"] for v in verdicts)),
        "updates total": (s["updatesAccepted"] + s["updatesRejected"] + s["updatesPending"], len(subs)),
    }
    models = requests.get(f"{backend}/api/models", timeout=3).json()
    last = chain.call("modelsPublished") - 1
    checks["latest model hash"] = (models[-1]["hash"].lower(), "0x" + bytes(chain.call("globalModelHash", last)).hex())
    decisions = requests.get(f"{backend}/api/decisions?limit=5", timeout=3).json()
    ok = True
    for name, (api, truth) in checks.items():
        good = api == truth
        ok &= good
        print(f"api: {name:<18} dashboard={api!s:<14.66} chain={truth!s:<14.66} {'✓' if good else '✗'}")
    print(f"api: /api/decisions returned {len(decisions)} rows; dashboard HTML "
          f"{'served' if '<div id=\"root\">' in requests.get(backend, timeout=3).text else 'MISSING'}")
    return ok


if __name__ == "__main__":
    which = sys.argv[1:] or ["ipfs", "api"]
    results = []
    if "ipfs" in which:
        results.append(check_ipfs())
    if "api" in which:
        results.append(check_api())
    print("E2E CHECKS PASSED" if all(results) else "E2E CHECKS FAILED")
    sys.exit(0 if all(results) else 1)
