"""Offline unit tests (no chain / IPFS needed)."""
import hashlib
import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fedrobots import env  # noqa: E402
from fedrobots.fingerprint import fingerprint, sensor_digest  # noqa: E402
from fedrobots.fl import Update, coordinate_median, fedavg, screen_by_norm, trimmed_mean  # noqa: E402
from fedrobots.ipfs import LocalCAS, cid_digest, cid_v1_raw, IPFSError  # noqa: E402
from fedrobots.merkle import leaf_hash, merkle_proof, merkle_root, verify_proof  # noqa: E402
from fedrobots.model import accuracy, deserialize, init_weights, serialize, train  # noqa: E402


# ------------------------------------------------------------------ fingerprints
def test_fingerprint_deterministic_and_order_independent():
    w = init_weights(1)
    reordered = {k: w[k] for k in reversed(list(w))}
    assert fingerprint(w) == fingerprint(reordered)
    assert len(fingerprint(w)) == 32


def test_fingerprint_avalanche():
    w = init_weights(1)
    w2 = {k: v.copy() for k, v in w.items()}
    w2["W1"][0, 0] = np.nextafter(w2["W1"][0, 0], np.float32(10))  # smallest possible change
    a, b = fingerprint(w), fingerprint(w2)
    diff_bits = bin(int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).count("1")
    assert a != b and 80 < diff_bits < 176  # ~half of 256 bits flip


def test_serialize_roundtrip_preserves_fingerprint():
    w = init_weights(3)
    w2, meta = deserialize(serialize(w, {"kind": "test"}))
    assert meta == {"kind": "test"}
    assert fingerprint(w2) == fingerprint(w)


def test_deserialize_rejects_truncation():
    data = serialize(init_weights(3))
    with pytest.raises(ValueError):
        deserialize(data[:-4])


def test_sensor_digest_changes():
    f = np.arange(8, dtype=np.float32)
    g = f.copy()
    g[3] += 1e-3
    assert sensor_digest(f) != sensor_digest(g)


# ------------------------------------------------------------------ aggregation
def _up(name, val, n):
    w = {k: np.full_like(v, val) for k, v in init_weights(0).items()}
    return Update(name, w, n)


def test_fedavg_is_sample_weighted():
    out = fedavg([_up("0xa", 1.0, 100), _up("0xb", 4.0, 300)])
    assert np.allclose(out["W1"], (1 * 100 + 4 * 300) / 400)


def test_fedavg_order_independent_bitwise():
    ups = [_up("0xa", 0.1, 7), _up("0xb", 0.7, 13), _up("0xc", 0.3, 5)]
    assert fingerprint(fedavg(ups)) == fingerprint(fedavg(list(reversed(ups))))


def test_trimmed_mean_and_median_ignore_outlier():
    ups = [_up(f"0x{i}", 1.0, 10) for i in range(4)] + [_up("0xbad", 1000.0, 10)]
    assert np.allclose(trimmed_mean(ups, 0.2)["W2"], 1.0)
    assert np.allclose(coordinate_median(ups)["W2"], 1.0)
    assert fedavg(ups)["W2"].mean() > 100  # plain FedAvg is dragged away


def test_norm_screen_flags_boosted_update():
    base = init_weights(0)
    rng = np.random.default_rng(0)
    honest = [Update(f"0x{i}", {k: v + rng.normal(0, 0.05, v.shape).astype(np.float32) for k, v in base.items()}, 10)
              for i in range(4)]
    bad = Update("0xbad", {k: v - 4 * rng.normal(0, 0.05, v.shape).astype(np.float32) * 3 for k, v in base.items()}, 10)
    kept, rejected = screen_by_norm(honest + [bad], base)
    assert "0xbad" in rejected and len(kept) == 4


# ------------------------------------------------------------------ merkle
@pytest.mark.parametrize("n", list(range(1, 18)))
def test_merkle_proofs_all_sizes(n):
    leaves = [leaf_hash(f"rec{i}".encode()) for i in range(n)]
    root = merkle_root(leaves)
    for i in range(n):
        proof, bits = merkle_proof(leaves, i)
        assert verify_proof(leaves[i], proof, bits, root)
        assert not verify_proof(leaf_hash(b"forged"), proof, bits, root)
        assert len(proof) <= math.ceil(math.log2(n)) if n > 1 else len(proof) == 0


def test_leaf_and_node_domains_differ():
    a, b = leaf_hash(b"x"), leaf_hash(b"y")
    # an internal node can't be replayed as a leaf: different prefix
    assert hashlib.sha256(b"\x01" + a + b).digest() != leaf_hash(a + b)


# ------------------------------------------------------------------ CIDs / local store
def test_cid_known_vector():
    # CIDv1 raw sha2-256 of b"hello world" (same value `ipfs add --cid-version=1 --raw-leaves` returns)
    assert cid_v1_raw(b"hello world") == "bafkreifzjut3te2nhyekklss27nh3k72ysco7y32koao5eei66wof36n5e"
    assert cid_digest(cid_v1_raw(b"abc")) == hashlib.sha256(b"abc").digest()


def test_local_cas_detects_corruption(tmp_path):
    cas = LocalCAS(tmp_path)
    cid = cas.add(b"model bytes")
    assert cas.cat(cid) == b"model bytes"
    (tmp_path / cid).write_bytes(b"evil bytes")
    with pytest.raises(IPFSError):
        cas.cat(cid)


# ------------------------------------------------------------------ simulation
def test_raycast_hits_obstacle_and_wall():
    arena = env.Arena(np.array([[5.0, 5.0, 1.0]]))
    assert arena.raycast(np.array([2.0, 5.0]), 0.0) == pytest.approx(2.0)          # hits circle at x=4
    assert arena.raycast(np.array([9.0, 2.0]), 0.0) == pytest.approx(1.0)          # wall at x=10
    assert arena.raycast(np.array([2.0, 2.0]), math.pi) == pytest.approx(2.0)      # wall at x=0


def test_expert_rules():
    arena = env.Arena(np.zeros((0, 3)))
    f = env.features(arena, np.array([5.0, 5.0]), 0.0, np.array([5.2, 5.0]))
    assert env.analyse(f) == ("target_reached", "stop")
    f = env.features(arena, np.array([5.0, 5.0]), 0.0, np.array([5.0, 8.0]))       # target to the left
    assert env.analyse(f) == ("target_off_heading", "turn_left")
    f = env.features(arena, np.array([9.5, 5.0]), 0.0, np.array([2.0, 5.0]))        # facing a wall
    assert env.analyse(f)[0] == "obstacle_ahead"


def test_non_iid_label_distributions_differ():
    dists = []
    for i in (0, 4):
        spec = env.spec_for(i)
        rng = np.random.default_rng(spec.seed)
        arena = env.Arena.generate(rng, spec.n_obstacles)
        _, y = env.sample_states(arena, rng, 600, spec.mix)
        dists.append(np.bincount(y, minlength=4) / len(y))
    assert np.abs(dists[0] - dists[1]).sum() > 0.2


def test_mlp_learns_expert():
    X, y = env.make_test_set(n_per_arena=300, seed=1)
    Xt, yt = env.make_test_set(n_per_arena=150, seed=2)
    w0 = init_weights(0)
    w = train(w0, X, y, epochs=25, lr=0.2, batch_size=32, seed=0)
    assert accuracy(w, Xt, yt) > accuracy(w0, Xt, yt) + 0.3
    assert accuracy(w, Xt, yt) > 0.8
