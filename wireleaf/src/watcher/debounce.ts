interface Pending {
  content: string;
  timer: NodeJS.Timeout;
}

const pending = new Map<string, Pending>();

export function debounce(
  path: string,
  content: string,
  ms: number,
  cb: (path: string, content: string) => void,
): void {
  const existing = pending.get(path);
  if (existing) {
    clearTimeout(existing.timer);
    existing.content = content;
    existing.timer = setTimeout(() => {
      pending.delete(path);
      cb(path, content);
    }, ms);
  } else {
    pending.set(path, {
      content,
      timer: setTimeout(() => {
        pending.delete(path);
        cb(path, content);
      }, ms),
    });
  }
}

export function flush(path: string): void {
  const p = pending.get(path);
  if (p) {
    clearTimeout(p.timer);
    pending.delete(path);
  }
}

export function flushAll(): void {
  for (const [path, p] of pending) {
    clearTimeout(p.timer);
    pending.delete(path);
  }
}
