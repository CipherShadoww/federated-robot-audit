"""IPFS storage.

KuboClient   : talks to a real IPFS node (Kubo) over its HTTP RPC API (127.0.0.1:5001).
LocalCAS     : fallback content-addressed store on disk, used only if no IPFS node runs.

Both produce the SAME CIDs for our files: CIDv1, raw codec, sha2-256 multihash ("bafkrei…").
Our weight files are < 256 KiB (one chunk), so with raw-leaves Kubo's CID equals the raw CID
we compute ourselves. That means any party can recompute a CID from the bytes and check it.
"""
from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path

import requests

RAW_CODEC = 0x55
SHA2_256 = 0x12


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def cid_v1_raw(data: bytes) -> str:
    """CIDv1 = <multibase 'b' base32>( varint(version=1) + varint(codec=raw) + multihash )."""
    digest = hashlib.sha256(data).digest()
    multihash = bytes([SHA2_256, len(digest)]) + digest
    cid_bytes = _varint(1) + _varint(RAW_CODEC) + multihash
    return "b" + base64.b32encode(cid_bytes).decode().lower().rstrip("=")


def cid_digest(cid: str) -> bytes:
    """Extract the sha256 digest from a CIDv1-raw string (to self-verify fetched bytes)."""
    if not cid.startswith("b"):
        raise ValueError("only base32 CIDv1 supported")
    s = cid[1:].upper()
    raw = base64.b32decode(s + "=" * (-len(s) % 8))
    if raw[0] != 1 or raw[1] != RAW_CODEC or raw[2] != SHA2_256 or raw[3] != 32:
        raise ValueError("unsupported CID layout")
    return raw[4:]


class IPFSError(RuntimeError):
    pass


class KuboClient:
    kind = "kubo"

    def __init__(self, api: str = "http://127.0.0.1:5001/api/v0", timeout: float = 10.0):
        self.api = api.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    def available(self) -> bool:
        try:
            return self.session.post(f"{self.api}/id", timeout=1.5).ok
        except requests.RequestException:
            return False

    def add(self, data: bytes) -> str:
        r = self.session.post(
            f"{self.api}/add",
            params={"cid-version": 1, "raw-leaves": "true", "pin": "true", "quieter": "true"},
            files={"file": ("blob", data)},
            timeout=self.timeout,
        )
        if not r.ok:
            raise IPFSError(f"ipfs add failed: {r.status_code} {r.text[:200]}")
        return r.json()["Hash"]

    def cat(self, cid: str) -> bytes:
        r = self.session.post(f"{self.api}/cat", params={"arg": cid}, timeout=self.timeout)
        if not r.ok:
            raise IPFSError(f"ipfs cat {cid} failed: {r.status_code} {r.text[:200]}")
        return r.content


class LocalCAS:
    """Disk store keyed by CID. Verifies content against its CID on every read."""
    kind = "local-cas"

    def __init__(self, root: str | os.PathLike):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def available(self) -> bool:
        return True

    def add(self, data: bytes) -> str:
        cid = cid_v1_raw(data)
        p = self.root / cid
        if not p.exists():
            p.write_bytes(data)
        return cid

    def cat(self, cid: str) -> bytes:
        p = self.root / cid
        if not p.exists():
            raise IPFSError(f"{cid} not found")
        data = p.read_bytes()
        if hashlib.sha256(data).digest() != cid_digest(cid):
            raise IPFSError(f"content for {cid} does not match its CID")
        return data


def get_store(mode: str = "auto", api: str = "http://127.0.0.1:5001/api/v0", local_root: str = "data/ipfs_store"):
    if mode in ("auto", "kubo"):
        k = KuboClient(api)
        if k.available():
            return k
        if mode == "kubo":
            raise IPFSError(f"no IPFS node reachable at {api}")
    return LocalCAS(local_root)
