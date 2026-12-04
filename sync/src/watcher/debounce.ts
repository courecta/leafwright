// Coalesce bursts of watcher events per file: an editor's save often fires several.

const pending = new Map<string, NodeJS.Timeout>();

/** Call cb(path) once, ms after the last call for that path. */
export function debouncePath(path: string, ms: number, cb: (path: string) => void): void {
  const existing = pending.get(path);
  if (existing) clearTimeout(existing);
  pending.set(path, setTimeout(() => {
    pending.delete(path);
    cb(path);
  }, ms));
}

/** Drop every pending callback (on shutdown). */
export function cancelAll(): void {
  for (const timer of pending.values()) clearTimeout(timer);
  pending.clear();
}
