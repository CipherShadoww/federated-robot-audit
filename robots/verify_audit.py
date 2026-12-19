#!/usr/bin/env python3
"""Independent auditor. Trusts NOTHING but the chain and content-addressed IPFS data.

Checks
  1. chain linkage      : every block's parentHash equals the previous block's hash
  2. global models      : IPFS bytes match their CID; weights match the on-chain fingerprint
  3. aggregation replay : re-run each round's aggregation from the declared inputs, and the
                          result must hash to the published fingerprint (verifiable aggregation)
  4. update verdicts    : every update has one verdict; accepted ones re-hash correctly;
                          rejected-for-mismatch ones really mismatch (tampering detected)
  5. decision sequence  : per robot, decision sequence numbers are contiguous (no gaps or
                          hidden deletions) across individual logs and Merkle batches
  6. model provenance   : every decision was made with an official global model
  7. Merkle batches     : batch records on IPFS rebuild the on-chain root, and an inclusion
                          proof verifies ON-CHAIN, while a forged record fails
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from fedrobots.chain import Chain, load_deployment  # noqa: E402
from fedrobots.coordinator import reaggregate_from_meta  # noqa: E402
from fedrobots.fingerprint import fingerprint, hexstr  # noqa: E402
from fedrobots.ipfs import cid_v1_raw, get_store  # noqa: E402
from fedrobots.merkle import canonical, leaf_hash, merkle_proof, merkle_root  # noqa: E402
from fedrobots.model import deserialize, init_weights  # noqa: E402

PROJECT = ROOT.parent


class Report:
    def __init__(self):
        self.rows = []

    def add(self, status: str, check: str, detail: str):
        self.rows.append({"status": status, "check": check, "detail": detail})
        icon = {"PASS": "✅", "FAIL": "❌", "WARN": "⚠️ ", "INFO": "ℹ️ "}[status]
        print(f"{icon} {check:<22} {detail}")

    @property
    def failed(self) -> int:
        return sum(r["status"] == "FAIL" for r in self.rows)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Audit the federated robot fleet from chain + IPFS only")
    p.add_argument("--deployment", default=str(PROJECT / "deployments" / "localhost.json"))
    p.add_argument("--ipfs", choices=["auto", "kubo", "local"], default="auto")
    p.add_argument("--ipfs-api", default="http://127.0.0.1:5001/api/v0")
    p.add_argument("--out", default=str(PROJECT / "data" / "audit_report.json"))
    a = p.parse_args(argv)

    dep = load_deployment(a.deployment)
    chain = Chain(dep)
    store = get_store(a.ipfs, a.ipfs_api, str(PROJECT / "data" / "ipfs_store"))
    rep = Report()
    names = {r["address"]: r["name"] for r in dep["robots"]}
    nm = lambda addr: names.get(addr, addr[:10])  # noqa: E731
    print(f"Auditing contract {dep['address']} on chain {dep['chainId']} (IPFS: {store.kind})\n")

    # ---------------------------------------------------------------- 1. chain linkage
    w3 = chain.w3
    latest = w3.eth.block_number
    prev = w3.eth.get_block(dep["deployBlock"])
    broken = 0
    for b in range(dep["deployBlock"] + 1, latest + 1):
        blk = w3.eth.get_block(b)
        if blk.parentHash != prev.hash:
            broken += 1
        prev = blk
    n_blocks = latest - dep["deployBlock"] + 1
    rep.add("FAIL" if broken else "PASS", "chain linkage",
            f"{n_blocks} blocks ({dep['deployBlock']}..{latest}), {broken} broken parent links")

    # ---------------------------------------------------------------- 2+3. global models
    n_models = chain.call("modelsPublished")
    published = {e["args"]["version"]: e for e in chain.events("GlobalModelPublished")}
    models = {}
    bad_models, bad_replay, replayed = 0, 0, 0
    for v in range(n_models):
        h = bytes(chain.call("globalModelHash", v))
        cid = chain.call("globalModelCid", v)
        data = store.cat(cid)
        if cid_v1_raw(data) != cid:
            bad_models += 1
            rep.add("FAIL", "model CID", f"v{v}: bytes do not hash to CID {cid}")
            continue
        w, meta = deserialize(data)
        models[v] = (w, meta, h)
        if fingerprint(w) != h or bytes(published[v]["args"]["modelHash"]) != h:
            bad_models += 1
            rep.add("FAIL", "model fingerprint", f"v{v}: weights do not match on-chain hash")
        if v > 0:
            agg = meta.get("aggregation")
            if agg == "carry-forward":
                recomputed = models[v - 1][0]
            elif agg == "init":  # a new run re-initialised the model on the same contract
                recomputed = init_weights(meta["seed"])
            else:
                recomputed = reaggregate_from_meta(meta, store)
            replayed += 1
            if fingerprint(recomputed) != h:
                bad_replay += 1
                rep.add("FAIL", "aggregation replay", f"v{v}: recomputed {agg} ≠ published model")
    rep.add("FAIL" if bad_models else "PASS", "global models",
            f"{n_models} versions: CID and fingerprint verified")
    rep.add("FAIL" if bad_replay else "PASS", "aggregation replay",
            f"{replayed} rounds re-aggregated from declared inputs → identical fingerprints")
    acc = [published[v]["args"]["accuracyBps"] / 100 for v in range(n_models)]
    rep.add("INFO", "learning curve", " → ".join(f"{x:.1f}%" for x in acc))

    # ---------------------------------------------------------------- 4. update verdicts
    subs = chain.events("ModelUpdateSubmitted")
    verdicts = defaultdict(list)
    for e in chain.events("UpdateVerified"):
        verdicts[(e["args"]["robot"], e["args"]["baseVersion"])].append(e["args"])
    accepted_ok, detected, missing, wrongly_accepted, rejected_other = 0, 0, 0, 0, 0
    for e in subs:
        key = (e["args"]["robot"], e["args"]["baseVersion"])
        vs = verdicts.get(key, [])
        if len(vs) != 1:
            missing += 1
            rep.add("FAIL", "update verdict", f"{nm(key[0])} v{key[1]}: {len(vs)} verdicts")
            continue
        try:
            w, _ = deserialize(store.cat(e["args"]["cid"]))
            matches = fingerprint(w) == bytes(e["args"]["updateHash"])
        except Exception:  # noqa: BLE001
            matches = False
        if vs[0]["accepted"]:
            if matches:
                accepted_ok += 1
            else:
                wrongly_accepted += 1
                rep.add("FAIL", "update verdict", f"{nm(key[0])} v{key[1]}: ACCEPTED but content ≠ committed hash")
        else:
            if not matches:
                detected += 1
                rep.add("INFO", "tamper detected", f"{nm(key[0])} update on v{key[1]} rejected: {vs[0]['reason']}")
            else:
                rejected_other += 1
                rep.add("INFO", "update rejected", f"{nm(key[0])} update on v{key[1]}: {vs[0]['reason']}")
        # accepted set must equal the inputs declared by the next global model
    for v in range(1, n_models):
        if v in models and models[v][1].get("aggregation") == "init":
            continue
        declared = {i["robot"] for i in models[v][1].get("inputs", [])} if v in models else set()
        on_chain = {r for (r, bv), vs in verdicts.items() if bv == v - 1 and vs and vs[0]["accepted"]}
        if declared != on_chain:
            wrongly_accepted += 1
            rep.add("FAIL", "inputs vs verdicts", f"v{v}: model inputs differ from on-chain accepted set")
    rep.add("FAIL" if (missing or wrongly_accepted) else "PASS", "update verdicts",
            f"{len(subs)} updates: {accepted_ok} accepted & verified, {detected} tampered & rejected, "
            f"{rejected_other} rejected by robustness screen")

    # ---------------------------------------------------------------- 5+6. decisions
    decisions = chain.events("DecisionLogged")
    batches = chain.events("DecisionBatchAnchored")
    coverage = defaultdict(list)  # robot -> [(start, end_exclusive)]
    unofficial = 0
    for e in decisions:
        coverage[e["args"]["robot"]].append((e["args"]["seq"], e["args"]["seq"] + 1))
        if not e["args"]["officialModel"]:
            unofficial += 1
    for e in batches:
        s = e["args"]["firstSeq"]
        coverage[e["args"]["robot"]].append((s, s + e["args"]["count"]))
    gaps = 0
    total_decisions = 0
    for r in dep["robots"]:
        addr = r["address"]
        count_on_chain = chain.call("robots", addr)[2]
        spans = sorted(coverage.get(addr, []))
        nxt = 0
        for s, t in spans:
            if s != nxt:
                gaps += 1
            nxt = t
        if nxt != count_on_chain:
            gaps += 1
        total_decisions += count_on_chain
    rep.add("FAIL" if gaps else "PASS", "decision sequence",
            f"{total_decisions} decisions over {len(dep['robots'])} robots "
            f"({len(decisions)} individual, {len(batches)} batches): no gaps, no overlaps" if not gaps
            else f"{gaps} gaps/overlaps found")
    official_hashes = {bytes(m[2]) for m in models.values()}
    batch_unofficial = 0

    # ---------------------------------------------------------------- 7. Merkle batches
    bad_batches = 0
    for e in batches:
        doc = json.loads(store.cat(e["args"]["cid"]))
        leaves = [leaf_hash(canonical(rec)) for rec in doc["records"]]
        root = bytes(e["args"]["merkleRoot"])
        if len(leaves) != e["args"]["count"] or merkle_root(leaves) != root:
            bad_batches += 1
            rep.add("FAIL", "merkle batch", f"batch {e['args']['batchId']}: root mismatch")
            continue
        batch_unofficial += sum(bytes.fromhex(rec["modelHash"][2:]) not in official_hashes for rec in doc["records"])
    if batches:
        e = random.Random(1).choice(batches)
        doc = json.loads(store.cat(e["args"]["cid"]))
        leaves = [leaf_hash(canonical(rec)) for rec in doc["records"]]
        i = random.Random(2).randrange(len(leaves))
        proof, bits = merkle_proof(leaves, i)
        ok = chain.call("verifyDecisionInclusion", e["args"]["batchId"], leaves[i], proof, bits)
        forged_rec = dict(doc["records"][i], action="forward" if doc["records"][i]["action"] != "forward" else "stop")
        forged = chain.call("verifyDecisionInclusion", e["args"]["batchId"], leaf_hash(canonical(forged_rec)), proof, bits)
        rep.add("PASS" if ok and not forged else "FAIL", "on-chain Merkle proof",
                f"batch {e['args']['batchId']} record {i}: genuine → {ok}, forged action → {forged} "
                f"(proof of {len(proof)} hashes for {len(leaves)} records)")
        rep.add("FAIL" if bad_batches else "PASS", "merkle batches", f"{len(batches)} batch roots rebuilt from IPFS records")
    total_unofficial = unofficial + batch_unofficial
    rep.add("WARN" if total_unofficial else "PASS", "model provenance",
            f"{total_unofficial} decisions made with a non-official model" if total_unofficial
            else "every decision references an official global model hash")

    print(f"\n{'AUDIT PASSED' if rep.failed == 0 else f'AUDIT FAILED ({rep.failed} failures)'}")
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps({"contract": dep["address"], "rows": rep.rows, "failed": rep.failed}, indent=2))
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
