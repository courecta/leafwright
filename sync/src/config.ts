import { resolve } from "node:path";
import { homedir } from "node:os";
import { readFileSync, existsSync, renameSync } from "node:fs";

export const DEFAULT_SERVER = "https://www.overleaf.com";
export const CONFIG_DIR = ".leafwright-sync";
export const CONFIG_FILE = "config.json";
export const COOKIE_FILENAME = "cookie.json";

// Names before the tool joined leafwright (it was `olsyncd`, part of "wireleaf").
// Setups made with them are moved to the new names the first time they are used.
export const LEGACY_CONFIG_DIR = ".olsync";

const configBase = process.env.XDG_CONFIG_HOME ? resolve(process.env.XDG_CONFIG_HOME) : resolve(homedir(), ".config");
export const configDir = resolve(configBase, "leafwright-sync");
migrate(resolve(configBase, "olsyncd"), configDir); // stored sign-in and project registry

/** Rename an old-name file or folder to its new name, once, if only the old one exists. */
export function migrate(from: string, to: string): void {
  try {
    if (existsSync(from) && !existsSync(to)) renameSync(from, to);
  } catch {
    /* best effort: the old setup still exists and can be moved by hand */
  }
}

/** A project's state folder, moving an old `.olsync` folder there first. */
export function stateDir(watchDir: string): string {
  const dir = resolve(watchDir, CONFIG_DIR);
  migrate(resolve(watchDir, LEGACY_CONFIG_DIR), dir);
  return dir;
}

export interface ProjectConfig {
  server: string;
  project_id: string;
  watch_paths: string[];
  debounce_ms: number;
  cookie_path: string;
}

export function getServerUrl(): string {
  return process.env.OL_BASE_URL || DEFAULT_SERVER;
}

export function getBrowserPath(): string | undefined {
  return process.env.OL_BROWSER;
}

export function getCsrfOverride(): string | undefined {
  return process.env.OL_CSRF;
}

export function isInsecure(): boolean {
  return process.env.OL_INSECURE === "1";
}

export function loadProjectConfig(dir: string): ProjectConfig {
  const path = resolve(stateDir(dir), CONFIG_FILE);
  const raw = readFileSync(path, "utf-8");
  return JSON.parse(raw);
}

export function getLogLevel(): string {
  return process.env.OL_LOG_LEVEL || "info";
}
