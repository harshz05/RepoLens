import { spawn } from "node:child_process";
import { once } from "node:events";
import { resolve } from "node:path";

export default async function startWorker() {
  const worker = spawn("python", ["-B", "-m", "services.worker.runner"], {
    cwd: resolve(__dirname, "../../../.."),
    env: { ...process.env, DATABASE_URL: process.env.REPOLENS_SMOKE_DB, GEMINI_API_KEY: "" },
    stdio: "inherit",
    windowsHide: true,
  });
  await once(worker, "spawn");
  const closed = once(worker, "close");
  return async () => {
    if (worker.exitCode === null && worker.signalCode === null) worker.kill();
    await closed;
  };
}
