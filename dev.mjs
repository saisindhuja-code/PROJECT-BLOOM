import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.dirname(fileURLToPath(import.meta.url));
const backend = path.join(root, "backend");
const frontend = path.join(root, "frontend");
const apiOnly = process.argv.includes("--api-only");
const production = process.argv.includes("--production");
const localPython = path.join(
  backend,
  ".venv",
  process.platform === "win32" ? "Scripts" : "bin",
  process.platform === "win32" ? "python.exe" : "python",
);
const python = process.env.PYTHON || (existsSync(localPython) ? localPython : process.platform === "win32" ? "python" : "python3");
const port = process.env.PORT || "8000";
const env = {
  ...process.env,
  BLOOM_ENV: production ? "production" : "development",
  BLOOM_ENV_FILE: production ? ".env.production" : ".env.local",
};
const children = [];
let stopping = false;

const apiArgs = ["-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", port];
if (!production) apiArgs.push("--reload");
children.push(spawn(python, apiArgs, { cwd: backend, env, stdio: "inherit" }));

if (!apiOnly) {
  const viteCli = path.join(root, "node_modules", "vite", "bin", "vite.js");
  if (!existsSync(viteCli)) {
    console.error("Vite is not installed. Run npm install before starting Bloom.");
    process.exit(1);
  }
  children.push(
    spawn(process.execPath, [viteCli, "--host", "127.0.0.1"], {
      cwd: frontend,
      env,
      stdio: "inherit",
    }),
  );
}

function stop(exitCode = 0) {
  if (stopping) return;
  stopping = true;
  process.exitCode = exitCode;
  for (const child of children) {
    if (child.exitCode === null) child.kill();
  }
}

for (const child of children) {
  child.on("error", (error) => {
    console.error(`Could not start Bloom service: ${error.message}`);
    stop(1);
  });
  child.on("exit", (code, signal) => {
    if (!stopping) {
      if (code !== 0) console.error(`Bloom service stopped (${signal || `exit ${code}`}).`);
      stop(code ?? 1);
    }
  });
}

process.once("SIGINT", () => stop(0));
process.once("SIGTERM", () => stop(0));
