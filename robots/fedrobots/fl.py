"""Federated aggregation rules and update screening.

All functions are deterministic for a given input ORDER; callers sort updates by robot
address, so an auditor can recompute the global model bit-for-bit and compare fingerprints.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .model import TENSOR_ORDER, Weights


@dataclass
class Update:
    robot: str          # robot address (sort key)
    weights: Weights
    num_samples: int


def _sorted(updates: list[Update]) -> list[Update]:
    return sorted(updates, key=lambda u: u.robot.lower())


def fedavg(updates: list[Update]) -> Weights:
    """FedAvg (McMahan et al., 2017): w = sum_k (n_k / n) * w_k."""
    ups = _sorted(updates)
    total = float(sum(u.num_samples for u in ups))
    if total <= 0:
        raise ValueError("no samples to aggregate")
    out: Weights = {}
    for name in TENSOR_ORDER:
        acc = np.zeros_like(ups[0].weights[name], dtype=np.float64)
        for u in ups:
            acc += (u.num_samples / total) * u.weights[name].astype(np.float64)
        out[name] = acc.astype(np.float32)
    return out


def trimmed_mean(updates: list[Update], trim_ratio: float = 0.2) -> Weights:
    """Coordinate-wise trimmed mean (Yin et al., 2018): per weight, drop the largest and
    smallest `trim_ratio` share of values, average the rest. Robust to a minority of
    poisoned updates. Unweighted by sample counts, which is the usual trade-off."""
    ups = _sorted(updates)
    k = len(ups)
    cut = int(np.floor(trim_ratio * k))
    if k - 2 * cut <= 0:
        cut = (k - 1) // 2
    out: Weights = {}
    for name in TENSOR_ORDER:
        stack = np.stack([u.weights[name].astype(np.float64) for u in ups])
        stack.sort(axis=0)
        out[name] = stack[cut:k - cut].mean(axis=0).astype(np.float32)
    return out


def coordinate_median(updates: list[Update]) -> Weights:
    ups = _sorted(updates)
    out: Weights = {}
    for name in TENSOR_ORDER:
        stack = np.stack([u.weights[name].astype(np.float64) for u in ups])
        out[name] = np.median(stack, axis=0).astype(np.float32)
    return out


AGGREGATORS = {"fedavg": fedavg, "trimmed_mean": trimmed_mean, "median": coordinate_median}


def aggregate(rule: str, updates: list[Update], trim_ratio: float = 0.2) -> Weights:
    if rule == "trimmed_mean":
        return trimmed_mean(updates, trim_ratio)
    if rule not in AGGREGATORS:
        raise ValueError(f"unknown aggregation rule {rule!r}")
    return AGGREGATORS[rule](updates)


def delta_norm(update: Weights, base: Weights) -> float:
    return float(np.sqrt(sum(np.sum((update[n].astype(np.float64) - base[n]) ** 2) for n in TENSOR_ORDER)))


def screen_by_norm(updates: list[Update], base: Weights, factor: float = 3.0
                   ) -> tuple[list[Update], dict[str, str]]:
    """Reject updates whose distance from the base model is > factor x the median distance.
    A boosted/poisoned update has to move the model far to have an effect, which makes it
    an outlier here. Returns (kept, {robot: reason} for rejected)."""
    if len(updates) < 3:
        return list(updates), {}
    norms = {u.robot: delta_norm(u.weights, base) for u in updates}
    med = float(np.median(list(norms.values())))
    kept, rejected = [], {}
    for u in updates:
        if med > 0 and norms[u.robot] > factor * med:
            rejected[u.robot] = f"norm outlier: {norms[u.robot]:.2f} > {factor:g}x median {med:.2f}"
        else:
            kept.append(u)
    return kept, rejected
