export const ROBOT_COLORS = ["#2563eb", "#d97706", "#059669", "#db2777", "#7c3aed", "#0891b2", "#65a30d", "#dc2626"];

export const short = (h, n = 6) => (h ? `${h.slice(0, n + 2)}…${h.slice(-4)}` : "-");
export const shortCid = (c) => (c ? `${c.slice(0, 10)}…${c.slice(-5)}` : "-");
export const pct = (x) => (x == null ? "-" : `${x.toFixed(1)}%`);
export const time = (s) => (s ? new Date(s * 1000).toLocaleTimeString() : "-");

export const ACTION_ICON = { forward: "↑", turn_left: "↰", turn_right: "↱", stop: "■" };

export function colorFor(robots, address) {
  const i = robots.findIndex((r) => r.address === address);
  return ROBOT_COLORS[(i < 0 ? 0 : i) % ROBOT_COLORS.length];
}
