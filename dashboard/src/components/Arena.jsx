import React from "react";
import { ACTION_ICON } from "../util.js";

// One robot's private world: obstacles, its current target, its pose and recent trail.
export function ArenaView({ arena, t, trail, color, name, robot }) {
  const size = arena?.size ?? 10;
  const flip = (y) => size - y; // world y-up -> SVG y-down
  const heading = t ? (-t.heading * 180) / Math.PI : 0;
  return (
    <div className="arena">
      <div className="arena-head">
        <span className="dot" style={{ background: color }} />
        <strong>{name}</strong>
        {robot && !robot.active && <span className="badge bad">revoked</span>}
        <span className="muted">{arena ? `${arena.obstacles.length} obstacles` : ""}</span>
      </div>
      <div className="arena-role muted">{arena?.role ?? "no layout yet"}</div>
      <svg viewBox={`0 0 ${size} ${size}`} className="arena-svg" role="img" aria-label={`${name} arena`}>
        <rect x="0" y="0" width={size} height={size} className="arena-bg" />
        {arena?.obstacles.map(([x, y, r], i) => (
          <circle key={i} cx={x} cy={flip(y)} r={r} className="obstacle" />
        ))}
        {trail && trail.length > 1 && (
          <polyline
            points={trail.map(([x, y]) => `${x},${flip(y)}`).join(" ")}
            fill="none" stroke={color} strokeOpacity="0.45" strokeWidth="0.08" strokeLinejoin="round"
          />
        )}
        {t && (
          <>
            <g transform={`translate(${t.tx},${flip(t.ty)})`}>
              <circle r="0.6" className="target-ring" />
              <path d="M0,-0.32 L0.09,-0.1 L0.32,-0.1 L0.14,0.04 L0.2,0.28 L0,0.14 L-0.2,0.28 L-0.14,0.04 L-0.32,-0.1 L-0.09,-0.1Z" className="target" />
            </g>
            <g transform={`translate(${t.x},${flip(t.y)}) rotate(${heading})`}>
              <path d="M0.38,0 L-0.25,0.24 L-0.13,0 L-0.25,-0.24Z" fill={color} stroke="var(--surface)" strokeWidth="0.04" />
            </g>
          </>
        )}
      </svg>
      <div className="arena-foot">
        {t ? (
          <>
            <span className={`act ${t.action === t.expert ? "" : "off"}`} title={`expert would do: ${t.expert}`}>
              {ACTION_ICON[t.action]} {t.action}
            </span>
            <span className="muted">{t.trigger}</span>
            <span className="muted">v{t.modelVersion}</span>
          </>
        ) : (
          <span className="muted">waiting for telemetry…</span>
        )}
      </div>
    </div>
  );
}
