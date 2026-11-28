import { defineConfig } from "vite";

// The dev server proxies the voice WebSocket to the FastAPI backend (make dev on :8000).
export default defineConfig({
  server: {
    proxy: {
      "/ws": { target: "ws://localhost:8000", ws: true },
      "/api": { target: "http://localhost:8000" },
      "/health": { target: "http://localhost:8000" },
    },
  },
  build: {
    rollupOptions: {
      input: { index: "index.html", debug: "debug.html", sensors: "sensors.html" },
    },
  },
  test: { environment: "node", include: ["src/**/*.test.ts"] },
});
