"""A small NumPy MLP (8 -> 32 -> 4) and its canonical serialization.

Kept in NumPy on purpose: tiny, dependency-free, and fully deterministic, so the
aggregation can be re-computed bit-for-bit by an independent auditor.
"""
from __future__ import annotations

import io
import json

import numpy as np

from .env import NUM_ACTIONS, NUM_FEATURES

Weights = dict[str, np.ndarray]
TENSOR_ORDER = ("W1", "b1", "W2", "b2")
FILE_MAGIC = b"FEDROBOTS-WEIGHTS-v1\n"


def init_weights(seed: int, hidden: int = 32) -> Weights:
    rng = np.random.default_rng(seed)
    return {
        "W1": (rng.standard_normal((NUM_FEATURES, hidden)) * np.sqrt(2.0 / NUM_FEATURES)).astype(np.float32),
        "b1": np.zeros(hidden, dtype=np.float32),
        "W2": (rng.standard_normal((hidden, NUM_ACTIONS)) * np.sqrt(2.0 / hidden)).astype(np.float32),
        "b2": np.zeros(NUM_ACTIONS, dtype=np.float32),
    }


def copy_weights(w: Weights) -> Weights:
    return {k: v.copy() for k, v in w.items()}


def forward(w: Weights, X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    h = np.maximum(0.0, X @ w["W1"] + w["b1"])
    logits = h @ w["W2"] + w["b2"]
    return h, logits


def predict(w: Weights, X: np.ndarray) -> np.ndarray:
    return np.argmax(forward(w, np.atleast_2d(X))[1], axis=1)


def accuracy(w: Weights, X: np.ndarray, y: np.ndarray) -> float:
    return float(np.mean(predict(w, X) == y)) if len(y) else 0.0


def train(w: Weights, X: np.ndarray, y: np.ndarray, epochs: int, lr: float, batch_size: int,
          seed: int) -> Weights:
    """Mini-batch SGD on softmax cross-entropy. Returns NEW weights (input untouched)."""
    w = {k: v.astype(np.float64) for k, v in w.items()}
    rng = np.random.default_rng(seed)
    n = len(y)
    for _ in range(epochs):
        order = rng.permutation(n)
        for start in range(0, n, batch_size):
            idx = order[start:start + batch_size]
            xb, yb = X[idx].astype(np.float64), y[idx]
            h = np.maximum(0.0, xb @ w["W1"] + w["b1"])
            logits = h @ w["W2"] + w["b2"]
            logits -= logits.max(axis=1, keepdims=True)
            p = np.exp(logits)
            p /= p.sum(axis=1, keepdims=True)
            p[np.arange(len(yb)), yb] -= 1.0          # dL/dlogits
            p /= len(yb)
            gW2 = h.T @ p
            gb2 = p.sum(axis=0)
            dh = (p @ w["W2"].T) * (h > 0)
            gW1 = xb.T @ dh
            gb1 = dh.sum(axis=0)
            w["W1"] -= lr * gW1
            w["b1"] -= lr * gb1
            w["W2"] -= lr * gW2
            w["b2"] -= lr * gb2
    return {k: v.astype(np.float32) for k, v in w.items()}


# ---------------------------------------------------------------- serialization (the IPFS file)
def serialize(w: Weights, meta: dict | None = None) -> bytes:
    """Canonical file: magic line, JSON header line, then raw little-endian float32 tensors."""
    header = {
        "tensors": [{"name": k, "shape": list(w[k].shape), "dtype": "float32-le"} for k in TENSOR_ORDER],
        "meta": meta or {},
    }
    buf = io.BytesIO()
    buf.write(FILE_MAGIC)
    buf.write(json.dumps(header, sort_keys=True, separators=(",", ":")).encode() + b"\n")
    for k in TENSOR_ORDER:
        buf.write(np.ascontiguousarray(w[k], dtype="<f4").tobytes())
    return buf.getvalue()


def deserialize(data: bytes) -> tuple[Weights, dict]:
    if not data.startswith(FILE_MAGIC):
        raise ValueError("not a fedrobots weights file")
    rest = data[len(FILE_MAGIC):]
    nl = rest.index(b"\n")
    header = json.loads(rest[:nl])
    body = rest[nl + 1:]
    w: Weights = {}
    off = 0
    for t in header["tensors"]:
        count = int(np.prod(t["shape"])) if t["shape"] else 1
        nbytes = count * 4
        if off + nbytes > len(body):
            raise ValueError("truncated weights file")
        w[t["name"]] = np.frombuffer(body[off:off + nbytes], dtype="<f4").reshape(t["shape"]).astype(np.float32)
        off += nbytes
    if off != len(body):
        raise ValueError("trailing bytes in weights file")
    return w, header.get("meta", {})
