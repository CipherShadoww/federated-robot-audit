"""Model fingerprints: SHA-256 over CANONICAL weights.

Why not just hash the file? Two files with identical weights can differ in bytes
(metadata, key order, pickle internals) and would give false "tampered" alarms. Hashing a
canonical form (fixed tensor order, name, shape, float32 little-endian) means the same
weights always give the same 32-byte fingerprint, which is what goes on-chain as bytes32.
"""
from __future__ import annotations

import hashlib
import json

import numpy as np

from .model import TENSOR_ORDER, Weights


def fingerprint(w: Weights) -> bytes:
    h = hashlib.sha256()
    h.update(b"fedrobots-model-v1")
    for name in TENSOR_ORDER:
        arr = np.ascontiguousarray(w[name], dtype="<f4")
        h.update(name.encode())
        h.update(json.dumps(list(arr.shape)).encode())
        h.update(arr.tobytes())
    return h.digest()


def sensor_digest(feat: np.ndarray) -> bytes:
    """Commitment to the exact sensor reading behind a decision (raw data stays private)."""
    return hashlib.sha256(b"fedrobots-sensor-v1" + np.ascontiguousarray(feat, dtype="<f4").tobytes()).digest()


def hexstr(b: bytes) -> str:
    return "0x" + b.hex()


def short(b: bytes | str, n: int = 10) -> str:
    s = b if isinstance(b, str) else hexstr(b)
    return s[:n] + "…"
