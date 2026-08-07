import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The Express server owns /api and serves generated PNGs from /out.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5174,
    proxy: {
      "/api": { target: "http://localhost:5175", changeOrigin: true },
      "/out": { target: "http://localhost:5175", changeOrigin: true },
    },
  },
  build: { outDir: "dist" },
});
