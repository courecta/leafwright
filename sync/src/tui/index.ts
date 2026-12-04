// `leafwright-sync tui` — the tmux workspace launcher, and its `--render` child mode.
//
// Launcher mode (default): ensure the daemon is running, then create or
// re-attach the named tmux session with the three-pane layout.
//
// Render mode (`--render`): runs inside the left pane and renders the
// tree/status/log UI; Enter opens the selected file in the editor pane.

import { resolve } from "node:path";
import { existsSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { loadProjectConfig, CONFIG_DIR, CONFIG_FILE } from "../config.js";
import { daemonize, status as daemonStatus } from "../daemon/index.js";
import { runUi } from "./ui.js";
import { createWorkspace, attach, hasSession, kill, openInEditor, sessionName } from "./workspace.js";
import { logger } from "../logger.js";

export { sessionName };

function requireConfig(dir: string): void {
  if (!existsSync(resolve(dir, CONFIG_DIR, CONFIG_FILE))) {
    logger.error(`no config at ${resolve(dir, CONFIG_DIR, CONFIG_FILE)} — run 'leafwright-sync init' first`);
    process.exit(1);
  }
  loadProjectConfig(dir);
}

function editorCommand(): string {
  return process.env.EDITOR || process.env.VISUAL || "vi";
}

function findAgent(): string | null {
  const override = process.env.OL_TUI_AGENT;
  if (override === "0" || override === "") return null;
  if (override) return override;
  for (const name of ["opencode", "claude-code", "claude", "codex", "cody"]) {
    try {
      execFileSync("which", [name], { stdio: "ignore" });
      return name;
    } catch {
      /* not found */
    }
  }
  return null;
}

async function ensureDaemon(watchDir: string): Promise<boolean> {
  const st = daemonStatus(watchDir);
  if (st.running) return true;
  logger.info("daemon not running — starting it before launching the TUI");
  try {
    const res = await daemonize(watchDir);
    return res.ok;
  } catch (err) {
    logger.error(`failed to start daemon: ${(err as Error).message}`);
    return false;
  }
}

function uiCommandFor(watchDir: string): string {
  // This file is dist/tui/index.js (or src/tui/index.ts in dev). The CLI entry
  // lives one level up in cli/: resolve it explicitly rather than guessing.
  // fileURLToPath handles the leading slash on Windows (file:///C:/...).
  const self = fileURLToPath(import.meta.url);
  const isTs = /\.ts$/.test(self);
  const cli = isTs
    ? resolve(self, "../cli/index.ts")
    : resolve(self, "../cli/index.js");
  // Inline env vars so the pane processes inherit them regardless of when the tmux
  // server was started (panes inherit the SERVER env, not this client's).
  const env: string[] = [
    `OLSYNCD_TUI_REFRESH_MS=${process.env.OL_TUI_REFRESH_MS ?? 1_000}`,
    `OL_TUI_AGENT=${process.env.OL_TUI_AGENT ?? ""}`,
  ];
  const envPrefix = env.map((e) => {
    const eq = e.indexOf("=");
    return `${e.slice(0, eq)}=${shellQuote(e.slice(eq + 1))}`;
  }).join(" ");
  return `${envPrefix} node ${shellQuote(cli)} tui --render ${shellQuote(watchDir)}`;
}

function shellQuote(value: string): string {
  return `'${value.replace(/'/g, `'\\''`)}'`;
}

async function launch(watchDir: string): Promise<void> {
  const dir = resolve(watchDir);
  requireConfig(dir);

  const agent = findAgent();
  const editor = editorCommand();

  if (hasSession(dir)) {
    attach(dir);
    return;
  }

  const ok = await ensureDaemon(dir);
  if (!ok) {
    logger.error("could not start the daemon; TUI not launched");
    process.exit(1);
  }

  createWorkspace({
    watchDir: dir,
    editor,
    agent,
    uiCommand: uiCommandFor(dir),
  });
  attach(dir);
}

async function render(watchDir: string): Promise<void> {
  const dir = resolve(watchDir);
  requireConfig(dir);
  const agent = findAgent();
  const editor = editorCommand();
  await runUi({
    watchDir: dir,
    refreshMs: Number(process.env.OL_TUI_REFRESH_MS) || 1_000,
    onOpen: (rel: string) => openInEditor(dir, editor, rel),
    onDetach: () => {
      // Leave the session alive (editor + agent panes, and this UI) and
      // detach only the client. Re-running `leafwright-sync tui` re-attaches.
      execFileSync("tmux", ["detach-client"], { stdio: "ignore" });
    },
    onKill: () => {
      kill(dir);
      process.exit(0);
    },
    getAgentLabel: () => agent ?? "none",
  });
}

export async function cmdTui(watchDir: string, renderMode: boolean): Promise<void> {
  if (renderMode) {
    await render(watchDir);
  } else {
    await launch(watchDir);
  }
}
