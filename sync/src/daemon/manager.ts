// Daemon process management.
//
// Spawns a fully detached daemon child, tracks it via a PID file, and provides
// stop/status/log. This keeps the CLI calls short and returning so they can be
// driven from a shell without blocking.

import { spawn } from "node:child_process";
import { existsSync, readFileSync, writeFileSync, unlinkSync, mkdirSync, openSync, statSync, readSync, closeSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { CONFIG_DIR } from "../config.js";
import { logger } from "../logger.js";

// Startup can take minutes on a first sync (every doc and figure downloads), so the
// wait ends after this long without new log output, not after a fixed time.
const READY_IDLE_MS = 30_000;
const READY_MAX_MS = 10 * 60_000;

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
    throw new Error(`No config at ${configPath}. Run 'leafwright-sync init' first.`);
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

  const script = resolve(dirname(fileURLToPath(import.meta.url)), "..", "cli", "index.js");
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

  // Poll the log for the "Daemon running" ready line. Only scan bytes written
  // AFTER we spawned: a "Fatal" line from a prior run must not break readiness.
  // Only "Fatal:" (the process is exiting) fails: a warning such as one failed
  // download doesn't stop the daemon.
  const start = Date.now();
  let idleUntil = start + READY_IDLE_MS;
  let startOffset = 0;
  try {
    startOffset = statSync(logFile(dir)).size;
  } catch {
    /* log not yet written */
  }
  let lastSize = startOffset;
  let ok = false;
  while (Date.now() < idleUntil && Date.now() < start + READY_MAX_MS) {
    if (!isAlive(pid)) break;
    try {
      const size = statSync(logFile(dir)).size;
      if (size > lastSize) {
        lastSize = size;
        idleUntil = Date.now() + READY_IDLE_MS; // still working: keep waiting
      }
      const fresh = readFileSync(logFile(dir), "utf-8").slice(startOffset);
      if (fresh.includes("Daemon running")) {
        ok = true;
        break;
      }
      if (fresh.includes("Fatal:")) break;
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
  return { pid, running, logTail: tailLog(dir, 15) };
}

export function tailLog(dir: string, n = 20): string {
  const file = logFile(dir);
  try {
    const size = statSync(file).size;
    // Cap the read to ~64KB; more than enough for n=20 lines and avoids
    // reading megabytes from a daemon.log that has grown over a long uptime.
    const maxBytes = Math.min(size, 64 * 1024);
    const buf = Buffer.alloc(maxBytes);
    const fd = openSync(file, "r");
    const bytesRead = readSync(fd, buf, 0, maxBytes, size - maxBytes);
    closeSync(fd);
    const text = buf.toString("utf-8", 0, bytesRead);
    const lines = text.split("\n");
    // The head of the buffer may be a truncated first line; drop it.
    if (lines.length > 0 && size > maxBytes) lines.shift();
    return lines.slice(-n).join("\n");
  } catch {
    return "(no daemon log yet)";
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms));
}
