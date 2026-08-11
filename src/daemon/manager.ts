// Daemon process management.
//
// Spawns a fully detached daemon child, tracks it via a PID file, and provides
// stop/status/log. This keeps the CLI calls short and returning so they can be
// driven from a shell without blocking.

import { spawn } from "node:child_process";
import { existsSync, readFileSync, writeFileSync, unlinkSync, mkdirSync, openSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { CONFIG_DIR } from "../config.js";
import { logger } from "../logger.js";

const READY_TIMEOUT_MS = 20_000;

export function pidFile(dir: string): string {
  return resolve(dir, CONFIG_DIR, "daemon.pid");
}

export function logFile(dir: string): string {
  return resolve(dir, CONFIG_DIR, "daemon.log");
}

function readPid(dir: string): number | null {
  const file = pidFile(dir);
  try {
    const pid = Number(readFileSync(file, "utf-8").trim());
    return Number.isInteger(pid) && pid > 0 ? pid : null;
  } catch {
    return null;
  }
}

function isAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

/** Spawn a detached daemon and return once it is running (or startup failed). */
export async function daemonize(dir: string): Promise<{ pid: number; ok: boolean }> {
  const configPath = resolve(dir, CONFIG_DIR, "config.json");
  if (!existsSync(configPath)) {
    throw new Error(`No config at ${configPath}. Run 'olsyncd init' first.`);
  }

  const existing = readPid(dir);
  if (existing && isAlive(existing)) {
    return { pid: existing, ok: true };
  }
  if (existing) {
    logger.info(`Stale PID ${existing} - removing`);
    unlinkSync(pidFile(dir));
  }

  mkdirSync(dirname(logFile(dir)), { recursive: true });
  const logFd = openSync(logFile(dir), "a");
  mkdirSync(dirname(pidFile(dir)), { recursive: true });

  const script = resolve(dirname(new URL(import.meta.url).pathname), "..", "..", "dist", "cli", "index.js");
  const child = spawn(
    process.execPath,
    [script, "start", dir],
    { detached: true, stdio: ["ignore", logFd, logFd] },
  );
  child.unref();
  if (child.pid === undefined) {
    throw new Error("failed to spawn daemon process");
  }
  const pid = child.pid;
  writeFileSync(pidFile(dir), String(pid), "utf-8");

  // Poll the log for the "Daemon running" ready line.
  const deadline = Date.now() + READY_TIMEOUT_MS;
  let ok = false;
  while (Date.now() < deadline) {
    if (!isAlive(pid)) break;
    try {
      const log = readFileSync(logFile(dir), "utf-8");
      if (log.includes("Daemon running")) {
        ok = true;
        break;
      }
      if (log.includes("Fatal") || log.includes("failed")) {
        break;
      }
    } catch {
      /* log not yet written */
    }
    await sleep(300);
  }
  return { pid, ok };
}

export async function stop(dir: string): Promise<void> {
  const pid = readPid(dir);
  if (!pid) {
    logger.info("No daemon running (no PID file).");
    return;
  }
  if (!isAlive(pid)) {
    logger.info(`Daemon PID ${pid} is not running - cleaning up.`);
    unlinkSync(pidFile(dir));
    return;
  }
  logger.info(`Stopping daemon PID ${pid}...`);
  process.kill(pid, "SIGTERM");
  const deadline = Date.now() + 5_000;
  while (Date.now() < deadline && isAlive(pid)) {
    await sleep(200);
  }
  if (isAlive(pid)) {
    logger.warn(`Daemon did not exit gracefully - sending SIGKILL`);
    process.kill(pid, "SIGKILL");
  }
  try {
    unlinkSync(pidFile(dir));
  } catch {
    /* already gone */
  }
  logger.info("Daemon stopped.");
}

export function status(dir: string): { pid: number | null; running: boolean; logTail: string } {
  const pid = readPid(dir);
  const running = pid !== null && isAlive(pid);
  let logTail = "";
  try {
    const lines = readFileSync(logFile(dir), "utf-8").split("\n");
    logTail = lines.slice(-15).join("\n");
  } catch {
    /* no log yet */
  }
  return { pid, running, logTail };
}

export function tailLog(dir: string, n = 20): string {
  try {
    const lines = readFileSync(logFile(dir), "utf-8").split("\n");
    return lines.slice(-n).join("\n");
  } catch {
    return "(no daemon log yet)";
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms));
}
