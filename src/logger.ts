import { getLogLevel } from "./config.js";

const LEVELS = { debug: 0, info: 1, warn: 2, error: 3 } as const;
type Level = keyof typeof LEVELS;

const currentLevel = LEVELS[getLogLevel() as Level] ?? LEVELS.info;

function redact(value: string | undefined): string {
  if (!value) return "";
  return value.length > 8 ? value.slice(0, 4) + "..." + value.slice(-4) : "***";
}

function format(level: Level, msg: string, data?: Record<string, unknown>): string {
  const ts = new Date().toISOString();
  const payload = data ? " " + JSON.stringify(data) : "";
  return `[${ts}] ${level.toUpperCase()} ${msg}${payload}`;
}

export const logger = {
  debug(msg: string, data?: Record<string, unknown>) {
    if (currentLevel <= LEVELS.debug) console.error(format("debug", msg, data));
  },
  info(msg: string, data?: Record<string, unknown>) {
    if (currentLevel <= LEVELS.info) console.error(format("info", msg, data));
  },
  warn(msg: string, data?: Record<string, unknown>) {
    if (currentLevel <= LEVELS.warn) console.error(format("warn", msg, data));
  },
  error(msg: string, data?: Record<string, unknown>) {
    if (currentLevel <= LEVELS.error) console.error(format("error", msg, data));
  },
  redact,
};
