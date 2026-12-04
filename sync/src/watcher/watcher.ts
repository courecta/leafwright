// File watcher — wraps chokidar with debounce + loop avoidance.
//
// Uses the OS's change notifications (inotify, FSEvents) by default: polling stats
// every watched file every second, which made CPU grow with the size of the tree.
// Polling is still used where native events are unreliable: OL_POLL=1, or a watch
// directory on a Windows drive under WSL (/mnt/<drive>).

import chokidar from "chokidar";
import { statSync, readFileSync, type Stats } from "node:fs";
import { extname, resolve } from "node:path";
import { debouncePath } from "./debounce.js";
import { isSelfWrite, isPathSelfWrite, markSelfWrite } from "./self_write.js";
import { logger } from "../logger.js";
import type { FSWatcher } from "chokidar";

const DEFAULT_EXCLUDES = /(^|[\/\\])\../; // dotfiles

export interface WatcherOptions {
  dir: string;
  patterns: string[];
  debounceMs: number;
  /** A watched file changed (debounced). The receiver reads it when it needs it. */
  onChange: (path: string) => void;
  onAdd?: (path: string) => void;
  onUnlink?: (path: string) => void;
  /** Extra exclusions (e.g. .overleafignore). isDir is set when chokidar knows it. */
  isIgnored?: (path: string, isDir?: boolean) => boolean;
  usePolling?: boolean;
}

/** Whether to poll instead of using native change events. */
export function shouldPoll(dir: string, env: NodeJS.ProcessEnv = process.env, wsl = isWsl()): boolean {
  if (env.OL_POLL === "1") return true;
  if (env.OL_POLL === "0") return false;
  return wsl && /^\/mnt\/[a-z]\//i.test(resolve(dir) + "/");
}

function isWsl(): boolean {
  if (process.platform !== "linux") return false;
  try {
    return /microsoft/i.test(readFileSync("/proc/version", "utf-8"));
  } catch {
    return false;
  }
}

export class FileWatcher {
  private watcher: FSWatcher | null = null;
  private disposed = false;

  constructor(private patterns: string[] = []) {}

  private matchesPattern(filePath: string): boolean {
    const ext = extname(filePath).toLowerCase();
    for (const pattern of this.patterns) {
      const cleaned = pattern.replace(/\*\*/g, "").replace(/\*/g, "");
      if (cleaned.startsWith(".")) {
        if (ext === cleaned) return true;
      } else if (cleaned.includes(".")) {
        const suffix = cleaned.startsWith("/") ? cleaned.slice(1) : cleaned;
        if (filePath.endsWith(suffix) || ext === "." + suffix.split(".").pop()) return true;
      }
    }
    return false;
  }

  start(opts: WatcherOptions): void {
    this.patterns = opts.patterns;
    const isIgnored = opts.isIgnored;
    this.watcher = chokidar.watch(opts.dir, {
      // Skipping ignored directories here also stops polling them, which
      // matters for big trees like node_modules/ or a folder of PDFs.
      ignored: (path: string, stats?: Stats) => {
        if (DEFAULT_EXCLUDES.test(path)) return true;
        return isIgnored ? isIgnored(path, stats ? stats.isDirectory() : undefined) : false;
      },
      ignoreInitial: true,
      persistent: true,
      usePolling: opts.usePolling ?? shouldPoll(opts.dir),
      interval: 1000,
    });

    // No read here: a burst of saves is debounced by path, and the receiver reads
    // the file once, when it acts. (Reading and hashing the whole file on every raw
    // event, binaries included, was most of the watcher's cost.)
    this.watcher.on("change", (filePath: string) => {
      if (this.disposed) return;
      if (!this.matchesPattern(filePath)) return;
      if (isPathSelfWrite(filePath)) return; // our own binary download
      debouncePath(filePath, opts.debounceMs, (path) => {
        if (this.disposed) return;
        try {
          if (!statSync(path).isFile()) return;
        } catch {
          return;
        }
        logger.debug("file changed", { path });
        opts.onChange(path);
      });
    });

    this.watcher.on("add", (filePath: string) => {
      if (this.disposed) return;
      if (!this.matchesPattern(filePath)) return;
      if (isPathSelfWrite(filePath) || isSelfWrite(filePath, "")) return;
      logger.debug("file added", { path: filePath });
      opts.onAdd?.(filePath);
    });

    this.watcher.on("unlink", (filePath: string) => {
      if (this.disposed) return;
      if (!this.matchesPattern(filePath)) return;
      logger.debug("file removed", { path: filePath });
      opts.onUnlink?.(filePath);
    });

    this.watcher.on("error", (err: unknown) => {
      const message = err instanceof Error ? err.message : String(err);
      logger.error("watcher error", { error: message });
    });
  }

  async writeFile(path: string, content: string): Promise<void> {
    markSelfWrite(path, content);
    const { writeFileSync } = await import("node:fs");
    writeFileSync(path, content, "utf-8");
  }

  stop(): void {
    this.disposed = true;
    if (this.watcher) {
      this.watcher.close().catch(() => {});
      this.watcher = null;
    }
  }
}

export { markSelfWrite };
