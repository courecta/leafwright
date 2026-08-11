// Builds the project file tree shown in the TUI's left pane.
//
// The tree mirrors the local watch directory (the daemon keeps it convergent
// with Overleaf). Each entry is overlaid with its sync state from the daemon's
// status snapshot, and a `.remote` sidecar next to a text doc marks a conflict.

import { readdirSync, statSync, existsSync } from "node:fs";
import { join, basename, extname } from "node:path";
import { stateIcon, stateColor, type DocStatusEntry } from "./status.js";

const BINARY_EXTENSIONS = new Set([
  ".png", ".jpg", ".jpeg", ".gif", ".svg", ".pdf",
  ".eps", ".bmp", ".tiff", ".ico", ".woff", ".woff2",
]);

export type NodeKind = "folder" | "doc" | "file";

export interface TreeNode {
  name: string;
  /** Path relative to the watch dir, forward slashes. */
  rel: string;
  kind: NodeKind;
  /** Sync state from the daemon status snapshot (docs only). */
  state?: string;
  /** True when a `<name>.remote` conflict sidecar exists next to a doc. */
  conflicted: boolean;
  children: TreeNode[];
}

export interface TreeFilters {
  /** Paths to skip entirely, e.g. the daemon's own `.olsync` dir. */
  ignore?: (rel: string, name: string) => boolean;
}

const defaultIgnore: TreeFilters["ignore"] = (rel) =>
  rel === ".olsync" || rel.startsWith(".olsync/") || rel.endsWith(".remote");

function kindOf(name: string): NodeKind {
  return BINARY_EXTENSIONS.has(extname(name).toLowerCase()) ? "file" : "doc";
}

function statusFor(docs: DocStatusEntry[], rel: string): string | undefined {
  for (const d of docs) {
    if (d.localPath && d.localPath.endsWith(rel)) return d.state;
  }
  // Fall back to matching by name for docs whose localPath was not recorded.
  const name = rel.split("/").pop();
  const match = docs.find((d) => d.name === name);
  return match?.state;
}

function hasConflict(watchDir: string, rel: string): boolean {
  return existsSync(join(watchDir, `${rel}.remote`));
}

function build(dir: string, watchDir: string, rel: string, docs: DocStatusEntry[], filters: TreeFilters): TreeNode[] {
  let entries: string[];
  try {
    entries = readdirSync(dir);
  } catch {
    return [];
  }
  entries.sort((a, b) => a.localeCompare(b));

  const nodes: TreeNode[] = [];
  for (const name of entries) {
    const childRel = rel ? `${rel}/${name}` : name;
    if (filters.ignore?.(childRel, name)) continue;

    let isDir = false;
    try {
      isDir = statSync(join(dir, name)).isDirectory();
    } catch {
      continue;
    }

    if (isDir) {
      nodes.push({
        name,
        rel: childRel,
        kind: "folder",
        conflicted: false,
        children: build(join(dir, name), watchDir, childRel, docs, filters),
      });
    } else {
      nodes.push({
        name,
        rel: childRel,
        kind: kindOf(name),
        state: statusFor(docs, childRel),
        conflicted: kindOf(name) === "doc" && hasConflict(watchDir, childRel),
        children: [],
      });
    }
  }

  // Folders first, then files; each group alphabetically.
  nodes.sort((a, b) => {
    if (a.kind === "folder" && b.kind !== "folder") return -1;
    if (a.kind !== "folder" && b.kind === "folder") return 1;
    return a.name.localeCompare(b.name);
  });
  return nodes;
}

export function buildTree(watchDir: string, docs: DocStatusEntry[], filters: TreeFilters = {}): TreeNode[] {
  return build(watchDir, watchDir, "", docs, { ignore: defaultIgnore, ...filters });
}

/** A flat, pre-order walk of the tree with an open/folder flag for rendering. */
export interface FlatNode {
  node: TreeNode;
  depth: number;
  open: boolean;
}

export function flatten(tree: TreeNode[], openDirs: Set<string>, depth = 0, out: FlatNode[] = []): FlatNode[] {
  for (const node of tree) {
    const open = node.kind === "folder" ? openDirs.has(node.rel) : false;
    out.push({ node, depth, open });
    if (node.kind === "folder" && open) {
      flatten(node.children, openDirs, depth + 1, out);
    }
  }
  return out;
}

export { stateIcon, stateColor, basename };
