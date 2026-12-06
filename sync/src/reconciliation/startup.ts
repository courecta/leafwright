// Startup/reconnect reconciliation (§10.3).
//
// On daemon start or reconnect, we can't assume local and remote are in sync.
// We compare the local on-disk file against the server's current content:
//   - identical            -> shadow = server, in sync
//   - local missing        -> write server content, shadow = server
//   - divergent + git repo -> attempt a 3-way merge (git HEAD as common
//                             ancestor) via `git merge-file`
//   - divergent + no merge -> write server to a `.remote` sidecar, keep local,
//                             surface a conflict. NEVER silently overwrite (G6).

import { readFileSync, writeFileSync, existsSync, mkdirSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { resolve, relative, join, dirname } from "node:path";
import { logger } from "../logger.js";
import { textToOps } from "../diff/diff_to_op.js";
import { transformOps, applyOp } from "../ot/transform.js";

export interface ReconciliationResult {
  path: string;
  status: "in_sync" | "local_only" | "remote_only" | "merged" | "conflict";
  message: string;
  /** The merged text when status === "merged" (local + server, disjoint); undefined otherwise. */
  merged?: string;
}

/**
 * Changed range of `other` relative to `base`, in base coordinates [start, end).
 * `end` may be > base.length when `other` is longer.
 */
function changedRange(base: string, other: string): [number, number] {
  let prefix = 0;
  while (prefix < base.length && prefix < other.length && base[prefix] === other[prefix]) prefix++;
  let suffix = 0;
  while (
    suffix < base.length - prefix &&
    suffix < other.length - prefix &&
    base[base.length - 1 - suffix] === other[other.length - 1 - suffix]
  ) {
    suffix++;
  }
  const start = prefix;
  const end = base.length - suffix;
  return [start, end];
}

/**
 * Deterministic 3-way merge of local vs server against a common ancestor.
 *
 * Uses our OT machinery rather than `git merge-file` (whose line heuristic
 * false-conflicts on small/adjacent edits). Each side's changed range is
 * computed against the ancestor; if the ranges are disjoint the edits compose
 * cleanly via OT transform; if they overlap it is a genuine conflict (null).
 */
export function attemptThreeWayMerge(base: string, localContent: string, serverContent: string): string | null {
  if (localContent === serverContent) return localContent;
  if (localContent === base) return serverContent;
  if (serverContent === base) return localContent;

  const [lStart, lEnd] = changedRange(base, localContent);
  const [sStart, sEnd] = changedRange(base, serverContent);

  const overlap = lStart < sEnd && sStart < lEnd;
  if (overlap) return null;

  const localOp = textToOps(base, localContent);
  const serverOp = textToOps(base, serverContent);
  const serverOpPrime = transformOps(localOp, serverOp);
  try {
    const merged = applyOp(localContent, serverOpPrime);
    return merged;
  } catch {
    return null;
  }
}

/**
 * Reconcile the disk with a freshly fetched server text when a local edit may not
 * have reached the server (a send failed, or its confirmation timed out).
 *
 * `base` is the last server-confirmed text, `disk` the file (with the user's edit),
 * `server` what the server holds now. Either the edit never arrived (server = base
 * + others' edits: merge, then push the local part) or it did (server = disk +
 * others' edits: take the server, push nothing). Returns the new disk text and
 * whether a local delta must be pushed, or null for a genuine conflict.
 */
export function mergeUnconfirmed(base: string, disk: string, server: string): { text: string; push: boolean } | null {
  if (disk === server) return { text: disk, push: false };
  if (disk === base) return { text: server, push: false }; // nothing local: pull
  // Did the edit arrive (and someone else edit too)? Then the server differs from
  // the disk only outside the region the user changed. Checked BEFORE merging: the
  // merge would see the user's edit on both sides and apply it twice. If the edit
  // had not arrived, the server lacks it, so the difference covers that region.
  const [eStart, eEndBase] = changedRange(base, disk);
  const eEnd = eEndBase + (disk.length - base.length); // the user's change, in disk coordinates
  const [cStart, cEnd] = changedRange(disk, server);
  if (cEnd < eStart || cStart > eEnd) return { text: server, push: false };
  const merged = attemptThreeWayMerge(base, disk, server);
  if (merged !== null) return { text: merged, push: merged !== server };
  return null;
}

/**
 * Attempt a 3-way merge of local vs server against a common ancestor from git HEAD.
 * Returns the merged content, or null if no ancestor is available or the merge
 * is not clean.
 */
export function attemptGitMerge(
  watchDir: string,
  relPath: string,
  localContent: string,
  serverContent: string,
): string | null {
  if (!existsSync(join(watchDir, ".git"))) return null;

  let baseContent: string;
  try {
    baseContent = execFileSync("git", ["-C", watchDir, "show", `HEAD:${relPath}`], {
      encoding: "utf-8",
      stdio: ["ignore", "pipe", "ignore"],
    });
  } catch {
    return null; // file not in HEAD (new file) or no commits
  }

  return attemptThreeWayMerge(baseContent, localContent, serverContent);
}

/**
 * Reconcile a single file. Returns the resolution. Does NOT update the shadow —
 * the caller sets shadow to the server state afterward.
 */
export function reconcileFile(
  localPath: string,
  serverText: string,
  serverVersion: number,
  watchDir?: string,
  relPath?: string,
): ReconciliationResult {
  const localExists = existsSync(localPath);
  const localContent = localExists ? readFileSync(localPath, "utf-8") : "";

  if (!localExists) {
    // A fresh clone has none of the project's subfolders yet.
    mkdirSync(dirname(localPath), { recursive: true });
    writeFileSync(localPath, serverText, "utf-8");
    return {
      path: localPath,
      status: "remote_only",
      message: `File not present locally - wrote server content (v${serverVersion})`,
    };
  }

  if (localContent === serverText) {
    return {
      path: localPath,
      status: "in_sync",
      message: "Local and server are identical",
    };
  }

  // Divergence: try a git 3-way merge when possible.
  if (watchDir && relPath) {
    try {
      const merged = attemptGitMerge(watchDir, relPath, localContent, serverText);
      if (merged !== null) {
        writeFileSync(localPath, merged, "utf-8");
        return {
          path: localPath,
          status: "merged",
          message: "3-way merged local and server changes (git HEAD as ancestor)",
          merged,
        };
      }
    } catch (err) {
      logger.warn(`  git merge failed: ${(err as Error).message}`);
    }
  }

  const remoteSidecarPath = `${localPath}.remote`;
  writeFileSync(remoteSidecarPath, serverText, "utf-8");
  logger.warn("divergence detected - wrote remote sidecar", {
    path: localPath,
    sidecar: remoteSidecarPath,
    serverVersion,
  });

  return {
    path: localPath,
    status: "conflict",
    message: `CONFLICT: local and server differ. Remote version written to ${remoteSidecarPath}. Resolve manually.`,
  };
}

export function relPath(watchDir: string, localPath: string): string {
  return relative(watchDir, localPath).split("\\").join("/");
}

export { resolve };
