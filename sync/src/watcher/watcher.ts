// File watcher — wraps chokidar (inotify on Linux) with debounce + loop avoidance.
// Uses polling by default for reliability across WSL/containers/remote filesystems.

import chokidar from "chokidar";
import { statSync, readFileSync, type Stats } from "node:fs";
import { extname } from "node:path";
import { debounce } from "./debounce.js";
import { isSelfWrite, isPathSelfWrite, markSelfWrite } from "./self_write.js";
import { logger } from "../logger.js";
import type { FSWatcher } from "chokidar";

const DEFAULT_EXCLUDES = /(^|[\/\\])\../; // dotfiles

export interface WatcherOptions {
  dir: string;
  patterns: string[];
  debounceMs: number;
  onChange: (path: string, content: string) => void;
  onAdd?: (path: string) => void;
  onUnlink?: (path: string) => void;
  /** Extra exclusions (e.g. .overleafignore). isDir is set when chokidar knows it. */
  isIgnored?: (path: string, isDir?: boolean) => boolean;
  usePolling?: boolean;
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
      usePolling: opts.usePolling ?? true,
      interval: 1000,
    });

    this.watcher.on("change", (filePath: string) => {
      if (this.disposed) return;
      if (!this.matchesPattern(filePath)) return;
      if (isPathSelfWrite(filePath)) return;

      try {
        const stat = statSync(filePath);
        if (!stat.isFile()) return;
      } catch {
        return;
      }

      const content = readFileSync(filePath, "utf-8");

      if (isSelfWrite(filePath, content)) {
        logger.debug("ignoring self-write", { path: filePath });
        return;
      }

      logger.debug("file changed", { path: filePath });
      debounce(filePath, content, opts.debounceMs, (path, debouncedContent) => {
        if (!isSelfWrite(path, debouncedContent)) {
          opts.onChange(path, debouncedContent);
        }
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
