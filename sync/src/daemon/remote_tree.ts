// Overleaf's project-structure events, applied to the local folder: new docs, files
// and folders, renames, moves and deletes. Never loses local edits or untracked files.

import { dirname } from "node:path";
import { mkdirSync, writeFileSync, renameSync, rmSync, rmdirSync, readFileSync, existsSync } from "node:fs";
import { logger } from "../logger.js";
import { joinDoc } from "../connection/socket.js";
import { setShadow, getShadow, removeShadow } from "../sync_engine/shadow.js";
import { joinFresh } from "../sync_engine/fresh_join.js";
import { DocSyncEngine } from "../sync_engine/doc_sync.js";
import { confirmedOf } from "../sync_engine/state_machine.js";
import { markSelfWrite, markPathSelfWrite } from "../watcher/self_write.js";
import { downloadFile } from "../binary_sync/assets.js";
import type { SyncContext } from "./context.js";

export class RemoteTree {
  constructor(private readonly ctx: SyncContext) {}

  /** Mirror a project-structure event to the local filesystem. */
  async handle(name: string, args: unknown[]): Promise<void> {
    try {
      if (name === "reciveNewDoc") {
        await this.newDoc(args[0] as string, args[1] as { _id: string; name: string });
      } else if (name === "reciveNewFile") {
        this.newFile(args[0] as string, args[1] as { _id: string; name: string });
      } else if (name === "reciveNewFolder") {
        this.newFolder(args[0] as string, args[1] as { _id: string; name: string });
      } else if (name === "reciveEntityRename") {
        this.rename(args[0] as string, args[1] as string);
      } else if (name === "reciveEntityMove") {
        this.move(args[0] as string, args[1] as string);
      } else if (name === "removeEntity") {
        this.remove(args[0] as string);
      }
    } catch (err) {
      logger.error(`Tree event ${name} handling failed: ${(err as Error).message}`);
    }
  }

  private childPath(parentId: string, name: string): string {
    const parent = this.ctx.mirror.get(parentId);
    return parent && parent.path ? `${parent.path}/${name}` : name;
  }

  async newDoc(parentId: string, entity: { _id: string; name: string }): Promise<void> {
    const rel = this.childPath(parentId, entity.name);
    const abs = this.ctx.absLocal(rel);
    mkdirSync(dirname(abs), { recursive: true });

    let existingLocal: string | null = null;
    try {
      existingLocal = readFileSync(abs, "utf-8");
    } catch {
      /* file doesn't exist yet */
    }

    // Fetch the doc content and register it as a synced engine. With a local file, we
    // most likely just created the doc from it, so an empty one is expected.
    const result = existingLocal ? await joinDoc(entity._id) : await joinFresh(joinDoc, entity._id, rel, null);
    const serverText = result.docLines.join("\n");

    setShadow({
      docId: entity._id,
      path: rel,
      text: serverText,
      version: result.version,
      inFlightOp: null,
      bufferedOp: null,
      state: "synchronized",
    });
    const engine = new DocSyncEngine(entity._id, entity.name, abs);
    this.ctx.engines.set(entity._id, engine);
    this.ctx.mirror.set(entity._id, { id: entity._id, kind: "doc", name: entity.name, path: rel, parentId });

    if (existingLocal !== null && existingLocal !== serverText) {
      // Local file already had content (created locally then pushed up).
      // Preserve it and push it to the new empty remote doc via OT.
      markSelfWrite(abs, existingLocal);
      logger.info(`  Tree: new doc ${rel} (local content preserved, pushing up)`);
      await engine.handleLocalEdit();
    } else {
      markSelfWrite(abs, serverText);
      writeFileSync(abs, serverText, "utf-8");
      logger.info(`  Tree: new doc ${rel} -> ${abs} (v${result.version})`);
    }
  }

  newFile(parentId: string, entity: { _id: string; name: string }): void {
    const rel = this.childPath(parentId, entity.name);
    const abs = this.ctx.absLocal(rel);
    mkdirSync(dirname(abs), { recursive: true });
    this.ctx.mirror.set(entity._id, { id: entity._id, kind: "file", name: entity.name, path: rel, parentId });
    const { identity, config } = this.ctx;
    if (identity) {
      // Mark the download as a self-write so the watcher doesn't loop on it.
      markPathSelfWrite(abs);
      void downloadFile(config.server, config.project_id, entity._id, identity, abs).catch((err) =>
        logger.warn(`  Tree: download of ${rel} failed: ${(err as Error).message}`),
      );
    } else {
      markSelfWrite(abs, "");
      writeFileSync(abs, "", "utf-8");
    }
    logger.info(`  Tree: new file ${rel}`);
  }

  newFolder(parentId: string, folder: { _id: string; name: string }): void {
    const rel = this.childPath(parentId, folder.name);
    mkdirSync(this.ctx.absLocal(rel), { recursive: true });
    this.ctx.mirror.set(folder._id, { id: folder._id, kind: "folder", name: folder.name, path: rel, parentId });
    logger.info(`  Tree: new folder ${rel}`);
  }

  rename(entityId: string, newName: string): void {
    const ent = this.ctx.mirror.get(entityId);
    if (!ent) return;
    const rel = ent.parentId ? this.childPath(ent.parentId, newName) : newName;
    if (!this.renameLocal(ent.path, rel, "rename")) return;
    const oldPath = ent.path;
    ent.name = newName;
    this.rebasePaths(oldPath, rel);
    logger.info(`  Tree: renamed ${oldPath} -> ${rel}`);
  }

  move(entityId: string, destFolderId: string): void {
    const ent = this.ctx.mirror.get(entityId);
    if (!ent) return;
    const rel = this.childPath(destFolderId, ent.name);
    if (!this.renameLocal(ent.path, rel, "move")) return;
    const oldPath = ent.path;
    ent.parentId = destFolderId;
    this.rebasePaths(oldPath, rel);
    logger.info(`  Tree: moved ${oldPath} -> ${rel}`);
  }

  private renameLocal(fromRel: string, toRel: string, what: string): boolean {
    const from = this.ctx.absLocal(fromRel);
    const to = this.ctx.absLocal(toRel);
    mkdirSync(dirname(to), { recursive: true });
    try {
      renameSync(from, to);
      return true;
    } catch (err) {
      logger.error(`  Tree: ${what} failed ${from} -> ${to}: ${(err as Error).message}`);
      return false;
    }
  }

  /**
   * After a rename or move, give the entity AND everything under it its new path,
   * and point their engines at the new files. Updating only the folder itself left
   * the children at their old paths: the watcher then reported them deleted there,
   * and the daemon deleted them on Overleaf.
   */
  private rebasePaths(oldPath: string, newPath: string): void {
    for (const e of this.ctx.mirror.rebase(oldPath, newPath)) {
      if (e.kind === "doc") this.ctx.engines.get(e.id)?.setLocalPath(this.ctx.absLocal(e.path));
    }
  }

  remove(entityId: string): void {
    const { mirror, engines } = this.ctx;
    const ent = mirror.get(entityId);
    if (!ent) return;
    const removed = mirror.under(ent.path);
    // Delete only what Overleaf tracked, never untracked local files in a removed
    // folder. A doc with local edits the server never confirmed is kept as
    // <file>.unsynced instead of being deleted with it.
    for (const e of removed.filter((x) => x.kind !== "folder")) {
      const abs = this.ctx.absLocal(e.path);
      try {
        if (e.kind === "doc" && this.hasUnsyncedEdits(e.id, abs)) {
          renameSync(abs, `${abs}.unsynced`);
          logger.warn(`  Tree: ${e.path} was deleted on Overleaf but had unsynced local edits; kept as ${e.path}.unsynced`);
        } else {
          rmSync(abs, { force: true });
        }
      } catch (err) {
        logger.error(`  Tree: remove failed ${abs}: ${(err as Error).message}`);
      }
    }
    // Folders last, deepest first, and only when nothing local is left in them.
    for (const e of removed.filter((x) => x.kind === "folder").sort((a, b) => b.path.length - a.path.length)) {
      try {
        rmdirSync(this.ctx.absLocal(e.path));
      } catch {
        /* not empty: untracked local files stay */
      }
    }
    for (const e of removed) {
      mirror.delete(e.id);
      if (e.kind === "doc") {
        engines.delete(e.id);
        removeShadow(e.id);
      }
    }
    logger.info(`  Tree: removed ${ent.path}`);
  }

  /** Move a local file to where the project now has it, if it is still at the old place. */
  moveLocal(fromRel: string, toRel: string): void {
    const from = this.ctx.absLocal(fromRel);
    const to = this.ctx.absLocal(toRel);
    if (!existsSync(from) || existsSync(to)) return;
    if (this.renameLocal(fromRel, toRel, "move")) {
      logger.info(`  Tree: ${fromRel} is now ${toRel} on Overleaf; moved locally`);
    }
  }

  /** The file differs from what the server last confirmed for this doc. */
  private hasUnsyncedEdits(docId: string, abs: string): boolean {
    const shadow = getShadow(docId);
    if (!shadow) return false;
    try {
      return readFileSync(abs, "utf-8") !== confirmedOf(shadow);
    } catch {
      return false;
    }
  }
}
