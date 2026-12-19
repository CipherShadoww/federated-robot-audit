// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title RobotAuditLog
/// @notice Tamper-evident audit log for federated multi-robot learning.
///
/// What goes on-chain (cheap, small, signed):
///   - which robots exist (allowlist, revocable)
///   - the hash + IPFS CID of every global model version (and its test accuracy)
///   - the hash + IPFS CID of every robot's model update, and whether the aggregator accepted it
///   - every robot decision (trigger, action, model hash, per-robot sequence number)
///     OR, in batch mode, one Merkle root per batch of decisions
///
/// What stays off-chain (IPFS): the actual model weights and full decision batches.
///
/// Design notes:
///   - Audit records are EVENTS (cheap, read off-chain). Only values the contract itself
///     must check (allowlist, official model hashes, one-update-per-round) live in STORAGE.
///   - There is no update/delete function: the log is append-only by construction.
///   - Identity = msg.sender, i.e. the robot's own private key signs every record.
contract RobotAuditLog {
    // ------------------------------------------------------------------ types
    struct Robot {
        bool registered;
        bool active;
        uint64 decisionCount; // next sequence number for this robot's decisions
        string name;
    }

    // ------------------------------------------------------------------ state
    address public immutable owner; // the coordinator / aggregator

    mapping(address => Robot) public robots;
    address[] private robotList;

    uint256 public modelsPublished; // number of global model versions published
    mapping(uint256 => bytes32) public globalModelHash; // version => SHA-256 fingerprint
    mapping(uint256 => string) public globalModelCid; // version => IPFS CID
    mapping(bytes32 => bool) public isOfficialModel; // fingerprint => published by owner?

    // baseVersion => robot => fingerprint of the update the robot trained on top of that version
    mapping(uint256 => mapping(address => bytes32)) public updateHash;
    mapping(uint256 => mapping(address => bool)) public updateVerified;

    uint256 public batchCount;
    mapping(uint256 => bytes32) public batchRoot; // batchId => Merkle root of decisions
    mapping(uint256 => address) public batchRobot; // batchId => robot that anchored it

    // ------------------------------------------------------------------ events
    event RobotRegistered(address indexed robot, string name);
    event RobotDeactivated(address indexed robot, string reason);

    event GlobalModelPublished(
        uint256 indexed version,
        bytes32 modelHash,
        string cid,
        uint32 accuracyBps, // test accuracy in basis points (9350 = 93.50%)
        uint32 numUpdates // how many robot updates were aggregated into it
    );

    event ModelUpdateSubmitted(
        address indexed robot,
        uint256 indexed baseVersion,
        bytes32 updateHash,
        string cid,
        uint32 numSamples
    );

    event UpdateVerified(address indexed robot, uint256 indexed baseVersion, bool accepted, string reason);

    event DecisionLogged(
        address indexed robot,
        uint64 indexed seq,
        bytes32 indexed modelHash,
        bool officialModel,
        string trigger,
        string action,
        bytes32 sensorDigest,
        uint256 timestamp
    );

    event DecisionBatchAnchored(
        address indexed robot,
        uint256 indexed batchId,
        bytes32 merkleRoot,
        uint64 firstSeq,
        uint32 count,
        string cid
    );

    // ------------------------------------------------------------------ errors
    error NotOwner();
    error NotActiveRobot();
    error AlreadyRegistered();
    error UnknownRobot();
    error NoModelYet();
    error StaleBaseVersion(uint256 given, uint256 latest);
    error AlreadySubmitted();
    error NoSuchUpdate();
    error AlreadyVerified();
    error EmptyBatch();
    error ZeroHash();

    // ------------------------------------------------------------------ modifiers
    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }

    modifier onlyActiveRobot() {
        if (!robots[msg.sender].active) revert NotActiveRobot();
        _;
    }

    constructor() {
        owner = msg.sender;
    }

    // ------------------------------------------------------------------ robot registry
    function registerRobot(address robot, string calldata name) external onlyOwner {
        if (robots[robot].registered) revert AlreadyRegistered();
        robots[robot] = Robot({registered: true, active: true, decisionCount: 0, name: name});
        robotList.push(robot);
        emit RobotRegistered(robot, name);
    }

    /// @notice Revoke a robot (e.g. its key was stolen). Its past records stay; new ones are refused.
    function deactivateRobot(address robot, string calldata reason) external onlyOwner {
        if (!robots[robot].registered) revert UnknownRobot();
        robots[robot].active = false;
        emit RobotDeactivated(robot, reason);
    }

    function getRobots() external view returns (address[] memory) {
        return robotList;
    }

    // ------------------------------------------------------------------ federated learning
    /// @notice Coordinator publishes a new global model version (version numbers start at 0).
    function publishGlobal(bytes32 modelHash, string calldata cid, uint32 accuracyBps, uint32 numUpdates)
        external
        onlyOwner
        returns (uint256 version)
    {
        if (modelHash == bytes32(0)) revert ZeroHash();
        version = modelsPublished;
        globalModelHash[version] = modelHash;
        globalModelCid[version] = cid;
        isOfficialModel[modelHash] = true;
        modelsPublished = version + 1;
        emit GlobalModelPublished(version, modelHash, cid, accuracyBps, numUpdates);
    }

    function latestVersion() public view returns (uint256) {
        if (modelsPublished == 0) revert NoModelYet();
        return modelsPublished - 1;
    }

    /// @notice A robot commits to its locally trained update (weights live on IPFS under `cid`).
    function submitUpdate(uint256 baseVersion, bytes32 hash_, string calldata cid, uint32 numSamples)
        external
        onlyActiveRobot
    {
        uint256 latest = latestVersion();
        if (baseVersion != latest) revert StaleBaseVersion(baseVersion, latest);
        if (hash_ == bytes32(0)) revert ZeroHash();
        if (updateHash[baseVersion][msg.sender] != bytes32(0)) revert AlreadySubmitted();
        updateHash[baseVersion][msg.sender] = hash_;
        emit ModelUpdateSubmitted(msg.sender, baseVersion, hash_, cid, numSamples);
    }

    /// @notice Coordinator records whether a robot's update passed verification (hash match, robustness checks).
    function recordVerification(address robot, uint256 baseVersion, bool accepted, string calldata reason)
        external
        onlyOwner
    {
        if (updateHash[baseVersion][robot] == bytes32(0)) revert NoSuchUpdate();
        if (updateVerified[baseVersion][robot]) revert AlreadyVerified();
        updateVerified[baseVersion][robot] = true;
        emit UpdateVerified(robot, baseVersion, accepted, reason);
    }

    // ------------------------------------------------------------------ decisions
    /// @notice Log one decision. `seq` is assigned on-chain so gaps / reordering are impossible to hide.
    function logDecision(
        bytes32 modelHash,
        string calldata trigger,
        string calldata action,
        bytes32 sensorDigest
    ) external onlyActiveRobot returns (uint64 seq) {
        Robot storage r = robots[msg.sender];
        seq = r.decisionCount;
        r.decisionCount = seq + 1;
        emit DecisionLogged(
            msg.sender, seq, modelHash, isOfficialModel[modelHash], trigger, action, sensorDigest, block.timestamp
        );
    }

    /// @notice Scalable mode: anchor a Merkle root over `count` decisions (full records on IPFS).
    function anchorDecisionBatch(bytes32 merkleRoot, uint32 count, string calldata cid)
        external
        onlyActiveRobot
        returns (uint256 batchId)
    {
        if (count == 0) revert EmptyBatch();
        if (merkleRoot == bytes32(0)) revert ZeroHash();
        Robot storage r = robots[msg.sender];
        uint64 firstSeq = r.decisionCount;
        r.decisionCount = firstSeq + count;
        batchId = batchCount++;
        batchRoot[batchId] = merkleRoot;
        batchRobot[batchId] = msg.sender;
        emit DecisionBatchAnchored(msg.sender, batchId, merkleRoot, firstSeq, count, cid);
    }

    /// @notice Check a Merkle inclusion proof for one decision against an anchored batch root.
    /// @param leafHash  sha256(0x00 || canonical decision bytes)
    /// @param proof     sibling hashes from leaf level upward (levels where the node had no sibling are skipped)
    /// @param leftBits  bit i = 1 if proof[i] is the LEFT sibling
    /// Internal nodes are sha256(0x01 || left || right): the 0x00/0x01 prefixes stop a leaf
    /// from being passed off as an internal node (second-preimage attack on Merkle trees).
    function verifyDecisionInclusion(uint256 batchId, bytes32 leafHash, bytes32[] calldata proof, uint256 leftBits)
        external
        view
        returns (bool)
    {
        bytes32 node = leafHash;
        for (uint256 i = 0; i < proof.length; i++) {
            if ((leftBits >> i) & 1 == 1) {
                node = sha256(abi.encodePacked(bytes1(0x01), proof[i], node));
            } else {
                node = sha256(abi.encodePacked(bytes1(0x01), node, proof[i]));
            }
        }
        return node == batchRoot[batchId];
    }
}
