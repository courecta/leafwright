// Project orchestrator.
//
// Connects, wires the parts together and routes events between them:
//   SyncContext   — shared state: the mirrored tree, the per-doc engines, the session
//   RemoteTree    — Overleaf's structure events applied to the local folder
//   LocalChanges  — local saves, new files and deletions sent to Overleaf
//   StatusWriter  — status.json and log rotation
// What stays here: startup, socket events, the liveness probe and reconnects. The
// per-document correctness lives in `DocSyncEngine`.

import { logger } from "../logger.js";
import { loadStored } from "../connection/cookieStore.js";
import { discoverAndSaveCsrf } from "../connection/http.js";
import { ensureSocketForProject, joinDoc, disconnectActive } from "../connection/socket.js";
import type { FolderEntity } from "../connection/projectTypes.js";
import type { ShareJsOp } from "../diff/diff_to_op.js";
import { joinFresh, isBlank } from "../sync_engine/fresh_join.js";
import { setShadow, removeShadow } from "../sync_engine/shadow.js";
import { DocSyncEngine } from "../sync_engine/doc_sync.js";
import { FileWatcher } from "../watcher/watcher.js";
import { existsSync, mkdirSync } from "node:fs";
import { dirname } from "node:path";
import { reconcileFile } from "../reconciliation/startup.js";
import { BINARY_GLOBS, downloadFile } from "../binary_sync/assets.js";
import { SyncContext, type DaemonConfig } from "./context.js";
import { RemoteTree } from "./remote_tree.js";
import { LocalChanges } from "./local_changes.js";
import { StatusWriter, lastVersions, type DocStatus } from "./status_writer.js";

export type { DaemonConfig } from "./context.js";
export type { DocStatus } from "./status_writer.js";

const TREE_EVENTS = ["reciveNewDoc", "reciveNewFile", "reciveNewFolder", "removeEntity", "reciveEntityRename", "reciveEntityMove"];
const STATUS_INTERVAL_MS = 5_000;

export class ProjectSync {
  readonly ctx: SyncContext;
  readonly remote: RemoteTree;
  readonly local: LocalChanges;
  private readonly status: StatusWriter;

  private socket: Awaited<ReturnType<typeof ensureSocketForProject>> | null = null;
  private watcher: FileWatcher | null = null;
  private running = false;
  private statusTimer: NodeJS.Timeout | null = null;
  private probeTimer: NodeJS.Timeout | null = null;
  private reconnecting = false;
  private previousVersions = new Map<string, number>();

  constructor(config: DaemonConfig) {
    this.ctx = new SyncContext(config);
    this.remote = new RemoteTree(this.ctx);
    this.local = new LocalChanges(this.ctx);
    this.status = new StatusWriter(this.ctx, () => this.socket?.connection ?? { state: "connected", since: null });
  }

  async start(): Promise<void> {
    this.running = true;
    const { ctx } = this;
    const { server, project_id, watch_dir } = ctx.config;

    logger.info(`Starting leafwright-sync for project ${project_id}`);
    logger.info(`  Server: ${server}`);
    logger.info(`  Watch: ${watch_dir}`);

    let identity = await loadStored(server);
    if (!identity) {
      throw new Error("No stored Overleaf session. Run 'leafwright-sync login' first.");
    }
    if (!identity.csrf || identity.csrf === "placeholder") {
      logger.info("Discovering CSRF token...");
      identity = await discoverAndSaveCsrf(server, identity.cookie);
    }
    ctx.identity = identity;

    this.socket = await ensureSocketForProject(server, project_id, identity);
    const project = this.socket.joinedProject;
    if (!project) {
      throw new Error("joinProject did not return project entity");
    }
    logger.info(`Connected. Project: "${project.name}", protocolVersion=${this.socket.protocolVersion}`);

    const rootFolder = project.rootFolder[0];
    if (!rootFolder) {
      throw new Error("Project has no root folder");
    }
    ctx.rootFolderId = rootFolder._id;
    ctx.buildMirror(rootFolder, "", null);

    this.previousVersions = lastVersions(watch_dir, project_id);
    const docs = this.collectDocs(rootFolder);
    logger.info(`Found ${docs.length} document(s) in project`);

    for (const doc of docs) {
      const localPath = ctx.mirror.atPath(doc.path) ? ctx.absLocal(doc.path) : null;
      if (!localPath) {
        logger.warn(`  ${doc.name} [${doc._id}] - no local file, skipping`);
        continue;
      }
      ctx.engines.set(doc._id, new DocSyncEngine(doc._id, doc.name, localPath));
      const rec = await this.joinAndReconcile(doc._id, doc.name, localPath);
      logger.info(`  ${doc.name} [${doc._id}] -> ${localPath} (${rec})`);
    }

    await this.fetchMissingFiles();

    if (ctx.engines.size === 0) {
      // Still run the daemon loop: a collaborator may add a file, or a local
      // .tex may appear (the watcher's onAdd pushes new local files up).
      logger.warn("No document mappings yet - watching for new files.");
    }

    this.socket.on("otUpdateApplied", (args: unknown[]) => this.handleRemoteEvent(args));
    for (const name of TREE_EVENTS) {
      this.socket.on(name, (args: unknown[]) => void this.remote.handle(name, args));
    }
    this.socket.on("otUpdateError", (args: unknown[]) => {
      const err = args[0] as { doc_id?: string; error?: string } | undefined;
      logger.warn(`otUpdateError: ${err?.error ?? "unknown"} (doc ${err?.doc_id ?? "?"}) raw=${JSON.stringify(args[0])}`);
      // Reconcile just that doc (the server rejected one op); if the server also
      // drops the connection, the reconnect path reconciles everything anyway.
      const engine = err?.doc_id ? ctx.engines.get(err.doc_id) : undefined;
      if (engine) void engine.reconcile();
    });
    this.socket.onReconnect = () => this.onSocketReconnect();

    this.watcher = new FileWatcher();
    this.watcher.start({
      dir: watch_dir,
      patterns: [...ctx.config.watch_globs, ...BINARY_GLOBS],
      debounceMs: ctx.config.debounce_ms,
      onChange: (filePath: string) => this.local.onChange(filePath),
      onAdd: (filePath: string) => void this.local.onAdd(filePath),
      onUnlink: (filePath: string) => this.local.onUnlink(filePath),
      isIgnored: (filePath: string, isDir?: boolean) => ctx.isLocallyIgnored(ctx.rel(filePath), isDir),
    });

    logger.info(`Daemon running. Watching ${ctx.engines.size} file(s)...`);

    void this.local.uploadNewLocalFiles();

    this.status.write();
    this.statusTimer = setInterval(() => {
      this.status.write();
      this.status.rotateLog();
    }, STATUS_INTERVAL_MS);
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
    for (const engine of this.ctx.engines.values()) {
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

  docStatuses(): DocStatus[] {
    return this.status.docStatuses();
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

  /**
   * Create the project's folders and download binary files (figures, data) that
   * are missing locally, as on a fresh clone. Files already on disk are left
   * alone: a local copy is never overwritten at startup. Runs before the watcher
   * starts, so these writes are not mistaken for local edits.
   */
  private async fetchMissingFiles(): Promise<void> {
    const { ctx } = this;
    let fetched = 0;
    for (const e of [...ctx.mirror.values()]) {
      if (!e.path) continue;
      const abs = ctx.absLocal(e.path);
      if (e.kind === "folder") {
        mkdirSync(abs, { recursive: true });
      } else if (e.kind === "file" && !existsSync(abs) && ctx.identity) {
        mkdirSync(dirname(abs), { recursive: true });
        try {
          await downloadFile(ctx.config.server, ctx.config.project_id, e.id, ctx.identity, abs);
          fetched++;
        } catch (err) {
          logger.warn(`  ${e.path}: download failed: ${(err as Error).message}`);
        }
      }
    }
    if (fetched) logger.info(`Downloaded ${fetched} missing file(s)`);
  }

  private collectDocs(folder: FolderEntity, parentPath = "", out: Array<{ _id: string; name: string; path: string }> = []): Array<{ _id: string; name: string; path: string }> {
    const folderPath = folder._id === this.ctx.rootFolderId ? "" : parentPath ? `${parentPath}/${folder.name}` : folder.name;
    for (const doc of folder.docs) {
      const path = folderPath ? `${folderPath}/${doc.name}` : doc.name;
      out.push({ _id: doc._id, name: doc.name, path });
    }
    for (const f of folder.folders) this.collectDocs(f, folderPath, out);
    return out;
  }

  private handleRemoteEvent(args: unknown[]): void {
    if (!args || args.length === 0) return;
    const update = args[0] as { doc: string; op?: ShareJsOp[]; v: number; hash?: string; meta?: { source?: string } };

    if (!update.doc) return;
    const engine = this.ctx.engines.get(update.doc);
    if (!engine) return;

    // Op-less otUpdateApplied = server confirming OUR op was applied.
    if (!update.op || update.op.length === 0) {
      engine.confirmEdit(update.v);
      return;
    }

    if (update.meta?.source === this.socket?.publicId) return;

    void engine.handleRemoteOp({ doc: update.doc, op: update.op, v: update.v, hash: update.hash });
  }

  /** After a reconnect, re-join every doc and reconcile local vs server (§10.3). */
  private async onSocketReconnect(): Promise<void> {
    if (this.reconnecting) {
      logger.debug("reconnect already in progress - skipping");
      return;
    }
    this.reconnecting = true;
    const { ctx } = this;
    try {
      // Re-fetch the project tree: docs/folders added or removed remotely while
      // disconnected never generate structure events. Rebuilt from scratch, so
      // entities that vanished really drop out.
      const root = this.socket?.joinedProject?.rootFolder?.[0];
      const oldPaths = new Map([...ctx.mirror.values()].map((e) => [e.id, e.path]));
      if (root) {
        ctx.mirror.clear();
        ctx.buildMirror(root, "", null);
      }

      const seen = new Set<string>();
      for (const ent of ctx.mirror.values()) {
        if (ent.kind !== "doc") continue;
        seen.add(ent.id);
        const engine = ctx.engines.get(ent.id);
        try {
          if (engine) {
            // Renamed or moved on Overleaf while we were away: carry the local file
            // (and any edits in it) to the new path before reconciling.
            const was = oldPaths.get(ent.id);
            if (was !== undefined && was !== ent.path) this.remote.moveLocal(was, ent.path);
            engine.setLocalPath(ctx.absLocal(ent.path));
            await engine.reconcile();
            logger.info(`  ${engine.name}: reconciled after reconnect`);
          } else {
            // New remote doc with no engine yet.
            const fresh = new DocSyncEngine(ent.id, ent.name, ctx.absLocal(ent.path));
            ctx.engines.set(ent.id, fresh);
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
      for (const [id, engine] of ctx.engines) {
        if (!seen.has(id)) {
          ctx.engines.delete(id);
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
    const version = this.previousVersions.get(docId);
    const result = await joinFresh(joinDoc, docId, name, version === undefined ? null : { version });
    const serverText = result.docLines.join("\n");

    // Never merge a blank answer into the file: against git's copy it reads as "everything
    // was deleted on Overleaf". Without the merge, a file with content is kept.
    const watchDir = isBlank(result) ? undefined : this.ctx.config.watch_dir;
    const rec = reconcileFile(localPath, serverText, result.version, watchDir, this.ctx.rel(localPath));

    // Merge-first reconciliation policy (unifies startup, reconnect, and resync):
    // a successful 3-way merge means the local portion survived and must be pushed up
    // so the server converges to the merged state. `onLocalEdit` sets shadow.text
    // = merged and returns the local delta to push; never silently drop a local edit.
    // Only an overlapping conflict surfaces a `.remote` sidecar.
    if (rec.status === "merged" && rec.merged) {
      const engine = this.ctx.engines.get(docId);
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

    if (rec.status === "conflict") logger.warn(`  ${name}: ${rec.message}`);
    else if (rec.status === "remote_only") logger.info(`  ${name}: ${rec.message}`);
    return rec.status;
  }
}
