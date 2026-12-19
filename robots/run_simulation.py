#!/usr/bin/env python3
"""Run the federated multi-robot simulation against the deployed audit-log contract.

Examples
  python run_simulation.py                                   # 5 robots, 8 rounds, FedAvg
  python run_simulation.py --tamper robot-2:3 --malicious robot-4
  python run_simulation.py --log-mode batch                  # Merkle-batched decision logging
  python run_simulation.py --aggregator fedavg --no-norm-screen --malicious robot-4   # see poisoning win
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from fedrobots.chain import account_for, load_deployment  # noqa: E402
from fedrobots.coordinator import AggCfg, Coordinator, centralized_baseline, train_with_decay  # noqa: E402
from fedrobots.env import spec_for  # noqa: E402
from fedrobots.ipfs import get_store  # noqa: E402
from fedrobots.model import accuracy  # noqa: E402
from fedrobots.robot import Robot, TrainCfg  # noqa: E402
from fedrobots.telemetry import Telemetry  # noqa: E402

PROJECT = ROOT.parent


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--deployment", default=str(PROJECT / "deployments" / "localhost.json"))
    p.add_argument("--rounds", type=int, default=8)
    p.add_argument("--steps", type=int, default=25, help="decisions per robot per round")
    p.add_argument("--samples", type=int, default=300, help="extra labelled samples per robot per round")
    p.add_argument("--epochs", type=int, default=5, help="local epochs per round")
    p.add_argument("--lr", type=float, default=0.2)
    p.add_argument("--batch-size", type=int, default=32)
    p.add_argument("--epsilon", type=float, default=0.1, help="exploration rate")
    p.add_argument("--aggregator", choices=["fedavg", "trimmed_mean", "median"], default="fedavg")
    p.add_argument("--trim", type=float, default=0.2)
    p.add_argument("--no-norm-screen", action="store_true", help="disable poisoning screen")
    p.add_argument("--log-mode", choices=["individual", "batch"], default="individual")
    p.add_argument("--malicious", action="append", default=[], help="robot name that poisons its updates")
    p.add_argument("--tamper", action="append", default=[],
                   help="ROBOT:ROUND, the update is altered between robot and IPFS that round")
    p.add_argument("--step-delay", type=float, default=0.0, help="seconds per step (for watching live)")
    p.add_argument("--ipfs", choices=["auto", "kubo", "local"], default="auto")
    p.add_argument("--ipfs-api", default="http://127.0.0.1:5001/api/v0")
    p.add_argument("--backend", default="http://127.0.0.1:4000", help="dashboard backend for telemetry ('' = off)")
    p.add_argument("--summary", default=str(PROJECT / "data" / "run_summary.json"))
    p.add_argument("--seed", type=int, default=7)
    return p.parse_args(argv)


def gas_stats(gas: dict) -> dict:
    return {fn: {"count": len(v), "mean": round(statistics.mean(v)), "min": min(v), "max": max(v)}
            for fn, v in sorted(gas.items()) if v}


def main(argv=None) -> int:
    a = parse_args(argv)
    dep = load_deployment(a.deployment)
    store = get_store(a.ipfs, a.ipfs_api, str(PROJECT / "data" / "ipfs_store"))
    tel = Telemetry(a.backend or None)
    names = {r["address"]: r["name"] for r in dep["robots"]}
    tampers = {}
    for t in a.tamper:
        name, rnd = t.split(":")
        tampers.setdefault(name, set()).add(int(rnd))

    print(f"chain   : {dep['rpcUrl']}  chainId {dep['chainId']}  contract {dep['address']}")
    print(f"ipfs    : {store.kind}")
    print(f"backend : {'telemetry on' if tel.enabled else 'off (dashboard not running)'}")
    print(f"fleet   : {len(dep['robots'])} robots, {a.rounds} rounds, {a.steps} decisions/robot/round, "
          f"aggregation={a.aggregator}{'' if a.no_norm_screen else ' + norm screen'}, logging={a.log_mode}")
    if a.malicious:
        print(f"attack  : poisoning robots {a.malicious}")
    if tampers:
        print(f"attack  : in-transit tampering {sorted((k, sorted(v)) for k, v in tampers.items())}")

    coord = Coordinator(dep, store, AggCfg(rule=a.aggregator, trim_ratio=a.trim,
                                           norm_screen=not a.no_norm_screen, init_seed=a.seed), names)
    t0 = time.time()
    v0 = coord.bootstrap()
    print(f"\nv0 published (random init): acc {v0.accuracy:.1%}  hash {v0.model_hash[:12]}…  cid {v0.cid[:16]}…")

    cfg = TrainCfg(local_epochs=a.epochs, lr=a.lr, batch_size=a.batch_size, samples_per_round=a.samples,
                   epsilon=a.epsilon)
    robots = []
    for i, r in enumerate(dep["robots"]):
        robot = Robot(r["name"], r["address"], account_for(r["accountIndex"]), dep, store, spec_for(i), cfg, tel)
        robot.collect_samples(a.samples)  # initial local data
        robots.append(robot)
        tel.send("/api/arena", {"robot": robot.address, "name": robot.name, "role": robot.spec.role,
                                "mix": robot.spec.mix, **robot.arena.to_json()})

    history = [{"version": 0, "accuracy": v0.accuracy, "accepted": [], "rejected": {}}]
    round_reports = []
    print(f"\n{'round':>5} {'ver':>4} {'test acc':>9} {'accepted':>9}  rejected")
    for rnd in range(1, a.rounds + 1):
        with ThreadPoolExecutor(max_workers=len(robots)) as ex:
            futs = [ex.submit(rb.do_round, rnd, a.steps, a.log_mode, a.step_delay,
                              rnd in tampers.get(rb.name, set()), rb.name in a.malicious,
                              a.seed * 1000 + rnd * 10 + i)
                    for i, rb in enumerate(robots)]
            reports = [f.result() for f in futs]
        round_reports.extend(r.__dict__ for r in reports)
        vr = coord.aggregate_round()
        history.append({"version": vr.version, "accuracy": vr.accuracy, "accepted": vr.accepted,
                        "rejected": vr.rejected, "hash": vr.model_hash, "cid": vr.cid})
        rej = "; ".join(f"{k}: {v}" for k, v in vr.rejected.items()) or "-"
        print(f"{rnd:>5} {vr.version:>4} {vr.accuracy:>9.1%} {len(vr.accepted):>9}  {rej}")
        tel.send("/api/round", {"round": rnd, "version": vr.version, "accuracy": vr.accuracy})

    for rb in robots:
        rb.close()
    tel.flush()
    elapsed = time.time() - t0

    # ---------- baselines: what would happen without federation / with all data in one place
    X_all = np.concatenate([rb.X for rb in robots])
    y_all = np.concatenate([rb.y for rb in robots])
    total_epochs = a.rounds * a.epochs
    central = centralized_baseline(X_all, y_all, total_epochs, a.lr, a.batch_size, a.seed,
                                   coord.X_test, coord.y_test)
    local_only = {}
    for rb in robots:
        w = train_with_decay(rb.X, rb.y, total_epochs, a.lr, a.batch_size, a.seed)
        local_only[rb.name] = accuracy(w, coord.X_test, coord.y_test)

    robot_gas: dict[str, list] = {}
    for rb in robots:
        for fn, v in rb.logger.stats.gas_used.items():
            robot_gas.setdefault(fn, []).extend(v)
    all_gas = {**robot_gas, **coord.gas}
    decisions = sum(r["decisions_logged"] for r in round_reports)
    failed = sum(rb.logger.stats.failed for rb in robots)
    gs = gas_stats(all_gas)
    if a.log_mode == "individual":
        per_decision = gs.get("logDecision", {}).get("mean")
    else:
        anchor_total = sum(all_gas.get("anchorDecisionBatch", []))
        per_decision = round(anchor_total / decisions) if decisions else None

    final = history[-1]["accuracy"]
    print(f"\nfinal federated model      : {final:.1%} test accuracy (unseen arenas)")
    print(f"centralized (all data pooled): {central:.1%}   <- reference only: requires raw data to leave the robots")
    print("local-only (no federation)  : " + ", ".join(f"{k} {v:.1%}" for k, v in local_only.items())
          + f"   (mean {statistics.mean(local_only.values()):.1%})")
    print("robot roles                  : " + ", ".join(f"{rb.name}={rb.spec.role}" for rb in robots))
    print(f"decisions logged             : {decisions} ({a.log_mode}), failed txs: {failed}")
    print(f"gas per decision             : {per_decision}")
    print("gas by function              : " + ", ".join(f"{k} {v['mean']}" for k, v in gs.items()))
    print(f"elapsed                      : {elapsed:.1f}s")

    summary = {
        "config": vars(a), "contract": dep["address"], "chainId": dep["chainId"], "ipfs": store.kind,
        "history": history, "rounds": round_reports,
        "final_accuracy": final, "centralized_accuracy": central, "local_only_accuracy": local_only,
        "decisions_logged": decisions, "failed_txs": failed, "gas": gs, "gas_per_decision": per_decision,
        "elapsed_s": round(elapsed, 2), "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    Path(a.summary).parent.mkdir(parents=True, exist_ok=True)
    Path(a.summary).write_text(json.dumps(summary, indent=2, default=str))
    print(f"summary -> {a.summary}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
