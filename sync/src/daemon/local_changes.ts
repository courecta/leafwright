// Local changes, sent to Overleaf: saves (to the doc's engine, or a binary upload),
// new files (created in Overleaf, folders included), deletions, and the startup pass
// that uploads local files the project doesn't have yet.

import { resolve } from "node:path";
import { readdirSync, statSync, existsSync } from "node:fs";
import { CONFIG_DIR } from "../config.js";
import { logger } from "../logger.js";
import { olPostJson, olDelete } from "../connection/http.js";
import { isBinaryPath, uploadFile, BINARY_GLOBS } from "../binary_sync/assets.js";
import { Mutex } from "../sync_engine/mutex.js";
import type { SyncContext } from "./context.js";

const DELETE_CONFIRM_MS = 1_500;
const STARTUP_UPLOAD_GAP_MS = 300;

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms));
}

export class LocalChanges {
  private readonly folderLock = new Mutex();

  constructor(private readonly ctx: SyncContext) {}

  /** A watched file was saved. */
  onChange(filePath: string): void {
    const { ctx } = this;
    const rel = ctx.rel(filePath);
    const ent = ctx.mirror.atPath(rel);
    if (isBinaryPath(filePath)) {
      // Whole-file upload. Re-upload overwrites by name (verified: no duplicate),
      // and downloaded binaries are marked path-self-write so we never loop.
      if (ent?.kind === "file" && ctx.identity) {
        void uploadFile(
          ctx.config.server,
          ctx.config.project_id,
          ent.parentId ?? ctx.rootFolderId ?? "",
          ctx.identity,
          filePath,
          ent.name,
        ).catch((err) => logger.warn(`  Binary upload failed for ${rel}: ${(err as Error).message}`));
      }
      return;
    }
    // The engine reads the file itself, under its lock; an echo of our own write
    // equals its shadow and is a no-op there.
    const engine = ent?.kind === "doc" ? ctx.engines.get(ent.id) : undefined;
    if (engine) void engine.handleLocalEdit();
  }

  /** A new local file appeared: create it in Overleaf (doc, or binary upload). */
  async onAdd(filePath: string): Promise<void> {
    const { ctx } = this;
    if (!ctx.identity || !ctx.rootFolderId) return;
    const rel = ctx.rel(filePath);
    const slash = rel.lastIndexOf("/");
    const name = slash >= 0 ? rel.slice(slash + 1) : rel;
    const relDir = slash >= 0 ? rel.slice(0, slash) : "";

    // Skip files already known in the mirror.
    if (ctx.mirror.atPath(rel)) return;
    if (ctx.isLocallyIgnored(rel, false)) {
      logger.debug(`  Local->remote: ${rel} is ignored (.overleafignore)`);
      return;
    }

    // Create the file in its own folder, not the project root.
    let folderId: string;
    try {
      folderId = await this.ensureRemoteFolder(relDir);
    } catch (err) {
      logger.warn(`  Local->remote: could not create folder for ${rel}: ${(err as Error).message}`);
      return;
    }

    if (isBinaryPath(filePath)) {
      try {
        await uploadFile(ctx.config.server, ctx.config.project_id, folderId, ctx.identity, filePath, name);
        logger.info(`  Local->remote: uploaded binary ${rel}`);
      } catch (err) {
        logger.warn(`  Local->remote: binary upload failed for ${rel}: ${(err as Error).message}`);
      }
      return;
    }

    try {
      const res = await olPostJson(
        ctx.config.server,
        `/project/${ctx.config.project_id}/doc`,
        { name, parent_folder_id: folderId },
        ctx.identity,
      );
      if (res.ok) {
        logger.info(`  Local->remote: created Overleaf doc for ${rel}`);
      } else {
        logger.warn(`  Local->remote: create doc failed for ${rel} (${res.status})`);
      }
    } catch (err) {
      logger.warn(`  Local->remote: create doc error for ${rel}: ${(err as Error).message}`);
    }
  }

  /** A local file disappeared. Confirm it is truly gone (not rewritten, not moved by
   *  the daemon itself) before deleting it remotely. */
  onUnlink(filePath: string): void {
    const { ctx } = this;
    if (!ctx.identity) return;
    const rel = ctx.rel(filePath);
    const ent = ctx.mirror.atPath(rel);
    if (!ent || ent.kind === "folder") return;
    setTimeout(() => {
      if (existsSync(filePath)) return; // truncate-rewrite; file is back
      if (ctx.mirror.get(ent.id)?.path !== rel) return; // moved or renamed meanwhile, not deleted
      void this.deleteRemote(ent.kind, ent.id, rel);
    }, DELETE_CONFIRM_MS);
  }

  async deleteRemote(kind: string, id: string, rel: string): Promise<void> {
    const { ctx } = this;
    if (!ctx.identity) return;
    try {
      const res = await olDelete(ctx.config.server, `/project/${ctx.config.project_id}/${kind}/${id}`, ctx.identity);
      if (res.ok) {
        logger.info(`  Local->remote: deleted Overleaf ${kind} for ${rel}`);
      } else {
        logger.warn(`  Local->remote: delete failed for ${rel} (${res.status})`);
      }
    } catch (err) {
      logger.warn(`  Local->remote: delete error for ${rel}: ${(err as Error).message}`);
    }
  }

  private folderIdForPath(relDir: string): string | null {
    if (!relDir) return this.ctx.rootFolderId;
    const e = this.ctx.mirror.atPath(relDir);
    return e?.kind === "folder" ? e.id : null;
  }

  /**
   * Make sure every folder on relDir exists in Overleaf, creating missing ones,
   * and return the deepest folder's id. Serialized so two new files in the same
   * new folder don't both try to create it.
   */
  private ensureRemoteFolder(relDir: string): Promise<string> {
    return this.folderLock.runExclusive(async () => {
      const { ctx } = this;
      if (!ctx.identity || !ctx.rootFolderId) throw new Error("not connected");
      let parentId = ctx.rootFolderId;
      let path = "";
      for (const seg of relDir.split("/").filter(Boolean)) {
        path = path ? `${path}/${seg}` : seg;
        const existing = this.folderIdForPath(path);
        if (existing) {
          parentId = existing;
          continue;
        }
        const res = await olPostJson(
          ctx.config.server,
          `/project/${ctx.config.project_id}/folder`,
          { name: seg, parent_folder_id: parentId },
          ctx.identity,
        );
        if (!res.ok) throw new Error(`create folder ${path} failed (${res.status})`);
        const folder = (await res.json()) as { _id?: string };
        if (!folder._id) throw new Error(`create folder ${path}: no id in response`);
        // Record it now; the reciveNewFolder broadcast that follows is idempotent.
        ctx.mirror.set(folder._id, { id: folder._id, kind: "folder", name: seg, path, parentId });
        logger.info(`  Local->remote: created Overleaf folder ${path}`);
        parentId = folder._id;
      }
      return parentId;
    });
  }

  /**
   * First run: upload any local files that exist on disk but are not yet in the
   * project mirror (new .tex/.bib docs and binary assets present before the
   * watcher started).
   */
  async uploadNewLocalFiles(): Promise<void> {
    const { ctx } = this;
    const watchExts = ctx.config.watch_globs
      .flatMap((g) => g.split(","))
      .map((g) => {
        const m = /\.([a-z0-9]+)$/i.exec(g.replace(/\*/g, ""));
        return m ? m[1].toLowerCase() : null;
      })
      .filter((e): e is string => e !== null);
    const exts = new Set([...watchExts, ...BINARY_GLOBS.map((g) => /\.([a-z0-9]+)$/i.exec(g)?.[1]?.toLowerCase() ?? "")]);

    for (const filePath of this.collectFiles(ctx.config.watch_dir)) {
      const ext = filePath.split(".").pop()?.toLowerCase() ?? "";
      if (!exts.has(ext)) continue;
      const rel = ctx.rel(filePath);
      if (ctx.mirror.atPath(rel)) continue;
      try {
        await this.onAdd(filePath);
        await sleep(STARTUP_UPLOAD_GAP_MS);
      } catch (err) {
        logger.warn(`  Startup sync of ${rel} failed: ${(err as Error).message}`);
      }
    }
  }

  private collectFiles(dir: string, out: string[] = []): string[] {
    for (const entry of readdirSync(dir)) {
      // Skip the daemon's own state dir, dotfiles, and ignored trees (node_modules,
      // .overleafignore entries) that should never be mirrored to Overleaf.
      if (entry === CONFIG_DIR || entry.startsWith(".")) continue;
      const full = resolve(dir, entry);
      try {
        const isDir = statSync(full).isDirectory();
        if (this.ctx.isLocallyIgnored(this.ctx.rel(full), isDir)) continue;
        if (isDir) {
          this.collectFiles(full, out);
        } else {
          out.push(full);
        }
      } catch {
        /* ignore */
      }
    }
    return out;
  }
}
