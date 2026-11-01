import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// "npm run build" writes the app into the Python package, where
// "teststation serve" hands it to the browser. "npm run dev" serves it from
// here with hot reload and sends /api requests on to that same Flask server.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../src/teststation/web",
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
});
