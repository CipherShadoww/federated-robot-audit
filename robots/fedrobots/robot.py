"""A simulated robot: sense -> infer -> act, learn locally, publish updates, log decisions."""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import numpy as np

from . import env
from .chain import AsyncAuditLogger, Chain
from .env import ACTIONS, Arena, RobotWorldSpec
from .fingerprint import fingerprint, hexstr, sensor_digest
from .merkle import canonical, leaf_hash, merkle_root
from .model import Weights, deserialize, predict, serialize, train


class ModelIntegrityError(RuntimeError):
    pass


@dataclass
class RoundReport:
    robot: str
    round: int
    base_version: int
    steps: int
    decisions_logged: int
    agreement: float          # share of decisions where the model matched the expert
    collisions: int
    targets_reached: int
    samples: int
    update_hash: str = ""
    update_cid: str = ""
    tampered: bool = False
    malicious: bool = False
    batch_root: str | None = None


@dataclass
class TrainCfg:
    local_epochs: int = 3
    lr: float = 0.2
    batch_size: int = 32
    samples_per_round: int = 300
    max_samples: int = 4000
    epsilon: float = 0.1
    poison_boost: float = 4.0


class Robot:
    def __init__(self, name: str, address: str, account, deployment: dict, store, spec: RobotWorldSpec,
                 cfg: TrainCfg, telemetry=None):
        self.name = name
        self.address = address
        self.account = account
        self.store = store
        self.spec = spec
        self.cfg = cfg
        self.telemetry = telemetry
        self.rng = np.random.default_rng(spec.seed)
        self.arena = Arena.generate(self.rng, spec.n_obstacles)
        self.pos = self.arena.random_free_point(self.rng)
        self.heading = float(self.rng.uniform(-math.pi, math.pi))
        self.target = self.arena.random_free_point(self.rng)
        self.reader = Chain(deployment)                       # reads only
        self.logger = AsyncAuditLogger(deployment, account)   # the ONLY sender for this account
        self.X = np.zeros((0, env.NUM_FEATURES), dtype=np.float32)
        self.y = np.zeros(0, dtype=np.int64)
        self.model: Weights | None = None
        self.version = -1
        self.model_hash = b""
        self.pending_batch: list[dict] = []
        self.collisions = 0
        self.targets_reached = 0

    # ------------------------------------------------------------ model sync
    def sync_global(self) -> int:
        """Download the latest official model and REFUSE it unless its hash matches the chain."""
        v = self.reader.call("latestVersion")
        on_chain_hash = bytes(self.reader.call("globalModelHash", v))
        cid = self.reader.call("globalModelCid", v)
        w, _ = deserialize(self.store.cat(cid))
        if fingerprint(w) != on_chain_hash:
            raise ModelIntegrityError(f"{self.name}: global model v{v} from IPFS does not match on-chain hash")
        self.model, self.version, self.model_hash = w, v, on_chain_hash
        return v

    # ------------------------------------------------------------ data
    def _add_data(self, X: np.ndarray, y: np.ndarray) -> None:
        self.X = np.concatenate([self.X, X])[-self.cfg.max_samples:]
        self.y = np.concatenate([self.y, y])[-self.cfg.max_samples:]

    def collect_samples(self, n: int) -> None:
        X, y = env.sample_states(self.arena, self.rng, n, self.spec.mix)
        self._add_data(X, y)

    # ------------------------------------------------------------ act
    def run_episode(self, steps: int, round_idx: int, log_mode: str, step_delay: float = 0.0) -> dict:
        agree = 0
        visited_X, visited_y = [], []
        logged = 0
        for step in range(steps):
            feat = env.features(self.arena, self.pos, self.heading, self.target)        # SENSE
            trigger, expert_action = env.analyse(feat)
            if self.rng.random() < self.cfg.epsilon:                                    # explore
                action = ACTIONS[int(self.rng.integers(len(ACTIONS)))]
                logged_trigger = "exploration"
            else:
                action = ACTIONS[int(predict(self.model, feat)[0])]                     # INFER
                logged_trigger = trigger
            agree += int(action == expert_action)
            visited_X.append(feat)
            visited_y.append(ACTIONS.index(expert_action))                              # DAgger label

            digest = sensor_digest(feat)
            if log_mode == "individual":
                self.logger.submit("logDecision", self.model_hash, logged_trigger, action, digest)
            else:
                self.pending_batch.append({
                    "robot": self.address, "round": round_idx, "step": step,
                    "modelHash": hexstr(self.model_hash), "modelVersion": self.version,
                    "trigger": logged_trigger, "action": action, "sensorDigest": hexstr(digest),
                    "ts": round(time.time(), 3),
                })
            logged += 1

            self.pos, self.heading, collided = env.apply_action(self.arena, self.pos, self.heading, action)  # ACT
            self.collisions += int(collided)
            reached = action == "stop" and np.hypot(*(self.target - self.pos)) < env.REACH_DIST
            if reached:
                self.targets_reached += 1
                self.target = self.arena.random_free_point(self.rng)

            if self.telemetry is not None:
                self.telemetry.send("/api/telemetry", {
                    "robot": self.address, "name": self.name, "round": round_idx, "step": step,
                    "x": round(float(self.pos[0]), 3), "y": round(float(self.pos[1]), 3),
                    "heading": round(self.heading, 3),
                    "tx": round(float(self.target[0]), 3), "ty": round(float(self.target[1]), 3),
                    "action": action, "trigger": logged_trigger, "expert": expert_action,
                    "collided": collided, "reached": bool(reached), "modelVersion": self.version,
                })
            if step_delay:
                time.sleep(step_delay)
        self._add_data(np.array(visited_X, dtype=np.float32), np.array(visited_y, dtype=np.int64))
        return {"agreement": agree / max(steps, 1), "logged": logged}

    def anchor_batch(self) -> str | None:
        """Batch mode: one Merkle root on-chain for all of this round's decisions; records on IPFS."""
        if not self.pending_batch:
            return None
        leaves = [leaf_hash(canonical(r)) for r in self.pending_batch]
        root = merkle_root(leaves)
        doc = {"format": "fedrobots-decision-batch-v1", "robot": self.address,
               "leaf": "sha256(0x00 || canonical_json(record))", "records": self.pending_batch}
        cid = self.store.add(canonical(doc))
        self.logger.submit("anchorDecisionBatch", root, len(self.pending_batch), cid)
        self.pending_batch = []
        return hexstr(root)

    # ------------------------------------------------------------ learn + share
    def train_local(self, seed: int) -> tuple[Weights, int]:
        w = train(self.model, self.X, self.y, self.cfg.local_epochs, self.cfg.lr, self.cfg.batch_size, seed)
        return w, int(len(self.y))

    def submit_update(self, w: Weights, n: int, tamper_in_transit: bool = False, malicious: bool = False
                      ) -> tuple[str, str]:
        base = self.model
        if malicious:
            # Model poisoning: flip and boost the update direction. The hash is honest; the content is bad.
            w = {k: (base[k] - self.cfg.poison_boost * (w[k] - base[k])).astype(np.float32) for k in w}
        commit = fingerprint(w)  # what the robot commits to on-chain
        meta = {"kind": "update", "robot": self.address, "name": self.name, "baseVersion": self.version,
                "numSamples": n}
        if tamper_in_transit:
            # Man-in-the-middle between robot and IPFS swaps the weights. The robot still commits
            # the hash of what it trained, so the aggregator will see a mismatch.
            forged = {k: v.copy() for k, v in w.items()}
            forged["W2"] = forged["W2"] + np.float32(0.5)
            cid = self.store.add(serialize(forged, meta))
        else:
            cid = self.store.add(serialize(w, meta))
        self.logger.submit("submitUpdate", self.version, commit, cid, n)
        self.logger.flush()  # updates must be on-chain before the round closes
        return hexstr(commit), cid

    # ------------------------------------------------------------ one full round
    def do_round(self, round_idx: int, steps: int, log_mode: str, step_delay: float,
                 tamper: bool, malicious: bool, seed: int) -> RoundReport:
        self.sync_global()
        ep = self.run_episode(steps, round_idx, log_mode, step_delay)
        batch_root = self.anchor_batch() if log_mode == "batch" else None
        self.collect_samples(self.cfg.samples_per_round)
        w, n = self.train_local(seed)
        h, cid = self.submit_update(w, n, tamper_in_transit=tamper, malicious=malicious)
        self.logger.flush()
        return RoundReport(self.name, round_idx, self.version, steps, ep["logged"], ep["agreement"],
                           self.collisions, self.targets_reached, n, h, cid, tamper, malicious, batch_root)

    def close(self) -> None:
        self.logger.close()
