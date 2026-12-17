import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `npm run dev`: the page on :5173, /api and /ws passed to the Python server on :8765
// (`python -m server` from src/). `npm run build`: web/dist, which the server serves at /.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": "http://127.0.0.1:8765",
      "/ws": { target: "ws://127.0.0.1:8765", ws: true },
    },
  },
});
