"""Merkle tree for batching decisions (must match RobotAuditLog.verifyDecisionInclusion).

leaf  = sha256(0x00 || record_bytes)
node  = sha256(0x01 || left || right)
odd   : the last node of a level is carried up unchanged (no duplication)

The 0x00/0x01 domain-separation prefixes stop an attacker presenting an internal node as
a leaf (the classic Merkle second-preimage trick).
"""
from __future__ import annotations

import hashlib
import json


def canonical(record: dict) -> bytes:
    return json.dumps(record, sort_keys=True, separators=(",", ":")).encode()


def leaf_hash(data: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + data).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


def merkle_root(leaves: list[bytes]) -> bytes:
    if not leaves:
        raise ValueError("empty tree")
    level = list(leaves)
    while len(level) > 1:
        level = [node_hash(level[i], level[i + 1]) if i + 1 < len(level) else level[i]
                 for i in range(0, len(level), 2)]
    return level[0]


def merkle_proof(leaves: list[bytes], index: int) -> tuple[list[bytes], int]:
    """Returns (siblings bottom-up, left_bits) where bit i = 1 if siblings[i] is on the LEFT."""
    level = list(leaves)
    idx = index
    proof: list[bytes] = []
    left_bits = 0
    while len(level) > 1:
        sib = idx ^ 1
        if sib < len(level):
            if sib < idx:
                left_bits |= 1 << len(proof)
            proof.append(level[sib])
        level = [node_hash(level[i], level[i + 1]) if i + 1 < len(level) else level[i]
                 for i in range(0, len(level), 2)]
        idx //= 2
    return proof, left_bits


def verify_proof(leaf: bytes, proof: list[bytes], left_bits: int, root: bytes) -> bool:
    node = leaf
    for i, sib in enumerate(proof):
        node = node_hash(sib, node) if (left_bits >> i) & 1 else node_hash(node, sib)
    return node == root
