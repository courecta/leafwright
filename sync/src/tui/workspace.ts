// tmux workspace management for the TUI.
//
// `leafwright-sync tui` is a thin launcher: it creates (or re-attaches to) a named
// tmux session laid out as three panes:
//   0 (left)  leafwright-sync's own tree/status UI (the "brain")
//   1 (center) the user's system editor, respawned to open a selected file
//   2 (right) an agentic coder (opencode et al.) if one is installed;
//             otherwise a 3-column "bar" so the layout stays balanced
//
// The session persists across detaches; re-running `leafwright-sync tui` re-attaches.
// All tmux interactions go through `execFileSync` so failures surface loudly.

import { execFileSync, spawn } from "node:child_process";
import { createHash } from "node:crypto";

const TMUX = "tmux";

export interface WorkspaceOptions {
  /** Absolute watch directory (the project root). */
  watchDir: string;
  /** Editor command to launch in the center pane. */
  editor: string;
  /** Agentic-coder command (e.g. "opencode") or null if none found. */
  agent: string | null;
  /** Command to run in the left pane that renders the leafwright-sync UI. */
  uiCommand: string;
}

export function sessionName(watchDir: string): string {
  const hash = createHash("sha1").update(watchDir).digest("hex").slice(0, 8);
  return `leafwright-sync-${hash}`;
}

function run(args: string[]): string {
  return execFileSync(TMUX, args, { encoding: "utf-8", stdio: ["ignore", "pipe", "pipe"] });
}

export function hasSession(watchDir: string): boolean {
  try {
    run(["has-session", "-t", sessionName(watchDir)]);
    return true;
  } catch {
    return false;
  }
}

export function attach(watchDir: string): void {
  spawn(TMUX, ["attach", "-t", sessionName(watchDir)], { stdio: "inherit" });
}

export function detach(watchDir: string): void {
  try {
    run(["detach-client", "-t", sessionName(watchDir)]);
  } catch {
    /* not attached; ignore */
  }
}

export function kill(watchDir: string): void {
  try {
    run(["kill-session", "-t", sessionName(watchDir)]);
  } catch {
    /* already gone */
  }
}

/**
 * Open `rel` (a path relative to watchDir) in the editor pane of the session,
 * then focus it.
 */
export function openInEditor(watchDir: string, editor: string, rel: string): void {
  const name = sessionName(watchDir);
  const file = `${watchDir}/${rel}`;
  try {
    run(["respawn-pane", "-k", "-t", `${name}:0.1`, `${editor} ${shellQuote(file)}`]);
    run(["select-pane", "-t", `${name}:0.1`]);
  } catch (err) {
    // The session may have died; ignore — the UI loop notices next draw.
    void err;
  }
}

/** Quote a value for /bin/sh. */
function shellQuote(value: string): string {
  return `'${value.replace(/'/g, `'\\''`)}'`;
}

/**
 * Create the tmux session with the three-pane layout. Returns once the session
 * exists; the caller then attaches. Throws if tmux is unavailable.
 */
export function createWorkspace(opts: WorkspaceOptions): string {
  const name = sessionName(opts.watchDir);
  // `script` and other non-TTY wrappers report 0x0; fall back to a sane size.
  const cols = process.stdout.columns && process.stdout.columns > 0 ? process.stdout.columns : 120;
  const rows = process.stdout.rows && process.stdout.rows > 0 ? process.stdout.rows : 40;

  run(["new-session", "-d", "-s", name, "-x", String(cols), "-y", String(rows), opts.uiCommand]);
  // Pane 1: editor.
  run(["split-window", "-h", "-t", `${name}:0.0`, `${opts.editor}`]);
  // Pane 2: agent, or a thin bar.
  const agentCmd = opts.agent ? `${opts.agent} ${shellQuote(opts.watchDir)}` : "printf '\\n no agent\\n'; sleep 2147483647";
  run(["split-window", "-h", "-t", `${name}:0.1`, agentCmd]);

  // Layout: left pane = 30% of width; right pane = agent width (or 4 cols bar).
  const leftWidth = Math.round(cols * 0.3);
  run(["resize-pane", "-t", `${name}:0.0`, "-x", String(leftWidth)]);
  if (!opts.agent) {
    run(["resize-pane", "-t", `${name}:0.2`, "-x", "4"]);
  }

  // Focus the tree UI in the left pane.
  run(["select-pane", "-t", `${name}:0.0`]);
  return name;
}
