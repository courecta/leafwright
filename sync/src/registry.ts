// Global project registry — tracks every directory ever `leafwright-sync init`'d.
//
// Stored at ~/.config/leafwright-sync/projects.json (0600). Each entry is an
// absolute watch-dir path. The registry is what makes `leafwright-sync start` /
// `leafwright-sync stop` work from anywhere with no argument — no-arg means "all
// registered projects" (--all). It is intentionally tiny and synchronous
// where possible; callers handle missing-file gracefully.

import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { resolve } from "node:path";
import { configDir } from "./config.js";

function registryPath(): string {
  return resolve(configDir, "projects.json");
}

function loadRaw(): string[] {
  try {
    const raw = readFileSync(registryPath(), "utf-8");
    const parsed = JSON.parse(raw) as { projects?: string[] } | string[];
    if (Array.isArray(parsed)) return parsed.map((p) => resolve(p)).filter(Boolean);
    if (Array.isArray(parsed.projects)) return parsed.projects.map((p) => resolve(p)).filter(Boolean);
    return [];
  } catch {
    return [];
  }
}

function saveRaw(projects: string[]): void {
  const deduped = [...new Set(projects.map((p) => resolve(p)))].sort();
  mkdirSync(configDir, { recursive: true });
  const tmp = `${registryPath()}.tmp`;
  writeFileSync(tmp, JSON.stringify({ projects: deduped }, null, 2), { mode: 0o600 });
  // Atomic replace.
  writeFileSync(registryPath(), JSON.stringify({ projects: deduped }, null, 2), { mode: 0o600 });
  try { writeFileSync(tmp, "", { flag: "w" }); } catch { /* ignore */ }
}

export function listProjects(): string[] {
  return loadRaw();
}

export function addProject(dir: string): void {
  const abs = resolve(dir);
  const cur = loadRaw();
  if (!cur.includes(abs)) {
    cur.push(abs);
    saveRaw(cur);
  }
}

export function removeProject(dir: string): void {
  const abs = resolve(dir);
  const cur = loadRaw();
  const next = cur.filter((p) => p !== abs);
  if (next.length !== cur.length) saveRaw(next);
}
