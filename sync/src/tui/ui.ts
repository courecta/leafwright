// Terminal UI for leafwright-sync — the left-pane "brain" of the tmux workspace.
//
// Renders a three-part screen inside the pane it runs in:
//   - file tree (with sync-state icons) as the main scrollable area
//   - a live tail of the daemon log at the bottom
//   - a status bar showing daemon health + keybindings
//
// Rendering is a pure function (`renderScreen`) so it is unit-testable without
// a terminal; `runUi` wires it to raw-mode input and a polling loop.

import { emitKeypressEvents } from "node:readline";
import { buildTree, flatten, type TreeNode } from "./tree.js";
import { readStatus, stateIcon, stateColor, statusAgeMs } from "./status.js";
import { LogTail } from "./logtail.js";

// --- ANSI helpers ---------------------------------------------------------

const ESC = "\x1b[";
const RESET = `${ESC}0m`;

function color(code: string, text: string): string {
  return `${ESC}${code}m${text}${RESET}`;
}

function invert(text: string): string {
  return `${ESC}7m${text}${RESET}`;
}

// --- layout constants -----------------------------------------------------

const LOG_HEIGHT = 8;
const STATUS_HEIGHT = 1;

// --- model -----------------------------------------------------------------

export interface UiModel {
  watchDir: string;
  refreshMs: number;
  onOpen: (rel: string) => void;
  onDetach: () => void;
  onKill: () => void;
  getAgentLabel: () => string;
}

interface Pane {
  lines: string[];
  scroll: number; // index of first visible line in `lines`
}

export interface Screen {
  tree: Pane;
  log: Pane;
  status: string;
}

// --- pure rendering ---------------------------------------------------------

function truncate(s: string, width: number): string {
  if (s.length <= width) return s;
  return s.slice(0, Math.max(0, width - 1)) + "\u2026";
}

function renderTree(tree: TreeNode[], openDirs: Set<string>, selectedRel: string | null, width: number): string[] {
  const flat = flatten(tree, openDirs);
  const out: string[] = [];
  for (const { node, depth, open } of flat) {
    const indent = "  ".repeat(depth);
    const glyph =
      node.kind === "folder" ? (open ? "\u25be " : "\u25b8 ") : node.kind === "file" ? "\u2699 " : "";
    let icon = "";
    if (node.kind === "doc") {
      icon = node.conflicted ? color("31", "\u2717 ") : color(stateColor(node.state ?? "unknown"), `${stateIcon(node.state ?? "unknown")} `);
    }
    const name = `${indent}${glyph}${icon}${node.name}`;
    const line = truncate(name, width);
    const isSel = node.rel === selectedRel;
    out.push(isSel ? invert(line) : line);
  }
  return out;
}

/**
 * Pure render: given the tree, the open-dirs set, the selected rel path, the
 * daemon status, the log snapshot, and the terminal size, produce the pane
 * contents. Kept free of I/O so it is directly unit-testable.
 */
export function renderScreen(
  tree: TreeNode[],
  openDirs: Set<string>,
  selectedRel: string | null,
  treeScroll: number,
  status: ReturnType<typeof readStatus>,
  logLines: string[],
  cols: number,
  rows: number,
  agentLabel: string,
): Screen {
  const treeRows = Math.max(1, rows - LOG_HEIGHT - STATUS_HEIGHT);
  const treeLines = renderTree(tree, openDirs, selectedRel, cols);
  const treePane: Pane = { lines: treeLines, scroll: treeScroll };

  const logStart = Math.max(0, logLines.length - LOG_HEIGHT);
  const logLinesVisible = logLines.slice(logStart);
  const logPane: Pane = {
    lines: logLinesVisible.map((l) => truncate(l, cols)),
    scroll: 0,
  };

  const ageSec = status ? Math.round(statusAgeMs(status) / 1000) : null;
  const running = status ? (isPidAlive(status.pid) ? "RUNNING" : "DEAD") : "NO STATUS";
  const project = status?.project ? status.project.slice(0, 12) : "?";
  const statusText = ` leafwright-sync · ${project} · ${running}${ageSec !== null ? ` · status ${ageSec}s ago` : ""} · agent: ${agentLabel} · [q] detach [Q] kill [Enter] open `;
  const statusBar = truncate(statusText, cols);

  return { tree: treePane, log: logPane, status: statusBar };
}

// --- pid check --------------------------------------------------------------

export function isPidAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

// --- interactive loop -------------------------------------------------------

export interface UiDeps {
  watchDir: string;
  refreshMs: number;
  onOpen: (rel: string) => void;
  onDetach: () => void;
  onKill: () => void;
  getAgentLabel: () => string;
}

export async function runUi(deps: UiDeps): Promise<void> {
  const { watchDir, refreshMs } = deps;
  const logTail = new LogTail(watchDir);
  let openDirs = new Set<string>();
  let selectedRel: string | null = null;
  let treeScroll = 0;

  // Terminal setup.
  if (!process.stdin.isTTY || !process.stdout.isTTY) {
    process.stdout.write("leafwright-sync tui --render must run inside a terminal.\n");
    return;
  }
  process.stdin.setRawMode(true);
  process.stdin.resume();
  emitKeypressEvents(process.stdin);
  process.stdout.write(`${ESC}?1049h`); // alt screen
  process.stdout.write(`${ESC}2J${ESC}H`); // clear + home
  const onResize = (): void => { draw(); };
  process.stdout.on("resize", onResize);

  let running = true;
  const sleep = (ms: number): Promise<void> => new Promise((r) => setTimeout(r, ms));

  function currentStatus(): ReturnType<typeof readStatus> {
    return readStatus(watchDir);
  }

  function draw(): void {
    const cols = process.stdout.columns ?? 80;
    const rows = process.stdout.rows ?? 24;
    const status = currentStatus();
    const tree = buildTree(watchDir, status?.docs ?? []);
    const screen = renderScreen(
      tree,
      openDirs,
      selectedRel,
      treeScroll,
      status,
      logTail.snapshot(),
      cols,
      rows,
      deps.getAgentLabel(),
    );
    const out: string[] = [];
    // Home without full clear avoids flicker; previous content is overwritten line by line.
    out.push(`${ESC}H${ESC}J`);
    for (const line of screen.tree.lines.slice(screen.tree.scroll, screen.tree.scroll + (rows - LOG_HEIGHT - STATUS_HEIGHT))) {
      out.push(line);
    }
    // Log pane.
    out.push(`${ESC}${rows - LOG_HEIGHT}H${ESC}K${color("90", "─".repeat(cols))}`);
    for (let i = 0; i < LOG_HEIGHT; i++) {
      const line = screen.log.lines[i] ?? "";
      out.push(`${ESC}${rows - LOG_HEIGHT + 1 + i}H${ESC}K${color("37", line)}`);
    }
    out.push(`${ESC}${rows - STATUS_HEIGHT}H${ESC}K${invert(screen.status)}`);
    process.stdout.write(out.join(""));
  }

  const keyHandler = (chunk: string, key: { name?: string; ctrl?: boolean; shift?: boolean; sequence?: string }): void => {
    const status = currentStatus();
    const tree = buildTree(watchDir, status?.docs ?? []);
    const flat = flatten(tree, openDirs);

    const move = (delta: number): void => {
      const idx = flat.findIndex((f) => f.node.rel === selectedRel);
      const next = idx === -1 ? 0 : Math.max(0, Math.min(idx + delta, flat.length - 1));
      selectedRel = flat[next].node.rel;
      // Keep the selection within the visible tree viewport.
      const viewportRows = (process.stdout.rows ?? 24) - LOG_HEIGHT - STATUS_HEIGHT;
      const targetScroll = Math.max(0, next - Math.floor(viewportRows / 2));
      treeScroll = Math.min(targetScroll, Math.max(0, flat.length - viewportRows));
      draw();
    };

    const keyName = key.name ?? "";
    if (key.ctrl && keyName === "c") {
      // Treat Ctrl-C like q: detach, leaving the session (and this UI) alive.
      deps.onDetach();
    } else if (keyName === "q" && key.shift) {
      deps.onKill();
      running = false;
    } else if (keyName === "q") {
      deps.onDetach();
    } else if (keyName === "up" || keyName === "k") {
      move(-1);
    } else if (keyName === "down" || keyName === "j") {
      move(1);
    } else if (keyName === "enter" || keyName === "return" || keyName === "o") {
      const sel = flat.find((f) => f.node.rel === selectedRel);
      if (sel?.node.kind === "folder") {
        if (openDirs.has(sel.node.rel)) openDirs.delete(sel.node.rel);
        else openDirs.add(sel.node.rel);
      } else if (sel?.node.kind === "doc" || sel?.node.kind === "file") {
        deps.onOpen(sel.node.rel);
      }
      draw();
    } else if (keyName === "right" || keyName === "l") {
      const sel = flat.find((f) => f.node.rel === selectedRel);
      if (sel?.node.kind === "folder") {
        openDirs.add(sel.node.rel);
        draw();
      }
    } else if (keyName === "left" || keyName === "h") {
      const sel = flat.find((f) => f.node.rel === selectedRel);
      if (sel?.node.kind === "folder") openDirs.delete(sel.node.rel);
      draw();
    }
  };

  process.stdin.on("keypress", keyHandler);

  logTail.poll();
  draw();
  const startedAt = Date.now();

  while (running) {
    await sleep(refreshMs);
    const newLines = logTail.poll();
    if (newLines.length > 0) draw();
    else if (Date.now() - startedAt > refreshMs * 2) draw(); // periodic redraw for status age
  }

  // Teardown.
  process.stdin.setRawMode(false);
  process.stdin.pause();
  process.stdin.removeListener("keypress", keyHandler);
  process.stdout.removeListener("resize", onResize);
  process.stdout.write(`${ESC}?1049l`); // leave alt screen
  logTail.destroy();
  process.stdout.write(`\n`);
}
