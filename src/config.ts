import { resolve } from "node:path";
import { homedir } from "node:os";
import { readFileSync } from "node:fs";

export const DEFAULT_SERVER = "https://www.overleaf.com";
export const CONFIG_DIR = ".olsync";
export const CONFIG_FILE = "config.json";
export const COOKIE_FILENAME = "cookie.json";

export const configDir = process.env.XDG_CONFIG_HOME
  ? resolve(process.env.XDG_CONFIG_HOME, "olsyncd")
  : resolve(homedir(), ".config", "olsyncd");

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
  const path = resolve(dir, CONFIG_DIR, CONFIG_FILE);
  const raw = readFileSync(path, "utf-8");
  return JSON.parse(raw);
}

export function getLogLevel(): string {
  return process.env.OL_LOG_LEVEL || "info";
}
