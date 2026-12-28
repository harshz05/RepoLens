import { defineConfig } from "@playwright/test";
import { resolve } from "node:path";

const baseURL = "http://127.0.0.1:3100";
const database = process.env.REPOLENS_SMOKE_DB;
if (!database?.startsWith("sqlite+aiosqlite:///")) {
  throw new Error("REPOLENS_SMOKE_DB must point to a disposable SQLite database.");
}

export default defineConfig({
  testDir: "./tests",
  testMatch: "**/*.live.ts",
  outputDir: ".next/playwright-live",
  workers: 1,
  globalSetup: "./tests/support/live-worker.ts",
  timeout: 240_000,
  use: {
    baseURL, channel: process.env.PLAYWRIGHT_CHANNEL,
    actionTimeout: 15_000, trace: "retain-on-failure",
  },
  webServer: [
    {
      command: "python -B -m uvicorn apps.api.app.main:app --host 127.0.0.1 --port 8000",
      cwd: resolve("../.."),
      url: "http://127.0.0.1:8000/",
      env: { DATABASE_URL: database, GEMINI_API_KEY: "", CORS_ORIGINS: baseURL },
    },
    {
      command: "npm run start -- --hostname 127.0.0.1 --port 3100",
      url: baseURL,
    },
  ],
});
