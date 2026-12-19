const { expect } = require("chai");
const { ethers } = require("hardhat");
const { loadFixture } = require("@nomicfoundation/hardhat-toolbox/network-helpers");
const { anyValue } = require("@nomicfoundation/hardhat-chai-matchers/withArgs");

const h = (s) => ethers.sha256(ethers.toUtf8Bytes(s)); // a bytes32 "fingerprint" for tests

// Same Merkle construction as robots/fedrobots/merkle.py:
// leaf = sha256(0x00||data), node = sha256(0x01||L||R), odd node is carried up unchanged.
function leafHash(data) {
  return ethers.sha256(ethers.concat(["0x00", ethers.toUtf8Bytes(data)]));
}
function nodeHash(l, r) {
  return ethers.sha256(ethers.concat(["0x01", l, r]));
}
function buildProof(leaves, index) {
  let level = leaves.slice();
  let idx = index;
  const proof = [];
  let leftBits = 0n;
  while (level.length > 1) {
    const next = [];
    for (let i = 0; i < level.length; i += 2) {
      if (i + 1 < level.length) next.push(nodeHash(level[i], level[i + 1]));
      else next.push(level[i]);
    }
    const sib = idx ^ 1;
    if (sib < level.length) {
      if (sib < idx) leftBits |= 1n << BigInt(proof.length);
      proof.push(level[sib]);
    }
    idx = Math.floor(idx / 2);
    level = next;
  }
  return { root: level[0], proof, leftBits };
}

describe("RobotAuditLog", function () {
  async function deployFixture() {
    const [owner, r1, r2, outsider] = await ethers.getSigners();
    const C = await ethers.getContractFactory("RobotAuditLog");
    const c = await C.deploy();
    await c.registerRobot(r1.address, "robot-1");
    await c.registerRobot(r2.address, "robot-2");
    return { c, owner, r1, r2, outsider };
  }

  async function withModelFixture() {
    const f = await deployFixture();
    await f.c.publishGlobal(h("model-v0"), "cid-v0", 2500, 0);
    return f;
  }

  describe("registry", function () {
    it("only the owner can register robots", async function () {
      const { c, outsider } = await loadFixture(deployFixture);
      await expect(c.connect(outsider).registerRobot(outsider.address, "x")).to.be.revertedWithCustomError(c, "NotOwner");
    });

    it("rejects double registration and lists robots", async function () {
      const { c, r1, r2 } = await loadFixture(deployFixture);
      await expect(c.registerRobot(r1.address, "again")).to.be.revertedWithCustomError(c, "AlreadyRegistered");
      expect(await c.getRobots()).to.deep.equal([r1.address, r2.address]);
    });

    it("a deactivated robot can no longer write", async function () {
      const { c, r1 } = await loadFixture(withModelFixture);
      await expect(c.deactivateRobot(r1.address, "key compromised"))
        .to.emit(c, "RobotDeactivated")
        .withArgs(r1.address, "key compromised");
      await expect(c.connect(r1).logDecision(h("model-v0"), "t", "a", h("s"))).to.be.revertedWithCustomError(c, "NotActiveRobot");
    });
  });

  describe("federated learning records", function () {
    it("publishes versions and marks them official", async function () {
      const { c } = await loadFixture(deployFixture);
      await expect(c.latestVersion()).to.be.revertedWithCustomError(c, "NoModelYet");
      await expect(c.publishGlobal(h("m0"), "cid0", 2500, 0)).to.emit(c, "GlobalModelPublished").withArgs(0, h("m0"), "cid0", 2500, 0);
      await c.publishGlobal(h("m1"), "cid1", 8000, 2);
      expect(await c.latestVersion()).to.equal(1);
      expect(await c.globalModelHash(1)).to.equal(h("m1"));
      expect(await c.isOfficialModel(h("m1"))).to.equal(true);
      expect(await c.isOfficialModel(h("random"))).to.equal(false);
    });

    it("only active robots submit, once per round, on the latest version", async function () {
      const { c, r1, outsider } = await loadFixture(withModelFixture);
      await expect(c.connect(outsider).submitUpdate(0, h("u"), "cid", 10)).to.be.revertedWithCustomError(c, "NotActiveRobot");
      await expect(c.connect(r1).submitUpdate(0, h("u1"), "cid-u1", 300))
        .to.emit(c, "ModelUpdateSubmitted")
        .withArgs(r1.address, 0, h("u1"), "cid-u1", 300);
      await expect(c.connect(r1).submitUpdate(0, h("u1b"), "cid", 300)).to.be.revertedWithCustomError(c, "AlreadySubmitted");
      await c.publishGlobal(h("m1"), "cid1", 9000, 1);
      await expect(c.connect(r1).submitUpdate(0, h("late"), "cid", 1))
        .to.be.revertedWithCustomError(c, "StaleBaseVersion")
        .withArgs(0, 1);
    });

    it("owner records verification exactly once per submitted update", async function () {
      const { c, r1, r2 } = await loadFixture(withModelFixture);
      await expect(c.recordVerification(r1.address, 0, true, "ok")).to.be.revertedWithCustomError(c, "NoSuchUpdate");
      await c.connect(r1).submitUpdate(0, h("u1"), "cid", 1);
      await expect(c.connect(r2).recordVerification(r1.address, 0, true, "ok")).to.be.revertedWithCustomError(c, "NotOwner");
      await expect(c.recordVerification(r1.address, 0, false, "hash mismatch"))
        .to.emit(c, "UpdateVerified")
        .withArgs(r1.address, 0, false, "hash mismatch");
      await expect(c.recordVerification(r1.address, 0, true, "ok")).to.be.revertedWithCustomError(c, "AlreadyVerified");
    });
  });

  describe("decisions", function () {
    it("assigns contiguous per-robot sequence numbers and flags unofficial models", async function () {
      const { c, r1, r2 } = await loadFixture(withModelFixture);
      await expect(c.connect(r1).logDecision(h("model-v0"), "obstacle_ahead", "turn_left", h("s0")))
        .to.emit(c, "DecisionLogged")
        .withArgs(r1.address, 0, h("model-v0"), true, "obstacle_ahead", "turn_left", h("s0"), anyValue);
      await expect(c.connect(r1).logDecision(h("rogue-model"), "path_clear", "forward", h("s1")))
        .to.emit(c, "DecisionLogged")
        .withArgs(r1.address, 1, h("rogue-model"), false, "path_clear", "forward", h("s1"), anyValue);
      await expect(c.connect(r2).logDecision(h("model-v0"), "t", "a", h("s"))).to.emit(c, "DecisionLogged").withArgs(r2.address, 0, h("model-v0"), true, "t", "a", h("s"), anyValue);
      expect((await c.robots(r1.address)).decisionCount).to.equal(2);
    });

    it("anchors Merkle batches and verifies inclusion proofs on-chain", async function () {
      const { c, r1 } = await loadFixture(withModelFixture);
      await c.connect(r1).logDecision(h("model-v0"), "t", "a", h("s")); // seq 0 logged individually
      const records = ["d0", "d1", "d2", "d3", "d4"].map(leafHash); // odd count exercises carry-up
      const { root } = buildProof(records, 0);
      await expect(c.connect(r1).anchorDecisionBatch(root, records.length, "cid-batch"))
        .to.emit(c, "DecisionBatchAnchored")
        .withArgs(r1.address, 0, root, 1, 5, "cid-batch");
      expect((await c.robots(r1.address)).decisionCount).to.equal(6);

      for (let i = 0; i < records.length; i++) {
        const p = buildProof(records, i);
        expect(await c.verifyDecisionInclusion(0, records[i], p.proof, p.leftBits)).to.equal(true);
      }
      const p = buildProof(records, 2);
      expect(await c.verifyDecisionInclusion(0, leafHash("forged"), p.proof, p.leftBits)).to.equal(false);
      await expect(c.connect(r1).anchorDecisionBatch(root, 0, "x")).to.be.revertedWithCustomError(c, "EmptyBatch");
    });
  });
});
