import react from "@vitejs/plugin-react";
import { VitePWA } from "vite-plugin-pwa";
import { defineConfig } from "vite";

import app from "../config/app.json";

// The dev server proxies the API and WebSockets to the FastAPI backend (make dev on :8000).
export default defineConfig({
  plugins: [
    react(),
    VitePWA({
      registerType: "autoUpdate",
      injectRegister: "auto",
      manifest: {
        name: app.name, short_name: app.short_name, description: app.description,
        theme_color: app.theme_color, background_color: app.background_color,
        display: "standalone", orientation: "any", start_url: "/",
        icons: [{ src: "/icon.svg", sizes: "any", type: "image/svg+xml", purpose: "any maskable" }],
      },
      workbox: {
        navigateFallback: "/index.html",
        navigateFallbackDenylist: [/^\/api/, /^\/ws/, /^\/health/, /debug\.html$/, /sensors\.html$/],
        globPatterns: ["**/*.{js,css,html,svg,woff2}"],
        runtimeCaching: [{
          urlPattern: ({ url }) => url.pathname.startsWith("/api/recipes"),
          handler: "NetworkFirst",
          options: { cacheName: "recipes", networkTimeoutSeconds: 4, expiration: { maxEntries: 200 } },
        }],
      },
    }),
  ],
  server: {
    fs: { allow: [".."] },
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
  test: {
    environment: "node",
    include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
    setupFiles: ["src/app/test/setup.ts"],
    environmentOptions: { jsdom: { url: "http://localhost/" } },
  },
});
