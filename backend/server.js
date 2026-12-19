// Robot audit backend
// ───────────────────
// 1. INDEXER   polls the Hardhat node for RobotAuditLog event logs (eth_getLogs over block
//              ranges), decodes them with the contract ABI and keeps an in-memory index.
//              (ethers' contract.on(...) would also work; explicit polling is how production
//              indexers stay correct across restarts and reorgs.)
// 2. REST API  /api/summary, /api/robots, /api/models, /api/updates, /api/decisions, ...
// 3. WEBSOCKET Socket.IO pushes a fresh state snapshot whenever new on-chain events arrive,
//              and robot telemetry (positions) at ~7 Hz.
// 4. STATIC    serves the built React dashboard (../dashboard/dist).
//
// The chain is the source of truth. This index is a disposable cache: delete it and it is
// rebuilt from the logs, which is exactly why an edited copy can always be caught.
const fs = require("fs");
const path = require("path");
const http = require("http");
const express = require("express");
const { Server } = require("socket.io");
const { ethers } = require("ethers");

const PORT = Number(process.env.PORT || 4000);
const DEPLOYMENT = process.env.DEPLOYMENT || path.join(__dirname, "..", "deployments", "localhost.json");
const AUDIT_REPORT = path.join(__dirname, "..", "data", "audit_report.json");
const RUN_SUMMARY = path.join(__dirname, "..", "data", "run_summary.json");
const DIST = path.join(__dirname, "..", "dashboard", "dist");
const POLL_MS = 700;
const MAX_DECISIONS = 3000;
const BLOCK_RANGE = 2000;

// ───────────────────────────────────────────── state
let dep = null;
let depMtime = 0;
let provider = null;
let iface = null;
let state = emptyState();
const tsCache = new Map();

function emptyState() {
  return {
    robots: {}, // address -> robot
    models: [], // [{version, hash, cid, accuracy, numUpdates, block, tx}]
    modelByHash: {},
    updates: {}, // `${robot}:${base}` -> update
    decisions: [], // newest last
    batches: [],
    arenas: {},
    telemetry: {},
    indexedBlock: null,
    latestBlock: null,
    totals: { decisions: 0, individual: 0, batched: 0, official: 0, unofficial: 0 },
    lastEventAt: null,
    error: null,
  };
}

function loadDeployment() {
  try {
    const st = fs.statSync(DEPLOYMENT);
    if (dep && st.mtimeMs === depMtime) return false;
    dep = JSON.parse(fs.readFileSync(DEPLOYMENT, "utf8"));
    depMtime = st.mtimeMs;
    provider = new ethers.JsonRpcProvider(dep.rpcUrl, undefined, { staticNetwork: true, polling: false });
    iface = new ethers.Interface(dep.abi);
    state = emptyState();
    tsCache.clear();
    state.indexedBlock = dep.deployBlock - 1;
    console.log(`[indexer] tracking ${dep.address} from block ${dep.deployBlock}`);
    return true;
  } catch (e) {
    if (dep === null) state.error = `waiting for ${path.basename(DEPLOYMENT)} (deploy the contract)`;
    return false;
  }
}

const nameOf = (addr) => state.robots[addr]?.name || addr.slice(0, 10);

async function blockTime(n) {
  if (tsCache.has(n)) return tsCache.get(n);
  const b = await provider.getBlock(n);
  const t = Number(b.timestamp);
  tsCache.set(n, t);
  return t;
}

// ───────────────────────────────────────────── event handlers
async function handle(ev, log) {
  const a = ev.args;
  const base = { block: log.blockNumber, tx: log.transactionHash };
  switch (ev.name) {
    case "RobotRegistered":
      state.robots[a.robot] = {
        address: a.robot, name: a.name, active: true, decisions: 0, lastDecision: null,
        accepted: 0, rejected: 0, registeredBlock: log.blockNumber,
      };
      break;
    case "RobotDeactivated":
      if (state.robots[a.robot]) Object.assign(state.robots[a.robot], { active: false, deactivatedReason: a.reason });
      break;
    case "GlobalModelPublished": {
      const m = {
        version: Number(a.version), hash: a.modelHash, cid: a.cid,
        accuracy: Number(a.accuracyBps) / 100, numUpdates: Number(a.numUpdates),
        time: await blockTime(log.blockNumber), ...base,
      };
      state.models.push(m);
      state.modelByHash[m.hash] = m.version;
      break;
    }
    case "ModelUpdateSubmitted":
      state.updates[`${a.robot}:${a.baseVersion}`] = {
        robot: a.robot, name: nameOf(a.robot), baseVersion: Number(a.baseVersion), hash: a.updateHash,
        cid: a.cid, numSamples: Number(a.numSamples), status: "pending", reason: null, ...base,
      };
      break;
    case "UpdateVerified": {
      const u = state.updates[`${a.robot}:${a.baseVersion}`];
      if (u) Object.assign(u, { status: a.accepted ? "accepted" : "rejected", reason: a.reason });
      const r = state.robots[a.robot];
      if (r) a.accepted ? r.accepted++ : r.rejected++;
      break;
    }
    case "DecisionLogged": {
      const d = {
        robot: a.robot, name: nameOf(a.robot), seq: Number(a.seq), modelHash: a.modelHash,
        modelVersion: state.modelByHash[a.modelHash] ?? null, official: a.officialModel,
        trigger: a.trigger, action: a.action, sensorDigest: a.sensorDigest,
        time: Number(a.timestamp), ...base,
      };
      state.decisions.push(d);
      if (state.decisions.length > MAX_DECISIONS) state.decisions.splice(0, state.decisions.length - MAX_DECISIONS);
      state.totals.decisions++;
      state.totals.individual++;
      d.official ? state.totals.official++ : state.totals.unofficial++;
      const r = state.robots[a.robot];
      if (r) { r.decisions++; r.lastDecision = d; }
      break;
    }
    case "DecisionBatchAnchored": {
      const b = {
        robot: a.robot, name: nameOf(a.robot), batchId: Number(a.batchId), root: a.merkleRoot,
        firstSeq: Number(a.firstSeq), count: Number(a.count), cid: a.cid,
        time: await blockTime(log.blockNumber), ...base,
      };
      state.batches.push(b);
      state.totals.decisions += b.count;
      state.totals.batched += b.count;
      const r = state.robots[a.robot];
      if (r) r.decisions += b.count;
      break;
    }
    default:
      return false;
  }
  return true;
}

// ───────────────────────────────────────────── indexer loop
let polling = false;
async function poll() {
  if (polling) return;
  polling = true;
  try {
    loadDeployment();
    if (!dep) return;
    const latest = await provider.getBlockNumber();
    if (state.indexedBlock !== null && latest < state.indexedBlock) {
      console.log("[indexer] chain went backwards (node restarted?), re-indexing");
      dep = null;
      depMtime = 0;
      loadDeployment();
      if (!dep) return;
    }
    state.latestBlock = latest;
    state.error = null;
    let changed = false;
    while (state.indexedBlock < latest) {
      const from = state.indexedBlock + 1;
      const to = Math.min(latest, from + BLOCK_RANGE - 1);
      const logs = await provider.getLogs({ address: dep.address, fromBlock: from, toBlock: to });
      for (const log of logs) {
        const ev = iface.parseLog(log);
        if (ev && (await handle(ev, log))) changed = true;
      }
      state.indexedBlock = to;
    }
    if (changed) {
      state.lastEventAt = Date.now();
      io.emit("state", snapshot());
    }
  } catch (e) {
    const msg = e.shortMessage || e.message;
    if (state.error !== msg) console.log(`[indexer] ${msg}`);
    state.error = msg.includes("ECONNREFUSED") || msg.includes("fetch") ? "Ethereum node not reachable at " + (dep?.rpcUrl || "?") : msg;
  } finally {
    polling = false;
  }
}

// ───────────────────────────────────────────── views
function summary() {
  const ups = Object.values(state.updates);
  const latestModel = state.models[state.models.length - 1];
  const robots = Object.values(state.robots);
  return {
    contract: dep?.address ?? null, chainId: dep?.chainId ?? null, rpcUrl: dep?.rpcUrl ?? null,
    deployBlock: dep?.deployBlock ?? null, latestBlock: state.latestBlock, indexedBlock: state.indexedBlock,
    robots: robots.length, activeRobots: robots.filter((r) => r.active).length,
    modelVersion: latestModel?.version ?? null, accuracy: latestModel?.accuracy ?? null,
    decisions: state.totals.decisions, individualDecisions: state.totals.individual,
    batchedDecisions: state.totals.batched, unofficialDecisions: state.totals.unofficial,
    updatesAccepted: ups.filter((u) => u.status === "accepted").length,
    updatesRejected: ups.filter((u) => u.status === "rejected").length,
    updatesPending: ups.filter((u) => u.status === "pending").length,
    batches: state.batches.length, lastEventAt: state.lastEventAt, error: state.error,
  };
}

function snapshot(decisionLimit = 250) {
  return {
    summary: summary(),
    robots: Object.values(state.robots),
    models: state.models,
    updates: Object.values(state.updates).sort((a, b) => a.baseVersion - b.baseVersion || a.name.localeCompare(b.name)),
    decisions: state.decisions.slice(-decisionLimit),
    batches: state.batches.slice(-100),
    arenas: state.arenas,
  };
}

function readJson(p) {
  try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return null; }
}

// ───────────────────────────────────────────── HTTP + WebSocket
const app = express();
app.use(express.json({ limit: "1mb" }));
const server = http.createServer(app);
const io = new Server(server, { cors: { origin: "*" } });

app.get("/api/health", (_req, res) => res.json({ ok: true, deployment: !!dep, indexedBlock: state.indexedBlock }));
app.get("/api/summary", (_req, res) => res.json(summary()));
app.get("/api/robots", (_req, res) =>
  res.json(Object.values(state.robots).map((r) => ({ ...r, telemetry: state.telemetry[r.address] || null }))));
app.get("/api/models", (_req, res) => res.json(state.models));
app.get("/api/updates", (_req, res) => res.json(snapshot().updates));
app.get("/api/batches", (_req, res) => res.json(state.batches));
app.get("/api/arenas", (_req, res) => res.json(state.arenas));
app.get("/api/decisions", (req, res) => {
  const limit = Math.min(Number(req.query.limit || 200), MAX_DECISIONS);
  let list = state.decisions;
  if (req.query.robot) list = list.filter((d) => d.robot.toLowerCase() === String(req.query.robot).toLowerCase() || d.name === req.query.robot);
  if (req.query.action) list = list.filter((d) => d.action === req.query.action);
  res.json(list.slice(-limit).reverse());
});
app.get("/api/audit", (_req, res) => res.json(readJson(AUDIT_REPORT)));
app.get("/api/run", (_req, res) => res.json(readJson(RUN_SUMMARY)));

// Off-chain telemetry from the simulator (positions are operational data, not audit data).
const pendingTelemetry = {};
app.post("/api/telemetry", (req, res) => {
  const t = req.body;
  if (t && t.robot) {
    state.telemetry[t.robot] = { ...t, receivedAt: Date.now() };
    pendingTelemetry[t.robot] = state.telemetry[t.robot];
  }
  res.sendStatus(204);
});
app.post("/api/arena", (req, res) => {
  const a = req.body;
  if (a && a.robot) {
    state.arenas[a.robot] = a;
    io.emit("arena", a);
  }
  res.sendStatus(204);
});
app.post("/api/round", (req, res) => {
  io.emit("round", req.body);
  res.sendStatus(204);
});

setInterval(() => {
  const items = Object.values(pendingTelemetry);
  if (items.length) {
    io.emit("telemetry", items);
    for (const k of Object.keys(pendingTelemetry)) delete pendingTelemetry[k];
  }
}, 150);

io.on("connection", (socket) => {
  socket.emit("state", snapshot());
  socket.emit("telemetry", Object.values(state.telemetry));
});

if (fs.existsSync(DIST)) {
  app.use(express.static(DIST));
  app.get(/^\/(?!api|socket\.io).*/, (_req, res) => res.sendFile(path.join(DIST, "index.html")));
} else {
  app.get("/", (_req, res) => res.type("text").send("Dashboard not built yet: cd dashboard && npm run build"));
}

server.listen(PORT, "127.0.0.1", () => {
  console.log(`[backend] http://127.0.0.1:${PORT}  (deployment file: ${DEPLOYMENT})`);
  loadDeployment();
  poll();
  setInterval(poll, POLL_MS);
});
