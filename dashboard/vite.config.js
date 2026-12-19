import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In dev (`npm run dev`, port 5173) API and WebSocket calls are proxied to the backend.
// In production the backend serves the built files itself (port 4000).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": "http://127.0.0.1:4000",
      "/socket.io": { target: "http://127.0.0.1:4000", ws: true },
    },
  },
});
