// Connects to the backend over WebSocket exactly like the dashboard does and waits for a pushed snapshot.
const path = require("path");
const { io } = require(path.join(__dirname, "..", "dashboard", "node_modules", "socket.io-client"));
const socket = io("http://127.0.0.1:4000", { transports: ["websocket"] });
const timer = setTimeout(() => { console.log("socket: no snapshot within 5s ✗"); process.exit(1); }, 5000);
socket.on("state", (s) => {
  clearTimeout(timer);
  console.log(`socket: pushed snapshot over WebSocket ✓ (${s.robots.length} robots, ${s.models.length} models, ${s.decisions.length} recent decisions, transport=${socket.io.engine.transport.name})`);
  socket.disconnect();
  process.exit(0);
});
