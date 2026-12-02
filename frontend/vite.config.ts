import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  server: {
    // Same-origin /api in dev, so the httpOnly session cookie works (nginx does this in Compose).
    proxy: {
      "/api": "http://localhost:8000",
    },
  },
});
