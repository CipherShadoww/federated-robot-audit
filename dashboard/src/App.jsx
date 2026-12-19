import React from "react";
import { useFleet, usePolledJson } from "./useFleet.js";
import { ArenaView } from "./components/Arena.jsx";
import { LearningCurve } from "./components/LearningCurve.jsx";
import { AuditPanel, BatchPanel, DecisionTimeline, RobotTable, StatTiles, VerificationPanel } from "./components/Panels.jsx";
import { colorFor, short } from "./util.js";

function Card({ title, sub, children, className = "" }) {
  return (
    <section className={`card ${className}`}>
      <header className="card-head">
        <h2>{title}</h2>
        {sub && <span className="muted small">{sub}</span>}
      </header>
      {children}
    </section>
  );
}

export default function App() {
  const { connected, snap, telemetry, arenas, trails } = useFleet();
  const audit = usePolledJson("/api/audit", 4000);
  const run = usePolledJson("/api/run", 8000);
  const s = snap?.summary;
  const robots = snap?.robots ?? [];
  const runMatches = run && s && run.contract === s.contract;

  return (
    <div className="page">
      <header className="top">
        <div>
          <h1>Federated Robot Fleet · Audit Dashboard</h1>
          <p className="muted">
            Federated learning across simulated robots · hash-verified model updates · tamper-evident on-chain audit log
          </p>
        </div>
        <div className="conn">
          <span className={`pulse ${connected && !s?.error ? "on" : "off"}`} />
          <div>
            <div>{connected ? (s?.error ? "backend up · chain issue" : "live") : "disconnected"}</div>
            <div className="muted small mono">
              {s?.contract ? `${short(s.contract, 6)} · chain ${s.chainId}` : "no contract"}
            </div>
          </div>
        </div>
      </header>
      {s?.error && <div className="warn-banner">{s.error}</div>}

      <StatTiles s={s} />

      <Card title="Robot activity" sub="off-chain telemetry · each robot lives in its own (non-IID) arena">
        <div className="arenas">
          {robots.length === 0 && <p className="muted">No robots registered yet.</p>}
          {robots.map((r) => (
            <ArenaView key={r.address} name={r.name} robot={r} arena={arenas[r.address]} t={telemetry[r.address]}
              trail={trails[r.address]} color={colorFor(robots, r.address)} />
          ))}
        </div>
      </Card>

      <div className="grid2">
        <Card title="Learning progression" sub="global model accuracy per version (on-chain)">
          <LearningCurve models={snap?.models ?? []} baseline={runMatches ? run.centralized_accuracy * 100 : null} />
          {runMatches && (
            <p className="muted small">
              Run summary: federated {(run.final_accuracy * 100).toFixed(1)}% vs centralized {(run.centralized_accuracy * 100).toFixed(1)}% vs
              local-only mean {(Object.values(run.local_only_accuracy).reduce((a, b) => a + b, 0) / Object.values(run.local_only_accuracy).length * 100).toFixed(1)}%
              {run.gas_per_decision ? ` · ${run.gas_per_decision.toLocaleString()} gas per decision (${run.config.log_mode})` : ""}
            </p>
          )}
        </Card>
        <Card title="Update verification" sub="re-hash IPFS content vs on-chain commitment, then robustness screen">
          <VerificationPanel updates={snap?.updates ?? []} models={snap?.models ?? []} />
        </Card>
      </div>

      <Card title="Robots" sub="identity = Ethereum account; every record is signed by its key">
        <RobotTable robots={robots} telemetry={telemetry} />
      </Card>

      <Card title="Decision timeline" sub="DecisionLogged events: robot · trigger · action · model version">
        <DecisionTimeline decisions={snap?.decisions ?? []} robots={robots} />
      </Card>

      {snap?.batches?.length > 0 && (
        <Card title="Merkle-batched decisions" sub="one root on-chain per batch; full records on IPFS">
          <BatchPanel batches={snap.batches} robots={robots} />
        </Card>
      )}

      <Card title="Independent audit" sub="verify_audit.py: trusts only the chain + content-addressed IPFS data">
        <AuditPanel audit={audit && s && audit.contract === s.contract ? audit : null} />
      </Card>

      <footer className="muted small">
        Chain: Hardhat (Ethereum, chainId 31337) · Storage: IPFS (Kubo) · Backend: Node.js + ethers.js + Socket.IO · UI: React
      </footer>
    </div>
  );
}
