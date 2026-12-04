// Incremental tail of the daemon log for the TUI.
//
// Keeps a bounded ring buffer of recent lines and an absolute byte offset into
// the log file, so each refresh only reads the newly-appended bytes. Handles
// log rotation (a file that shrank or vanished resets the offset).

import { openSync, readSync, statSync, closeSync } from "node:fs";
import { join } from "node:path";

const DEFAULT_CAPACITY = 500;

export class LogTail {
  private lines: string[] = [];
  private offset = 0;
  private fd: number | null = null;

  constructor(
    private watchDir: string,
    private capacity = DEFAULT_CAPACITY,
  ) {}

  /** Poll the log file for new lines; returns the lines added this tick. */
  poll(): string[] {
    const path = join(this.watchDir, ".leafwright-sync", "daemon.log");
    let size = 0;
    try {
      size = statSync(path).size;
    } catch {
      // Log file missing (daemon not started yet).
      this.close();
      this.offset = 0;
      return [];
    }

    // Rotation / truncation: the file shrank or was replaced.
    if (size < this.offset) {
      this.close();
      this.offset = 0;
    }
    if (size === this.offset) return [];

    const buf = Buffer.alloc(size - this.offset);
    let bytesRead = 0;
    try {
      if (this.fd === null) this.fd = openSync(path, "r");
      bytesRead = readSync(this.fd, buf, 0, buf.length, this.offset);
      this.offset += bytesRead;
    } catch {
      this.close();
      this.offset = 0;
      return [];
    }

    const text = buf.toString("utf-8").slice(0, bytesRead);
    const chunks = text.split("\n");
    const complete = chunks.slice(0, -1); // drop trailing partial line

    // The last chunk may be a partial line (no trailing newline yet); rewind
    // the offset so it is picked up once the rest of the line is written.
    if (chunks.length > 0 && chunks[chunks.length - 1] !== "") {
      const partial = chunks[chunks.length - 1];
      this.offset -= Buffer.byteLength(partial, "utf-8");
    }

    for (const line of complete) {
      if (line === "") continue;
      this.lines.push(line);
    }
    if (this.lines.length > this.capacity) {
      this.lines = this.lines.slice(this.lines.length - this.capacity);
    }
    return complete.filter((l) => l !== "");
  }

  /** The current ring buffer, oldest first. */
  snapshot(): string[] {
    return [...this.lines];
  }

  clear(): void {
    this.lines = [];
    this.offset = 0;
    this.close();
  }

  private close(): void {
    if (this.fd !== null) {
      try {
        closeSync(this.fd);
      } catch {
        /* already closed */
      }
      this.fd = null;
    }
  }

  destroy(): void {
    this.clear();
  }
}
