// Loop avoidance (§10.1): track self-writes so the watcher can distinguish our
// own writes (from applying remote ops / binary downloads) from external edits.
// Content-hash based for text; path-only suppression for whole-file writes
// (e.g. binary downloads) where content hashing isn't meaningful.

import { createHash } from "node:crypto";

interface SelfWriteEntry {
  hash: number | null; // null => path-only suppression (matches any content)
  expiresAt: number;
}

const TTL_MS = 5_000;
const entries = new Map<string, SelfWriteEntry>();

function hash(content: string): number {
  return createHash("md5").update(content).digest().readUInt32BE(0);
}

export function markSelfWrite(path: string, content: string): void {
  entries.set(path, { hash: hash(content), expiresAt: Date.now() + TTL_MS });
  evict();
}

/** Suppress the next watcher event for this path regardless of content (binary downloads). */
export function markPathSelfWrite(path: string): void {
  entries.set(path, { hash: null, expiresAt: Date.now() + TTL_MS });
  evict();
}

export function isSelfWrite(path: string, content: string): boolean {
  const entry = entries.get(path);
  if (!entry) return false;
  if (Date.now() > entry.expiresAt) {
    entries.delete(path);
    return false;
  }
  if (entry.hash === null) return true;
  return entry.hash === hash(content);
}

export function isPathSelfWrite(path: string): boolean {
  const entry = entries.get(path);
  if (!entry) return false;
  if (Date.now() > entry.expiresAt) {
    entries.delete(path);
    return false;
  }
  if (entry.hash === null) {
    // consume-once: suppress only the download's own echo, then expire so a
    // later genuine edit is not ignored.
    entries.delete(path);
    return true;
  }
  return false;
}

function evict(): void {
  const now = Date.now();
  for (const [path, entry] of entries) {
    if (now > entry.expiresAt) entries.delete(path);
  }
}
