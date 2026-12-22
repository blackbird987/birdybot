import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Relative asset paths, so one build works from any sub-path and any host.
export default defineConfig({
  base: "./",
  plugins: [react(), tailwindcss()],
  build: { chunkSizeWarningLimit: 1200 },
  server: { host: "127.0.0.1" },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}", "contract/**/*.test.ts"],
    setupFiles: ["src/test-setup.ts"],
    maxWorkers: 2,
    // Only there to end a stuck test. Several sessions share this machine, and
    // the usual 5 s ran out on tests that take 0.3 s.
    testTimeout: 30_000,
  },
});
