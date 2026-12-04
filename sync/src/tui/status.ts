// Reads the daemon's status snapshot (.leafwright-sync/status.json) for the TUI.
//
// The daemon rewrites this file every 5s. This module parses it defensively:
// a missing, corrupt, or stale file is never fatal — the caller renders
// whatever we could recover.

import { readFileSync } from "node:fs";
import { join } from "node:path";

export interface DocStatusEntry {
  name: string;
  localPath: string;
  state: string;
  version: number;
}

export interface SyncStatus {
  pid: number;
  project: string;
  docs: DocStatusEntry[];
  updatedAt: number;
}

/** Sync state icons used by the tree. */
export function stateIcon(state: string): string {
  switch (state) {
    case "synchronized":
      return "\u2713"; // ✓
    case "awaitingAck":
    case "awaitingAckWithBuffer":
      return "\u21bb"; // ↻
    default:
      return "\u00b7"; // ·
  }
}

export function stateColor(state: string): string {
  switch (state) {
    case "synchronized":
      return "32"; // green
    case "awaitingAck":
    case "awaitingAckWithBuffer":
      return "33"; // yellow
    default:
      return "90"; // bright black
  }
}

/**
 * Read and parse the daemon's status.json. Returns null when the file is
 * absent or unparseable.
 */
export function readStatus(watchDir: string): SyncStatus | null {
  try {
    const raw = readFileSync(join(watchDir, ".leafwright-sync", "status.json"), "utf-8");
    const parsed = JSON.parse(raw) as Partial<SyncStatus>;
    if (typeof parsed.pid !== "number" || !Array.isArray(parsed.docs)) return null;
    return {
      pid: parsed.pid,
      project: typeof parsed.project === "string" ? parsed.project : "",
      docs: parsed.docs,
      updatedAt: typeof parsed.updatedAt === "number" ? parsed.updatedAt : Date.now(),
    };
  } catch {
    return null;
  }
}

/** Age of the status snapshot in milliseconds, or Infinity if unavailable. */
export function statusAgeMs(status: SyncStatus | null): number {
  if (!status) return Infinity;
  return Date.now() - status.updatedAt;
}
