// The daemon's status snapshot (.leafwright-sync/status.json) and log rotation.

import { resolve } from "node:path";
import { readFileSync, writeFileSync, statSync, openSync, readSync, closeSync } from "node:fs";
import { CONFIG_DIR } from "../config.js";
import { logger } from "../logger.js";
import { getShadow } from "../sync_engine/shadow.js";
import type { ConnectionStatus } from "../connection/socket.js";
import type { SyncContext } from "./context.js";

const STATUS_HEARTBEAT_MS = 60_000;
const LOG_MAX_BYTES = 5 * 1024 * 1024;
const LOG_KEEP_BYTES = 100 * 1024;

export interface DocStatus {
  id: string;
  name: string;
  localPath: string;
  state: string;
  version: number;
}

/**
 * Each doc's last known version, by id, from the previous run's status.json: a lower one
 * at startup is an out-of-date answer (see fresh_join.ts).
 */
export function lastVersions(watchDir: string, projectId: string): Map<string, number> {
  const out = new Map<string, number>();
  try {
    const s = JSON.parse(readFileSync(resolve(watchDir, CONFIG_DIR, "status.json"), "utf-8")) as { project?: string; docs?: Partial<DocStatus>[] };
    if (s.project !== projectId) return out;
    for (const d of s.docs ?? []) if (d.id && typeof d.version === "number" && d.version >= 0) out.set(d.id, d.version);
  } catch {
    /* first run, or unreadable */
  }
  return out;
}

export class StatusWriter {
  private lastStatus = "";
  private lastStatusAt = 0;

  constructor(
    private readonly ctx: SyncContext,
    private readonly connection: () => ConnectionStatus = () => ({ state: "connected", since: null }),
  ) {}

  docStatuses(): DocStatus[] {
    const out: DocStatus[] = [];
    const online = this.connection().state === "connected";
    for (const engine of this.ctx.engines.values()) {
      const shadow = getShadow(engine.docId);
      out.push({
        id: engine.docId,
        name: engine.name,
        localPath: engine.localPath,
        // Without a link nobody knows whether Overleaf's copy still matches.
        state: online ? shadow?.state ?? "unknown" : "offline",
        version: shadow?.version ?? -1,
      });
    }
    return out;
  }

  /**
   * Write status.json when the link or the per-file states changed, and at least once a minute
   * so readers can tell the daemon is alive (its age is shown).
   */
  write(): void {
    const docs = this.docStatuses();
    const connection = this.connection();
    const key = JSON.stringify([connection, docs]);
    const now = Date.now();
    if (key === this.lastStatus && now - this.lastStatusAt < STATUS_HEARTBEAT_MS) return;
    const status = { pid: process.pid, project: this.ctx.config.project_id, connection, docs, updatedAt: now };
    try {
      writeFileSync(resolve(this.ctx.config.watch_dir, CONFIG_DIR, "status.json"), JSON.stringify(status, null, 2));
      this.lastStatus = key;
      this.lastStatusAt = now;
    } catch {
      /* best-effort */
    }
  }

  /** Cap daemon.log at ~5MB, keeping the last ~100KB so recent context survives. */
  rotateLog(): void {
    try {
      const logPath = resolve(this.ctx.config.watch_dir, CONFIG_DIR, "daemon.log");
      const { size } = statSync(logPath);
      if (size > LOG_MAX_BYTES) {
        const buf = Buffer.alloc(LOG_KEEP_BYTES);
        const fd = openSync(logPath, "r");
        const bytesRead = readSync(fd, buf, 0, buf.length, size - buf.length);
        closeSync(fd);
        // Trim to the next newline so we don't leave a truncated first line.
        let start = 0;
        while (start < bytesRead && buf[start] !== 0x0a) start++;
        if (start < bytesRead) start++;
        writeFileSync(logPath, buf.subarray(start, bytesRead));
        logger.info("rotated daemon.log (exceeded 5MB)");
      }
    } catch {
      /* best-effort */
    }
  }
}
