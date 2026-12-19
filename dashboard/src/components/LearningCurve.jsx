import React, { useState } from "react";

// Global-model test accuracy per published version (straight from GlobalModelPublished events).
export function LearningCurve({ models, baseline }) {
  const [hover, setHover] = useState(null);
  const W = 560, H = 220, L = 40, R = 14, T = 14, B = 30;
  const n = Math.max(models.length - 1, 1);
  const x = (v) => L + ((W - L - R) * v) / n;
  const y = (a) => T + (H - T - B) * (1 - a / 100);
  const ticks = [0, 25, 50, 75, 100];
  const path = models.map((m, i) => `${i ? "L" : "M"}${x(m.version)},${y(m.accuracy)}`).join(" ");
  const h = hover != null ? models[hover] : null;

  return (
    <div className="chart-wrap">
      <svg viewBox={`0 0 ${W} ${H}`} className="chart" onMouseLeave={() => setHover(null)}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={L} x2={W - R} y1={y(t)} y2={y(t)} className="grid" />
            <text x={L - 6} y={y(t) + 4} className="axis" textAnchor="end">{t}%</text>
          </g>
        ))}
        {baseline != null && (
          <g>
            <line x1={L} x2={W - R} y1={y(baseline)} y2={y(baseline)} className="baseline" />
            <text x={W - R} y={y(baseline) - 5} className="axis" textAnchor="end">centralized {baseline.toFixed(1)}%</text>
          </g>
        )}
        {models.length > 0 && <path d={path} className="line" />}
        {models.map((m, i) => (
          <g key={m.version} onMouseEnter={() => setHover(i)}>
            <rect x={x(m.version) - 12} y={T} width={24} height={H - T - B} fill="transparent" />
            <circle cx={x(m.version)} cy={y(m.accuracy)} r={hover === i ? 5 : 3.5} className="pt" />
            {(models.length <= 12 || m.version % 2 === 0) && (
              <text x={x(m.version)} y={H - 10} className="axis" textAnchor="middle">v{m.version}</text>
            )}
          </g>
        ))}
      </svg>
      <div className="chart-tip">
        {h ? (
          <>
            <strong>v{h.version}</strong> · {h.accuracy.toFixed(2)}% · {h.numUpdates} updates aggregated · block {h.block}
          </>
        ) : models.length ? (
          <span className="muted">hover a point for details · {models.length} versions on-chain</span>
        ) : (
          <span className="muted">no global model published yet</span>
        )}
      </div>
    </div>
  );
}
