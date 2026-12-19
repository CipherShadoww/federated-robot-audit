import { useEffect, useRef, useState } from "react";
import { io } from "socket.io-client";

const TRAIL = 40;

// One WebSocket (Socket.IO) connection to the backend:
//   "state"     -> full snapshot of the on-chain index (sent on connect + on every new event)
//   "telemetry" -> latest robot positions (~7 Hz, off-chain)
//   "arena"     -> a robot's arena layout
export function useFleet() {
  const [connected, setConnected] = useState(false);
  const [snap, setSnap] = useState(null);
  const [telemetry, setTelemetry] = useState({});
  const [arenas, setArenas] = useState({});
  const trails = useRef({});
  const [flash, setFlash] = useState(0);

  useEffect(() => {
    const socket = io({ transports: ["websocket"] });
    socket.on("connect", () => setConnected(true));
    socket.on("disconnect", () => setConnected(false));
    socket.on("state", (s) => {
      setSnap(s);
      if (s.arenas) setArenas((prev) => ({ ...prev, ...s.arenas }));
      setFlash((f) => f + 1);
    });
    socket.on("arena", (a) => setArenas((prev) => ({ ...prev, [a.robot]: a })));
    socket.on("telemetry", (items) => {
      setTelemetry((prev) => {
        const next = { ...prev };
        for (const t of items) {
          next[t.robot] = t;
          const tr = (trails.current[t.robot] ||= []);
          const last = tr[tr.length - 1];
          if (!last || last[0] !== t.x || last[1] !== t.y) tr.push([t.x, t.y]);
          if (tr.length > TRAIL) tr.splice(0, tr.length - TRAIL);
        }
        return next;
      });
    });
    return () => socket.disconnect();
  }, []);

  return { connected, snap, telemetry, arenas, trails: trails.current, flash };
}

export function usePolledJson(url, ms = 4000) {
  const [data, setData] = useState(null);
  useEffect(() => {
    let alive = true;
    const load = () =>
      fetch(url)
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => alive && setData(d))
        .catch(() => {});
    load();
    const id = setInterval(load, ms);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [url, ms]);
  return data;
}
