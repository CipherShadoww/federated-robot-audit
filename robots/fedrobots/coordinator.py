"""The federated-learning coordinator (aggregator), Hardhat account #0 = contract owner.

Per round:
  1. read every ModelUpdateSubmitted event for the current base version (from the chain)
  2. fetch each update from IPFS by CID and RE-HASH it; mismatch -> reject ("tamper detected")
  3. optional robustness screen (norm outliers = likely poisoning) -> reject
  4. write the verdict for every update on-chain (UpdateVerified)
  5. aggregate the accepted updates (FedAvg / trimmed mean / median)
  6. evaluate on a held-out test set, publish the new global model (IPFS + hash on-chain)

The global model file on IPFS records exactly which inputs and which rule produced it, so
anyone can re-run step 5 and check the result hashes to the published fingerprint.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .chain import Chain, account_for
from .env import make_test_set
from .fingerprint import fingerprint, hexstr
from .fl import Update, aggregate, screen_by_norm
from .model import Weights, accuracy, deserialize, init_weights, serialize


@dataclass
class AggCfg:
    rule: str = "fedavg"
    trim_ratio: float = 0.2
    norm_screen: bool = True
    norm_factor: float = 3.0
    init_seed: int = 7


@dataclass
class VersionReport:
    version: int
    base_version: int
    accuracy: float
    model_hash: str
    cid: str
    accepted: list = field(default_factory=list)
    rejected: dict = field(default_factory=dict)  # robot -> reason


class Coordinator:
    def __init__(self, deployment: dict, store, cfg: AggCfg, names: dict[str, str]):
        self.dep = deployment
        self.store = store
        self.cfg = cfg
        self.names = names  # address -> robot name (for printing)
        self.account = account_for(0)
        assert self.account.address.lower() == deployment["owner"]["address"].lower(), "owner key mismatch"
        self.chain = Chain(deployment)
        self.X_test, self.y_test = make_test_set()
        self.global_w: Weights | None = None
        self.gas: dict[str, list] = {}

    def _send(self, fn: str, *args):
        r = self.chain.send(self.account, fn, *args)
        self.gas.setdefault(fn, []).append(r.gasUsed)
        return r

    def _publish(self, w: Weights, meta: dict, n_updates: int) -> tuple[int, float, str, str]:
        acc = accuracy(w, self.X_test, self.y_test)
        cid = self.store.add(serialize(w, meta))
        h = fingerprint(w)
        self._send("publishGlobal", h, cid, int(round(acc * 10_000)), n_updates)
        version = self.chain.call("latestVersion")
        self.global_w = w
        return version, acc, hexstr(h), cid

    def bootstrap(self) -> VersionReport:
        w0 = init_weights(self.cfg.init_seed)
        meta = {"kind": "global", "version": 0, "aggregation": "init", "seed": self.cfg.init_seed, "inputs": []}
        v, acc, h, cid = self._publish(w0, meta, 0)
        return VersionReport(v, -1, acc, h, cid)

    def aggregate_round(self) -> VersionReport:
        base_v = self.chain.call("latestVersion")
        base_w = self.global_w
        events = self.chain.events("ModelUpdateSubmitted", baseVersion=base_v)

        rejected: dict[str, str] = {}
        candidates: list[Update] = []
        info: dict[str, dict] = {}
        for ev in events:
            robot = ev["args"]["robot"]
            committed = bytes(ev["args"]["updateHash"])
            cid = ev["args"]["cid"]
            n = int(ev["args"]["numSamples"])
            info[robot] = {"robot": robot, "cid": cid, "hash": hexstr(committed), "numSamples": n}
            try:
                w, meta = deserialize(self.store.cat(cid))
            except Exception as e:  # noqa: BLE001
                rejected[robot] = f"fetch/parse failed: {e}"[:120]
                continue
            actual = fingerprint(w)
            if actual != committed:
                rejected[robot] = f"hash mismatch: committed {hexstr(committed)[:12]}, IPFS content {hexstr(actual)[:12]}"
                continue
            candidates.append(Update(robot, w, n))

        kept = candidates
        if self.cfg.norm_screen:
            kept, norm_rej = screen_by_norm(candidates, base_w, self.cfg.norm_factor)
            rejected.update(norm_rej)

        accepted_addrs = sorted((u.robot for u in kept), key=str.lower)
        for robot in sorted(info, key=str.lower):
            ok = robot in accepted_addrs
            reason = "hash verified" + ("; norm within bounds" if self.cfg.norm_screen else "") if ok else rejected[robot]
            self._send("recordVerification", robot, base_v, ok, reason)

        if kept:
            new_w = aggregate(self.cfg.rule, kept, self.cfg.trim_ratio)
        else:
            new_w = {k: v.copy() for k, v in base_w.items()}
        meta = {
            "kind": "global", "version": base_v + 1, "baseVersion": base_v,
            "aggregation": self.cfg.rule if kept else "carry-forward",
            "trimRatio": self.cfg.trim_ratio,
            "inputs": [info[a] for a in accepted_addrs],
        }
        v, acc, h, cid = self._publish(new_w, meta, len(kept))
        return VersionReport(v, base_v, acc, h, cid, [self.names.get(a, a) for a in accepted_addrs],
                             {self.names.get(a, a): r for a, r in rejected.items()})


def reaggregate_from_meta(meta: dict, store) -> Weights:
    """Auditor helper: rebuild a global model purely from what its IPFS metadata declares."""
    ups = []
    for inp in meta["inputs"]:
        w, _ = deserialize(store.cat(inp["cid"]))
        ups.append(Update(inp["robot"], w, int(inp["numSamples"])))
    return aggregate(meta["aggregation"], ups, meta.get("trimRatio", 0.2))


def train_with_decay(X: np.ndarray, y: np.ndarray, epochs: int, lr: float, batch: int, seed: int) -> Weights:
    """Baseline training: same total epochs as the federated run, with a step-decay learning
    rate (lr, lr/2, lr/4, lr/8 over four stages) so the final model is not a noisy last step."""
    from .model import train
    w = init_weights(seed)
    stages = 4
    per = [epochs // stages + (1 if i < epochs % stages else 0) for i in range(stages)]
    for i, e in enumerate(per):
        if e:
            w = train(w, X, y, e, lr / (2 ** i), batch, seed + i)
    return w


def centralized_baseline(X: np.ndarray, y: np.ndarray, epochs: int, lr: float, batch: int, seed: int,
                         X_test: np.ndarray, y_test: np.ndarray) -> float:
    return accuracy(train_with_decay(X, y, epochs, lr, batch, seed), X_test, y_test)
