import React, { useMemo, useState } from "react";
import { ACTION_ICON, colorFor, pct, short, shortCid, time } from "../util.js";

export function StatTiles({ s }) {
  const tiles = [
    ["Robots", s ? `${s.activeRobots}/${s.robots}` : "-", "active / registered"],
    ["Global model", s?.modelVersion != null ? `v${s.modelVersion}` : "-", "latest published version"],
    ["Test accuracy", pct(s?.accuracy), "unseen arenas"],
    ["Decisions on-chain", s ? s.decisions.toLocaleString() : "-",
      s?.batchedDecisions ? `${s.batchedDecisions} via Merkle batches` : "individually signed"],
    ["Updates", s ? `${s.updatesAccepted} ✓ · ${s.updatesRejected} ✗` : "-", "accepted · rejected"],
    ["Blocks", s?.latestBlock != null ? s.latestBlock.toLocaleString() : "-", `indexed to ${s?.indexedBlock ?? "-"}`],
  ];
  return (
    <div className="tiles">
      {tiles.map(([label, value, sub]) => (
        <div className="tile" key={label}>
          <div className="tile-label">{label}</div>
          <div className="tile-value">{value}</div>
          <div className="tile-sub">{sub}</div>
        </div>
      ))}
    </div>
  );
}

export function RobotTable({ robots, telemetry }) {
  return (
    <table className="tbl">
      <thead>
        <tr>
          <th>Robot</th><th>Address (signing key)</th><th className="num">Decisions</th>
          <th className="num">Updates ✓/✗</th><th>Last on-chain decision</th><th>Status</th>
        </tr>
      </thead>
      <tbody>
        {robots.map((r) => {
          const d = r.lastDecision;
          return (
            <tr key={r.address}>
              <td><span className="dot" style={{ background: colorFor(robots, r.address) }} /> {r.name}</td>
              <td className="mono">{short(r.address, 8)}</td>
              <td className="num">{r.decisions}</td>
              <td className="num">{r.accepted} / <span className={r.rejected ? "bad-text" : ""}>{r.rejected}</span></td>
              <td>{d ? <>{ACTION_ICON[d.action]} {d.action} <span className="muted">· {d.trigger} · v{d.modelVersion ?? "?"}</span></> : <span className="muted">-</span>}</td>
              <td>{r.active ? <span className="badge ok">active</span> : <span className="badge bad" title={r.deactivatedReason}>revoked</span>}
                {telemetry[r.address] && Date.now() - telemetry[r.address].receivedAt < 5000 && <span className="badge live">live</span>}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

export function VerificationPanel({ updates, models }) {
  const byVersion = useMemo(() => {
    const m = new Map();
    for (const u of updates) {
      if (!m.has(u.baseVersion)) m.set(u.baseVersion, []);
      m.get(u.baseVersion).push(u);
    }
    return [...m.entries()].sort((a, b) => b[0] - a[0]);
  }, [updates]);
  if (!byVersion.length) return <p className="muted">No model updates submitted yet.</p>;
  return (
    <div className="verif">
      {byVersion.map(([v, ups]) => {
        const out = models.find((m) => m.version === v + 1);
        return (
          <div className="verif-row" key={v}>
            <div className="verif-ver">
              v{v} → {out ? <strong>v{out.version}</strong> : <span className="muted">pending</span>}
              {out && <div className="muted small">{out.accuracy.toFixed(1)}%</div>}
            </div>
            <div className="chips">
              {ups.map((u) => (
                <span key={u.robot} className={`chip ${u.status}`}
                  title={`${u.name}\nhash ${u.hash}\ncid ${u.cid}\n${u.numSamples} samples\n${u.reason ?? "awaiting verification"}`}>
                  {u.status === "accepted" ? "✓" : u.status === "rejected" ? "✗" : "…"} {u.name}
                  {u.status === "rejected" && <span className="chip-reason">{u.reason}</span>}
                </span>
              ))}
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function DecisionTimeline({ decisions, robots }) {
  const [robot, setRobot] = useState("");
  const [onlyFlagged, setOnlyFlagged] = useState(false);
  const rows = useMemo(() => {
    let list = decisions.slice().reverse();
    if (robot) list = list.filter((d) => d.robot === robot);
    if (onlyFlagged) list = list.filter((d) => !d.official);
    return list.slice(0, 120);
  }, [decisions, robot, onlyFlagged]);
  return (
    <>
      <div className="filters">
        <select value={robot} onChange={(e) => setRobot(e.target.value)} aria-label="Filter by robot">
          <option value="">All robots</option>
          {robots.map((r) => <option key={r.address} value={r.address}>{r.name}</option>)}
        </select>
        <label className="check"><input type="checkbox" checked={onlyFlagged} onChange={(e) => setOnlyFlagged(e.target.checked)} /> only unofficial-model decisions</label>
        <span className="muted small">newest first · last {decisions.length} indexed</span>
      </div>
      <div className="scroll">
        <table className="tbl tight">
          <thead>
            <tr><th>Time</th><th>Robot</th><th className="num">Seq</th><th>Trigger</th><th>Action</th><th>Model</th><th>Tx</th></tr>
          </thead>
          <tbody>
            {rows.map((d) => (
              <tr key={`${d.robot}-${d.seq}`} className={d.official ? "" : "flag"}>
                <td className="muted">{time(d.time)}</td>
                <td><span className="dot" style={{ background: colorFor(robots, d.robot) }} /> {d.name}</td>
                <td className="num mono">{d.seq}</td>
                <td>{d.trigger}</td>
                <td>{ACTION_ICON[d.action]} {d.action}</td>
                <td>{d.official ? <span className="badge ok">v{d.modelVersion}</span> : <span className="badge bad" title={d.modelHash}>unofficial</span>}</td>
                <td className="mono muted" title={`block ${d.block}\n${d.tx}`}>{short(d.tx, 6)}</td>
              </tr>
            ))}
            {!rows.length && <tr><td colSpan="7" className="muted">No individually logged decisions{robot || onlyFlagged ? " match the filter" : " yet"}.</td></tr>}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function BatchPanel({ batches, robots }) {
  if (!batches.length) return null;
  return (
    <div className="scroll short">
      <table className="tbl tight">
        <thead><tr><th>Batch</th><th>Robot</th><th className="num">Decisions</th><th className="num">Seq range</th><th>Merkle root</th><th>IPFS CID</th></tr></thead>
        <tbody>
          {batches.slice().reverse().map((b) => (
            <tr key={b.batchId}>
              <td className="mono">#{b.batchId}</td>
              <td><span className="dot" style={{ background: colorFor(robots, b.robot) }} /> {b.name}</td>
              <td className="num">{b.count}</td>
              <td className="num mono">{b.firstSeq}–{b.firstSeq + b.count - 1}</td>
              <td className="mono" title={b.root}>{short(b.root, 8)}</td>
              <td className="mono muted" title={b.cid}>{shortCid(b.cid)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function AuditPanel({ audit }) {
  if (!audit) return <p className="muted">Run <code>python verify_audit.py</code> to produce an independent audit report.</p>;
  const icon = { PASS: "✓", FAIL: "✗", WARN: "!", INFO: "i" };
  return (
    <>
      <div className={`audit-banner ${audit.failed ? "bad" : "ok"}`}>
        {audit.failed ? `Audit failed: ${audit.failed} check(s)` : "Audit passed: chain + IPFS consistent"}
      </div>
      <ul className="audit">
        {audit.rows.map((r, i) => (
          <li key={i} className={r.status.toLowerCase()}>
            <span className="audit-icon">{icon[r.status]}</span>
            <span className="audit-check">{r.check}</span>
            <span className="audit-detail">{r.detail}</span>
          </li>
        ))}
      </ul>
    </>
  );
}
