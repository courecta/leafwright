// Project orchestrator.
//
// Owns the socket connection, the Overleaf file-tree -> local-file mappings,
// the file watcher, and routing of incoming socket events to the per-doc sync
// engines. The per-document correctness lives in `DocSyncEngine`.

import { resolve, dirname } from "node:path";
import { accessSync, mkdirSync, writeFileSync, renameSync, rmSync, rmdirSync, readFileSync, readdirSync, statSync, existsSync, openSync, readSync, closeSync } from "node:fs";
import { CONFIG_DIR } from "../config.js";
import { logger } from "../logger.js";
import { loadStored, type StoredCookie } from "../connection/cookieStore.js";
import { discoverAndSaveCsrf, olPostJson, olDelete } from "../connection/http.js";
import { ensureSocketForProject, joinDoc, disconnectActive } from "../connection/socket.js";
import { setShadow, getShadow, removeShadow } from "../sync_engine/shadow.js";
import { DocSyncEngine } from "../sync_engine/doc_sync.js";
import { confirmedOf } from "../sync_engine/state_machine.js";
import { FileWatcher } from "../watcher/watcher.js";
import { markSelfWrite, markPathSelfWrite } from "../watcher/self_write.js";
import { reconcileFile, relPath } from "../reconciliation/startup.js";
import { isBinaryPath, uploadFile, downloadFile, BINARY_GLOBS } from "../binary_sync/assets.js";
import { IgnoreMatcher } from "../watcher/ignore.js";
import { Mutex } from "../sync_engine/mutex.js";
import type { ProjectEntity, FolderEntity } from "../connection/projectTypes.js";
import { ProjectTree } from "./project_tree.js";

const STATUS_HEARTBEAT_MS = 60_000;

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms));
}

export interface DaemonConfig {
  server: string;
  project_id: string;
  watch_dir: string;
  watch_globs: string[];
  debounce_ms: number;
}

export interface DocStatus {
  name: string;
  localPath: string;
  state: string;
  version: number;
}

export class ProjectSync {
  private socket: Awaited<ReturnType<typeof ensureSocketForProject>> | null = null;
  private project: ProjectEntity | null = null;
  private engines = new Map<string, DocSyncEngine>();
  private mirror = new ProjectTree();
  private rootFolderId: string | null = null;
  private identity: StoredCookie | null = null;
  private watcher: FileWatcher | null = null;
  private running = false;
  private statusTimer: NodeJS.Timeout | null = null;
  private probeTimer: NodeJS.Timeout | null = null;
  private reconnecting = false;
  private readonly ignore: IgnoreMatcher;
  private readonly folderLock = new Mutex();

  constructor(private config: DaemonConfig) {
    this.ignore = new IgnoreMatcher(config.watch_dir);
  }

  async start(): Promise<void> {
    this.running = true;
    const { server, project_id, watch_dir } = this.config;

    logger.info(`Starting leafwright-sync for project ${project_id}`);
    logger.info(`  Server: ${server}`);
    logger.info(`  Watch: ${watch_dir}`);

    let identity = await loadStored(server);
    if (!identity) {
      throw new Error("No stored credentials. Run 'leafwright-sync init' first.");
    }
    if (!identity.csrf || identity.csrf === "placeholder") {
      logger.info("Discovering CSRF token...");
      identity = await discoverAndSaveCsrf(server, identity.cookie);
    }
    this.identity = identity;

    this.socket = await ensureSocketForProject(server, project_id, identity);
    this.project = this.socket.joinedProject;

    if (!this.project) {
      throw new Error("joinProject did not return project entity");
    }

    logger.info(`Connected. Project: "${this.project.name}", protocolVersion=${this.socket.protocolVersion}`);

    const rootFolder = this.project.rootFolder[0];
    if (!rootFolder) {
      throw new Error("Project has no root folder");
    }
    this.rootFolderId = rootFolder._id;
    this.buildMirror(rootFolder, "", null);

    const docs = this.collectDocs(rootFolder);
    logger.info(`Found ${docs.length} document(s) in project`);

    for (const doc of docs) {
      const localPath = this.findLocalFile(doc.path);
      if (!localPath) {
        logger.warn(`  ${doc.name} [${doc._id}] - no local file, skipping`);
        continue;
      }

      this.engines.set(doc._id, new DocSyncEngine(doc._id, doc.name, localPath));
      const rec = await this.joinAndReconcile(doc._id, doc.name, localPath);
      logger.info(`  ${doc.name} [${doc._id}] -> ${localPath} (${rec})`);
    }

    if (this.engines.size === 0) {
      // Still run the daemon loop: a collaborator may add a file, or a local
      // .tex may appear (the watcher's onAdd pushes new local files up).
      logger.warn("No document mappings yet - watching for new files.");
    }

    this.socket.on("otUpdateApplied", (args: unknown[]) => this.handleRemoteEvent(args));
    for (const name of ["reciveNewDoc", "reciveNewFile", "reciveNewFolder", "removeEntity", "reciveEntityRename", "reciveEntityMove"]) {
      this.socket.on(name, (args: unknown[]) => this.handleTreeEvent(name, args));
    }
    this.socket.on("otUpdateError", (args: unknown[]) => {
      const err = args[0] as { doc_id?: string; error?: string } | undefined;
      logger.warn(`otUpdateError: ${err?.error ?? "unknown"} (doc ${err?.doc_id ?? "?"}) raw=${JSON.stringify(args[0])}`);
      // Reconcile just that doc (the server rejected one op); if the server also
      // drops the connection, the reconnect path reconciles everything anyway.
      const engine = err?.doc_id ? this.engines.get(err.doc_id) : undefined;
      if (engine) void engine.reconcile();
    });
    this.socket.onReconnect = () => this.onSocketReconnect();

    this.watcher = new FileWatcher();
    this.watcher.start({
      dir: watch_dir,
      patterns: [...this.config.watch_globs, ...BINARY_GLOBS],
      debounceMs: this.config.debounce_ms,
      onChange: (filePath: string) => this.handleFileChange(filePath),
      onAdd: (filePath: string) => this.handleLocalFileAdded(filePath),
      onUnlink: (filePath: string) => this.handleLocalFileRemoved(filePath),
      isIgnored: (filePath: string, isDir?: boolean) =>
        this.isLocallyIgnored(relPath(watch_dir, filePath), isDir),
    });

    logger.info(`Daemon running. Watching ${this.engines.size} file(s)...`);

    void this.syncStartupLocalFiles();

    this.writeStatus();
    this.statusTimer = setInterval(() => {
      this.writeStatus();
      this.maybeRotateLog();
    }, 5_000);
    this.statusTimer.unref?.();

    const probeMs = Number(process.env.OL_PROBE_INTERVAL_MS) || 30 * 60 * 1000;
    this.probeTimer = setInterval(() => void this.runLivenessProbe(), probeMs);
    this.probeTimer.unref?.();
  }

  /**
   * Periodic liveness probe (§11.3 / long-idle zombie mitigation). Re-joins each
   * doc, which both refreshes the room subscription and verifies the socket is
   * actually responsive. If a joinDoc times out, the socket is silently dead
   * (half-open) — force a reconnect.
   */
  private async runLivenessProbe(): Promise<void> {
    logger.info("Liveness probe...");
    for (const engine of this.engines.values()) {
      try {
        await engine.probe();
      } catch (err) {
        logger.warn(`Liveness probe failed for ${engine.name}: ${(err as Error).message} - forcing reconnect`);
        this.socket?.forceReconnect();
        return;
      }
    }
    logger.info("Liveness probe complete.");
  }

  /**
   * First-run: upload any local files that exist on disk but are not yet in the
   * project mirror (new .tex/.bib docs and binary assets present before the
   * watcher started).
   */
  private async syncStartupLocalFiles(): Promise<void> {
    const watchExts = this.config.watch_globs
      .flatMap((g) => g.split(","))
      .map((g) => {
        const m = /\.([a-z0-9]+)$/i.exec(g.replace(/\*/g, ""));
        return m ? m[1].toLowerCase() : null;
      })
      .filter((e): e is string => e !== null);
    const exts = new Set([...watchExts, ...BINARY_GLOBS.map((g) => /\.([a-z0-9]+)$/i.exec(g)?.[1]?.toLowerCase() ?? "")]);

    for (const filePath of this.collectFiles(this.config.watch_dir)) {
      const ext = filePath.split(".").pop()?.toLowerCase() ?? "";
      if (!exts.has(ext)) continue;
      const rel = relPath(this.config.watch_dir, filePath);
      if (this.mirror.atPath(rel)) continue;
      try {
        await this.handleLocalFileAdded(filePath);
        await sleep(300);
      } catch (err) {
        logger.warn(`  Startup sync of ${rel} failed: ${(err as Error).message}`);
      }
    }
  }

  private collectFiles(dir: string, out: string[] = []): string[] {
    for (const entry of readdirSync(dir)) {
      // Skip the daemon's own state dir, dotfiles, and heavy dependency trees
      // (node_modules) that should never be mirrored to Overleaf.
      if (entry === CONFIG_DIR || entry.startsWith(".")) continue;
      const full = resolve(dir, entry);
      try {
        const isDir = statSync(full).isDirectory();
        if (this.isLocallyIgnored(relPath(this.config.watch_dir, full), isDir)) continue;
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

  private lastStatus = "";
  private lastStatusAt = 0;

  /**
   * Write .leafwright-sync/status.json when the per-file states changed, and at least
   * once a minute so readers can tell the daemon is alive (its age is shown).
   */
  private writeStatus(): void {
    const docs = this.docStatuses();
    const key = JSON.stringify(docs);
    const now = Date.now();
    if (key === this.lastStatus && now - this.lastStatusAt < STATUS_HEARTBEAT_MS) return;
    const status = { pid: process.pid, project: this.config.project_id, docs, updatedAt: now };
    try {
      writeFileSync(resolve(this.config.watch_dir, CONFIG_DIR, "status.json"), JSON.stringify(status, null, 2));
      this.lastStatus = key;
      this.lastStatusAt = now;
    } catch {
      /* best-effort */
    }
  }

  private maybeRotateLog(): void {
    try {
      const logPath = resolve(this.config.watch_dir, CONFIG_DIR, "daemon.log");
      const { size } = statSync(logPath);
      // Cap at ~5MB; keep the last ~100KB so recent context survives rotation.
      if (size > 5 * 1024 * 1024) {
        const buf = Buffer.alloc(100 * 1024);
        const fd = openSync(logPath, "r");
        const bytesRead = readSync(fd, buf, 0, buf.length, size - buf.length);
        closeSync(fd);
        // Trim to the next newline so we don't leave a truncated first line.
        let start = 0;
        while (start < bytesRead && buf[start] !== 0x0a) start++;
        if (start < bytesRead) start++;
        writeFileSync(logPath, buf.subarray(start, bytesRead));
        logger.info("rotated daemon.log (exceeded 5MB)");
      }
    } catch {
      /* best-effort */
    }
  }

  docStatuses(): DocStatus[] {
    const out: DocStatus[] = [];
    for (const engine of this.engines.values()) {
      const shadow = getShadow(engine.docId);
      out.push({
        name: engine.name,
        localPath: engine.localPath,
        state: shadow?.state ?? "unknown",
        version: shadow?.version ?? -1,
      });
    }
    return out;
  }

  isRunning(): boolean {
    return this.running;
  }

  async stop(): Promise<void> {
    this.running = false;
    if (this.statusTimer) {
      clearInterval(this.statusTimer);
      this.statusTimer = null;
    }
    if (this.probeTimer) {
      clearInterval(this.probeTimer);
      this.probeTimer = null;
    }
    if (this.watcher) {
      this.watcher.stop();
      this.watcher = null;
    }
    disconnectActive();
    this.socket = null;
    logger.info("Daemon stopped.");
  }

  private collectDocs(folder: import("../connection/projectTypes.js").FolderEntity, parentPath = "", out: Array<{ _id: string; name: string; path: string }> = []): Array<{ _id: string; name: string; path: string }> {
    const folderPath = folder._id === this.rootFolderId ? "" : parentPath ? `${parentPath}/${folder.name}` : folder.name;
    for (const doc of folder.docs) {
      const path = folderPath ? `${folderPath}/${doc.name}` : doc.name;
      out.push({ _id: doc._id, name: doc.name, path });
    }
    for (const f of folder.folders) this.collectDocs(f, folderPath, out);
    return out;
  }

  private findLocalFile(rel: string): string | null {
    const ent = this.mirror.atPath(rel);
    return ent ? this.absLocal(ent.path) : null;
  }

  private buildMirror(folder: FolderEntity, parentPath: string, parentId: string | null): void {
    const isRoot = folder._id === this.rootFolderId;
    const folderPath = isRoot ? "" : parentPath ? `${parentPath}/${folder.name}` : folder.name;
    if (!isRoot) {
      this.mirror.set(folder._id, { id: folder._id, kind: "folder", name: folder.name, path: folderPath, parentId });
    }
    for (const doc of folder.docs) {
      const path = folderPath ? `${folderPath}/${doc.name}` : doc.name;
      this.mirror.set(doc._id, { id: doc._id, kind: "doc", name: doc.name, path, parentId: folder._id });
    }
    for (const ref of folder.fileRefs) {
      const path = folderPath ? `${folderPath}/${ref.name}` : ref.name;
      this.mirror.set(ref._id, { id: ref._id, kind: "file", name: ref.name, path, parentId: folder._id });
    }
    for (const sub of folder.folders) {
      this.buildMirror(sub, folderPath, folder._id);
    }
  }

  private absLocal(path: string): string {
    return resolve(this.config.watch_dir, path);
  }

  /** Mirror a project-structure event to the local filesystem. */
  private async handleTreeEvent(name: string, args: unknown[]): Promise<void> {
    try {
      if (name === "reciveNewDoc") {
        const parentId = args[0] as string;
        const entity = args[1] as { _id: string; name: string };
        await this.mirrorNewDoc(parentId, entity);
      } else if (name === "reciveNewFile") {
        const parentId = args[0] as string;
        const entity = args[1] as { _id: string; name: string };
        this.mirrorNewFile(parentId, entity);
      } else if (name === "reciveNewFolder") {
        const parentId = args[0] as string;
        const folder = args[1] as { _id: string; name: string };
        this.mirrorNewFolder(parentId, folder);
      } else if (name === "reciveEntityRename") {
        const entityId = args[0] as string;
        const newName = args[1] as string;
        this.mirrorRename(entityId, newName);
      } else if (name === "reciveEntityMove") {
        const entityId = args[0] as string;
        const destFolderId = args[1] as string;
        this.mirrorMove(entityId, destFolderId);
      } else if (name === "removeEntity") {
        const entityId = args[0] as string;
        this.mirrorRemove(entityId);
      }
    } catch (err) {
      logger.error(`Tree event ${name} handling failed: ${(err as Error).message}`);
    }
  }

  private async mirrorNewDoc(parentId: string, entity: { _id: string; name: string }): Promise<void> {
    const parent = this.mirror.get(parentId);
    const rel = parent && parent.path ? `${parent.path}/${entity.name}` : entity.name;
    const abs = this.absLocal(rel);
    mkdirSync(dirname(abs), { recursive: true });

    // Fetch the doc content and register it as a synced engine.
    const result = await joinDoc(entity._id);
    const serverText = result.docLines.join("\n");

    let existingLocal: string | null = null;
    try {
      existingLocal = readFileSync(abs, "utf-8");
    } catch {
      /* file doesn't exist yet */
    }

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
    this.engines.set(entity._id, engine);
    this.mirror.set(entity._id, { id: entity._id, kind: "doc", name: entity.name, path: rel, parentId });

    if (existingLocal !== null && existingLocal !== serverText) {
      // Local file already had content (created locally then pushed up).
      // Preserve it and push it to the new empty remote doc via OT.
      markSelfWrite(abs, existingLocal);
      logger.info(`  Tree: new doc ${rel} (local content preserved, pushing up)`);
      await engine.handleLocalEdit(existingLocal);
    } else {
      markSelfWrite(abs, serverText);
      writeFileSync(abs, serverText, "utf-8");
      logger.info(`  Tree: new doc ${rel} -> ${abs} (v${result.version})`);
    }
  }

  private mirrorNewFile(parentId: string, entity: { _id: string; name: string }): void {
    const parent = this.mirror.get(parentId);
    const rel = parent && parent.path ? `${parent.path}/${entity.name}` : entity.name;
    const abs = this.absLocal(rel);
    mkdirSync(dirname(abs), { recursive: true });
    this.mirror.set(entity._id, { id: entity._id, kind: "file", name: entity.name, path: rel, parentId });
    if (this.identity) {
      // Mark the download as a self-write so the watcher doesn't loop on it.
      markPathSelfWrite(abs);
      void downloadFile(this.config.server, this.config.project_id, entity._id, this.identity, abs).catch((err) =>
        logger.warn(`  Tree: download of ${rel} failed: ${(err as Error).message}`),
      );
    } else {
      markSelfWrite(abs, "");
      writeFileSync(abs, "", "utf-8");
    }
    logger.info(`  Tree: new file ${rel}`);
  }

  private mirrorNewFolder(parentId: string, folder: { _id: string; name: string }): void {
    const parent = this.mirror.get(parentId);
    const rel = parent && parent.path ? `${parent.path}/${folder.name}` : folder.name;
    mkdirSync(this.absLocal(rel), { recursive: true });
    this.mirror.set(folder._id, { id: folder._id, kind: "folder", name: folder.name, path: rel, parentId });
    logger.info(`  Tree: new folder ${rel}`);
  }

  private mirrorRename(entityId: string, newName: string): void {
    const ent = this.mirror.get(entityId);
    if (!ent) return;
    const oldAbs = this.absLocal(ent.path);
    const parent = ent.parentId ? this.mirror.get(ent.parentId) : null;
    const rel = parent && parent.path ? `${parent.path}/${newName}` : newName;
    const newAbs = this.absLocal(rel);
    mkdirSync(dirname(newAbs), { recursive: true });
    try {
      renameSync(oldAbs, newAbs);
    } catch (err) {
      logger.error(`  Tree: rename failed ${oldAbs} -> ${newAbs}: ${(err as Error).message}`);
      return;
    }
    const oldPath = ent.path;
    ent.name = newName;
    this.rebasePaths(oldPath, rel);
    logger.info(`  Tree: renamed ${oldAbs} -> ${newAbs}`);
  }

  /**
   * After a rename or move, give the entity AND everything under it its new path,
   * and point their engines at the new files. Updating only the folder itself left
   * the children at their old paths: the watcher then reported them deleted there,
   * and the daemon deleted them on Overleaf.
   */
  private rebasePaths(oldPath: string, newPath: string): void {
    for (const e of this.mirror.rebase(oldPath, newPath)) {
      if (e.kind === "doc") this.engines.get(e.id)?.setLocalPath(this.absLocal(e.path));
    }
  }

  private mirrorMove(entityId: string, destFolderId: string): void {
    const ent = this.mirror.get(entityId);
    if (!ent) return;
    const dest = this.mirror.get(destFolderId);
    const oldAbs = this.absLocal(ent.path);
    const rel = dest && dest.path ? `${dest.path}/${ent.name}` : ent.name;
    const newAbs = this.absLocal(rel);
    mkdirSync(dirname(newAbs), { recursive: true });
    try {
      renameSync(oldAbs, newAbs);
    } catch (err) {
      logger.error(`  Tree: move failed ${oldAbs} -> ${newAbs}: ${(err as Error).message}`);
      return;
    }
    const oldPath = ent.path;
    ent.parentId = destFolderId;
    this.rebasePaths(oldPath, rel);
    logger.info(`  Tree: moved ${oldAbs} -> ${newAbs}`);
  }

  private mirrorRemove(entityId: string): void {
    const ent = this.mirror.get(entityId);
    if (!ent) return;
    const removed = this.mirror.under(ent.path);
    // Delete only what Overleaf tracked, never untracked local files in a removed
    // folder. A doc with local edits the server never confirmed is kept as
    // <file>.unsynced instead of being deleted with it.
    for (const e of removed.filter((x) => x.kind !== "folder")) {
      const abs = this.absLocal(e.path);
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
        rmdirSync(this.absLocal(e.path));
      } catch {
        /* not empty: untracked local files stay */
      }
    }
    for (const e of removed) {
      this.mirror.delete(e.id);
      if (e.kind === "doc") {
        this.engines.delete(e.id);
        removeShadow(e.id);
      }
    }
    logger.info(`  Tree: removed ${ent.path}`);
  }

  /** Move a local file to where the project now has it, if it is still at the old place. */
  private moveLocal(fromRel: string, toRel: string): void {
    const from = this.absLocal(fromRel);
    const to = this.absLocal(toRel);
    if (!existsSync(from) || existsSync(to)) return;
    try {
      mkdirSync(dirname(to), { recursive: true });
      renameSync(from, to);
      logger.info(`  Tree: ${fromRel} is now ${toRel} on Overleaf; moved locally`);
    } catch (err) {
      logger.error(`  Tree: could not move ${fromRel} -> ${toRel}: ${(err as Error).message}`);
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

  /** True if rel is, or lies under, an entity that exists in the Overleaf project. */
  private isTracked(rel: string): boolean {
    // Every folder holding a tracked entity is itself an entity, so "rel or something
    // under it is tracked" is just "rel is in the tree". Runs on every watcher event.
    return this.mirror.atPath(rel) !== undefined;
  }

  /**
   * Should a local path be kept out of Overleaf? Only untracked paths can be
   * ignored: anything already in the project keeps syncing (see ignore.ts).
   */
  private isLocallyIgnored(rel: string, isDir?: boolean): boolean {
    if (!rel || rel === ".") return false;
    return !this.isTracked(rel) && this.ignore.ignores(rel, isDir);
  }

  private folderIdForPath(relDir: string): string | null {
    if (!relDir) return this.rootFolderId;
    const e = this.mirror.atPath(relDir);
    return e?.kind === "folder" ? e.id : null;
  }

  /**
   * Make sure every folder on relDir exists in Overleaf, creating missing ones,
   * and return the deepest folder's id. Serialized so two new files in the same
   * new folder don't both try to create it.
   */
  private ensureRemoteFolder(relDir: string): Promise<string> {
    return this.folderLock.runExclusive(async () => {
      if (!this.identity || !this.rootFolderId) throw new Error("not connected");
      let parentId = this.rootFolderId;
      let path = "";
      for (const seg of relDir.split("/").filter(Boolean)) {
        path = path ? `${path}/${seg}` : seg;
        const existing = this.folderIdForPath(path);
        if (existing) {
          parentId = existing;
          continue;
        }
        const res = await olPostJson(
          this.config.server,
          `/project/${this.config.project_id}/folder`,
          { name: seg, parent_folder_id: parentId },
          this.identity,
        );
        if (!res.ok) throw new Error(`create folder ${path} failed (${res.status})`);
        const folder = (await res.json()) as { _id?: string };
        if (!folder._id) throw new Error(`create folder ${path}: no id in response`);
        // Record it now; the reciveNewFolder broadcast that follows is idempotent.
        this.mirror.set(folder._id, { id: folder._id, kind: "folder", name: seg, path, parentId });
        logger.info(`  Local->remote: created Overleaf folder ${path}`);
        parentId = folder._id;
      }
      return parentId;
    });
  }

  /** A new local file appeared: create it in Overleaf (doc, or binary upload). */
  private async handleLocalFileAdded(filePath: string): Promise<void> {
    if (!this.identity || !this.rootFolderId) return;
    const rel = relPath(this.config.watch_dir, filePath);
    const slash = rel.lastIndexOf("/");
    const name = slash >= 0 ? rel.slice(slash + 1) : rel;
    const relDir = slash >= 0 ? rel.slice(0, slash) : "";

    // Skip self-writes and files already known in the mirror.
    if (this.mirror.atPath(rel)) return;
    if (this.isLocallyIgnored(rel, false)) {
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
        await uploadFile(
          this.config.server,
          this.config.project_id,
          folderId,
          this.identity,
          filePath,
          name,
        );
        logger.info(`  Local->remote: uploaded binary ${rel}`);
      } catch (err) {
        logger.warn(`  Local->remote: binary upload failed for ${rel}: ${(err as Error).message}`);
      }
      return;
    }

    try {
      const res = await olPostJson(
        this.config.server,
        `/project/${this.config.project_id}/doc`,
        { name, parent_folder_id: folderId },
        this.identity,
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

  /** A local file disappeared. Polling fires a false `unlink` on a truncate-rewrite,
   *  so confirm the file is truly gone before deleting it remotely. */
  private handleLocalFileRemoved(filePath: string): void {
    if (!this.identity) return;
    const rel = relPath(this.config.watch_dir, filePath);
    const ent = this.mirror.atPath(rel);
    if (!ent || ent.kind === "folder") return;
    setTimeout(() => {
      if (existsSync(filePath)) return; // truncate-rewrite; file is back
      if (this.mirror.get(ent.id)?.path !== rel) return; // moved or renamed meanwhile, not deleted
      void this.deleteRemoteEntity(ent.kind, ent.id, rel);
    }, 1_500);
  }

  private async deleteRemoteEntity(kind: string, id: string, rel: string): Promise<void> {
    if (!this.identity) return;
    try {
      const res = await olDelete(this.config.server, `/project/${this.config.project_id}/${kind}/${id}`, this.identity);
      if (res.ok) {
        logger.info(`  Local->remote: deleted Overleaf ${kind} for ${rel}`);
      } else {
        logger.warn(`  Local->remote: delete failed for ${rel} (${res.status})`);
      }
    } catch (err) {
      logger.warn(`  Local->remote: delete error for ${rel}: ${(err as Error).message}`);
    }
  }

  private handleFileChange(filePath: string): void {
    const rel = relPath(this.config.watch_dir, filePath);
    const ent = this.mirror.atPath(rel);
    if (isBinaryPath(filePath)) {
      // Whole-file upload. Re-upload overwrites by name (verified: no duplicate),
      // and downloaded binaries are marked path-self-write so we never loop.
      if (ent?.kind === "file" && this.identity) {
        void uploadFile(
          this.config.server,
          this.config.project_id,
          ent.parentId ?? this.rootFolderId ?? "",
          this.identity,
          filePath,
          ent.name,
        ).catch((err) => logger.warn(`  Binary upload failed for ${rel}: ${(err as Error).message}`));
      }
      return;
    }
    // The engine reads the file itself, under its lock; an echo of our own write
    // equals its shadow and is a no-op there.
    const engine = ent?.kind === "doc" ? this.engines.get(ent.id) : undefined;
    if (engine) void engine.handleLocalEdit();
  }

  private handleRemoteEvent(args: unknown[]): void {
    if (!args || args.length === 0) return;
    const update = args[0] as {
      doc: string;
      op?: import("../diff/diff_to_op.js").ShareJsOp[];
      v: number;
      meta?: { source?: string };
    };

    if (!update.doc) return;
    const engine = this.engines.get(update.doc);
    if (!engine) return;

    // Op-less otUpdateApplied = server confirming OUR op was applied.
    if (!update.op || update.op.length === 0) {
      engine.confirmEdit(update.v);
      return;
    }

    if (update.meta?.source === this.socket?.publicId) return;

    void engine.handleRemoteOp({ doc: update.doc, op: update.op, v: update.v, hash: (update as { hash?: string }).hash });
  }

  /** After a reconnect, re-join every doc and reconcile local vs server (§10.3). */
  private async onSocketReconnect(): Promise<void> {
    if (this.reconnecting) {
      logger.debug("reconnect already in progress - skipping");
      return;
    }
    this.reconnecting = true;
    try {
      // Re-fetch the project tree: docs/folders added or removed remotely while
      // disconnected never generate structure events. Rebuilt from scratch, so
      // entities that vanished really drop out.
      const root = this.socket?.joinedProject?.rootFolder?.[0];
      const oldPaths = new Map([...this.mirror.values()].map((e) => [e.id, e.path]));
      if (root) {
        this.mirror.clear();
        this.buildMirror(root, "", null);
      }

      const seen = new Set<string>();
      for (const ent of this.mirror.values()) {
        if (ent.kind !== "doc") continue;
        seen.add(ent.id);
        const engine = this.engines.get(ent.id);
        try {
          if (engine) {
            // Renamed or moved on Overleaf while we were away: carry the local file
            // (and any edits in it) to the new path before reconciling.
            const was = oldPaths.get(ent.id);
            if (was !== undefined && was !== ent.path) this.moveLocal(was, ent.path);
            engine.setLocalPath(this.absLocal(ent.path));
            await engine.reconcile();
            logger.info(`  ${engine.name}: reconciled after reconnect`);
          } else {
            // New remote doc with no engine yet.
            const fresh = new DocSyncEngine(ent.id, ent.name, this.absLocal(ent.path));
            this.engines.set(ent.id, fresh);
            const rec = await this.joinAndReconcile(fresh.docId, fresh.name, fresh.localPath);
            logger.info(`  ${fresh.name}: ${rec} (new)`);
          }
        } catch (err) {
          // One doc failing must not abandon the rest of the reconnect.
          logger.error(`  Failed to reconcile ${ent.path}: ${(err as Error).message}`);
        }
      }
      // Docs that vanished from the project: stop syncing them. Their local files
      // stay (they may hold edits); a delete while offline is not applied blindly.
      for (const [id, engine] of this.engines) {
        if (!seen.has(id)) {
          this.engines.delete(id);
          removeShadow(id);
          logger.warn(`  ${engine.name}: no longer in the Overleaf project; local file kept, no longer synced`);
        }
      }
      logger.info("Reconnect complete.");
    } finally {
      this.reconnecting = false;
    }
  }

  /**
   * joinDoc a document, then reconcile the local file against the server state.
   * The shadow is always set to the authoritative server state; the local file is
   * merged (git) or preserved with a `.remote` sidecar on conflict. Never silently
   * overwrites local-only changes.
   */
  private async joinAndReconcile(docId: string, name: string, localPath: string): Promise<string> {
    const result = await joinDoc(docId);
    const serverText = result.docLines.join("\n");

    const rec = reconcileFile(localPath, serverText, result.version, this.config.watch_dir, relPath(this.config.watch_dir, localPath));

    // Merge-first reconciliation policy (unifies startup, reconnect, and resync):
    // a successful 3-way merge means the local portion survived and must be pushed up
    // so the server converges to the merged state. `onLocalEdit` sets shadow.text
    // = merged and returns the local delta to push; never silently drop a local edit.
    // Only an overlapping conflict surfaces a `.remote` sidecar.
    if (rec.status === "merged" && rec.merged) {
      const engine = this.engines.get(docId);
      if (engine) {
        await engine.pushLocalEdit(rec.merged);
        logger.info(`  ${name}: ${rec.message}; pushing local portion`);
      }
      return rec.status;
    }

    // No merge needed: the server is authoritative. Set the shadow to the
    // server state; on conflict, keep the local file and surface a `.remote` sidecar.
    setShadow({
      docId,
      path: name,
      text: serverText,
      version: result.version,
      inFlightOp: null,
      bufferedOp: null,
      state: "synchronized",
    });

    switch (rec.status) {
      case "conflict":
        logger.warn(`  ${name}: ${rec.message}`);
        break;
      case "remote_only":
        logger.info(`  ${name}: ${rec.message}`);
        break;
      default:
        break;
    }
    return rec.status;
  }
}
