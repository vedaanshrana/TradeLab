import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The backend runs on 127.0.0.1:8642 by default (see backend/config.py).
// During `vite dev` we proxy /api, /handshake, /live so the SPA hits localhost
// without any CORS surprise. Set VITE_API_URL to override.
const API = process.env.VITE_API_URL || "http://127.0.0.1:8642";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": { target: API, changeOrigin: false },
      "/handshake": { target: API, changeOrigin: false },
      "/live": { target: API, changeOrigin: false },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    chunkSizeWarningLimit: 900,
  },
});
