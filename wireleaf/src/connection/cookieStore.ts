// Ported from overleaf-mcp (AGPL-3.0-or-later)

import { promises as fs } from "node:fs";
import path from "node:path";
import { configDir } from "../config.js";
import { logger } from "../logger.js";

export interface StoredCookie {
  cookie: string;
  csrf: string;
  userId?: string;
  userEmail?: string;
  savedAt: number;
}

interface StoreShape {
  hosts: Record<string, StoredCookie>;
}

function hostKey(baseUrl: string): string {
  return new URL(baseUrl).host;
}

async function readStore(): Promise<StoreShape> {
  try {
    const raw = await fs.readFile(cookieFilePath(), "utf8");
    const parsed = JSON.parse(raw) as Partial<StoreShape>;
    return { hosts: parsed.hosts ?? {} };
  } catch (err: unknown) {
    if ((err as NodeJS.ErrnoException)?.code === "ENOENT") return { hosts: {} };
    logger.warn(`cookie store unreadable, treating as empty: ${(err as Error).message}`);
    return { hosts: {} };
  }
}

async function writeStore(store: StoreShape): Promise<void> {
  const file = cookieFilePath();
  await fs.mkdir(path.dirname(file), { recursive: true });
  const tmp = `${file}.tmp`;
  await fs.writeFile(tmp, JSON.stringify(store, null, 2), { mode: 0o600 });
  await fs.chmod(tmp, 0o600);
  await fs.rename(tmp, file);
  await fs.chmod(file, 0o600).catch(() => undefined);
}

function cookieFilePath(): string {
  return path.join(configDir, "cookie.json");
}

export async function loadStored(baseUrl: string): Promise<StoredCookie | null> {
  const store = await readStore();
  return store.hosts[hostKey(baseUrl)] ?? null;
}

export async function saveStored(baseUrl: string, cookie: string, csrf: string, userId?: string): Promise<void> {
  const store = await readStore();
  store.hosts[hostKey(baseUrl)] = { cookie, csrf, userId, savedAt: Date.now() };
  await writeStore(store);
}

export async function clearStored(baseUrl: string): Promise<boolean> {
  const store = await readStore();
  const key = hostKey(baseUrl);
  if (!(key in store.hosts)) return false;
  delete store.hosts[key];
  await writeStore(store);
  return true;
}
