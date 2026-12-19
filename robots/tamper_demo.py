#!/usr/bin/env python3
"""Three attack demos against the audit trail (run AFTER a simulation).

  1. "Edit the database": export the decision log to an ordinary JSON 'database', silently
     change one record, then catch it by comparing against the chain.
  2. "Rogue model": a robot makes a decision with a model that was never published; the
     contract itself flags it (officialModel = false).
  3. "Stolen key": the owner revokes a robot; its next write is refused on-chain.

Demos 2 and 3 change chain state (a flagged decision, a revoked robot), so run them last.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from fedrobots.chain import Chain, account_for, load_deployment  # noqa: E402

PROJECT = ROOT.parent


def demo_db_edit(chain: Chain, out: Path) -> bool:
    print("── Demo 1: someone edits the off-chain copy of the audit log")
    rows = [{
        "robot": e["args"]["robot"], "seq": e["args"]["seq"], "trigger": e["args"]["trigger"],
        "action": e["args"]["action"], "modelHash": "0x" + bytes(e["args"]["modelHash"]).hex(),
        "tx": "0x" + e["transactionHash"].hex().removeprefix("0x"), "block": e["blockNumber"],
    } for e in chain.events("DecisionLogged")]
    if not rows:
        print("   no individual decisions on-chain (batch-mode run?) → skipped")
        return True
    out.write_text(json.dumps(rows, indent=1))
    victim = next((r for r in rows if r["action"] != "forward"), rows[0])
    original = victim["action"]
    victim["action"] = "forward" if original != "forward" else "stop"
    out.write_text(json.dumps(rows, indent=1))
    print(f"   exported {len(rows)} decisions to {out.name}; silently changed one record: "
          f"seq {victim['seq']} action '{original}' → '{victim['action']}'")

    on_chain = {(e["args"]["robot"], e["args"]["seq"]): e["args"]["action"] for e in chain.events("DecisionLogged")}
    mismatches = [r for r in json.loads(out.read_text()) if on_chain.get((r["robot"], r["seq"])) != r["action"]]
    for r in mismatches:
        print(f"   ❌ DETECTED: {r['robot'][:10]}… seq {r['seq']}: database says '{r['action']}', "
              f"chain (block {r['block']}, tx {r['tx'][:12]}…) says '{on_chain[(r['robot'], r['seq'])]}'")
    return len(mismatches) == 1


def demo_rogue_model(chain: Chain, dep: dict) -> bool:
    print("── Demo 2: a robot acts with a model that was never published")
    r = dep["robots"][-1]
    acct = account_for(r["accountIndex"])
    rogue = hashlib.sha256(b"locally hacked model").digest()
    receipt = chain.send(acct, "logDecision", rogue, "path_clear", "forward", hashlib.sha256(b"s").digest())
    ev = chain.contract.events.DecisionLogged().process_receipt(receipt)[0]["args"]
    print(f"   {r['name']} logged a decision with model 0x{rogue.hex()[:10]}… → officialModel = {ev['officialModel']}")
    print("   ⚠️  the record is accepted (robots must be able to log anything) but permanently flagged")
    return ev["officialModel"] is False


def demo_revocation(chain: Chain, dep: dict) -> bool:
    print("── Demo 3: a robot's key is stolen → owner revokes it")
    r = dep["robots"][-1]
    owner = account_for(0)
    chain.send(owner, "deactivateRobot", r["address"], "key compromised (demo)")
    try:
        chain.send(account_for(r["accountIndex"]), "logDecision", b"\x11" * 32, "t", "forward", b"\x22" * 32)
        print("   ❌ revoked robot could still write")
        return False
    except Exception as e:  # noqa: BLE001
        chain.reset_nonce(account_for(r["accountIndex"]).address)
        msg = str(e)
        print(f"   ✅ {r['name']} write refused after revocation ({'NotActiveRobot' if 'NotActiveRobot' in msg or '0x' in msg else msg[:60]})")
        return True


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--deployment", default=str(PROJECT / "deployments" / "localhost.json"))
    p.add_argument("--only", choices=["db", "rogue", "revoke"], action="append")
    a = p.parse_args(argv)
    dep = load_deployment(a.deployment)
    chain = Chain(dep)
    which = a.only or ["db", "rogue", "revoke"]
    results = []
    if "db" in which:
        results.append(demo_db_edit(chain, PROJECT / "data" / "audit_export_TAMPERED.json"))
    if "rogue" in which:
        results.append(demo_rogue_model(chain, dep))
    if "revoke" in which:
        results.append(demo_revocation(chain, dep))
    print(f"\n{'ALL DEMOS BEHAVED AS EXPECTED' if all(results) else 'SOME DEMOS FAILED'}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
