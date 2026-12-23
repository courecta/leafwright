// Per-document sync engine.
//
// Owns the shadow state, the per-doc mutex, and the edit-confirmation handshake
// for a single Overleaf document. Local edits and incoming remote ops for this
// doc are serialized through the mutex so they never interleave.

import { readFileSync, writeFileSync } from "node:fs";
import { logger } from "../logger.js";
import { Mutex } from "./mutex.js";
import { getShadow, setShadow } from "./shadow.js";
import { onLocalEdit, onAck, onRemoteOp, confirmedOf } from "./state_machine.js";
import { applyOtUpdate, joinDoc } from "../connection/socket.js";
import { joinFresh, StaleDocError, RETRY_DELAYS_MS } from "./fresh_join.js";
import { markSelfWrite } from "../watcher/self_write.js";
import { createHash } from "node:crypto";
import { textToOps } from "../diff/diff_to_op.js";
import { mergeUnconfirmed } from "../reconciliation/startup.js";
import type { OtUpdate } from "../connection/socket.js";
import type { ShareJsOp } from "../diff/diff_to_op.js";

export interface RemoteUpdate {
  doc: string;
  op: ShareJsOp[];
  v: number;
  hash?: string;
}

function blobHash(content: string): string {
  return createHash("sha1").update("blob " + content.length + "\x00" + content).digest("hex");
}

/** The engine's connection to the server; tests pass a fake. */
export interface DocIo {
  joinDoc: typeof joinDoc;
  applyOtUpdate: typeof applyOtUpdate;
  /** How long to wait for the server's echo confirming an edit. */
  confirmMs: number;
  /** Waits between asking again when the server's answer looks out of date. */
  staleDelaysMs: number[];
  /** When to try again after giving up on such an answer. */
  staleRetryMs: number;
}

const DEFAULT_IO: DocIo = { joinDoc, applyOtUpdate, confirmMs: 3_000, staleDelaysMs: RETRY_DELAYS_MS, staleRetryMs: 30_000 };

export class DocSyncEngine {
  readonly docId: string;
  readonly name: string;
  private _localPath: string;
  private readonly io: DocIo;

  private mutex = new Mutex();
  private pendingEdit: { baseVersion: number; resolve: () => void } | null = null;

  constructor(docId: string, name: string, localPath: string, io: Partial<DocIo> = {}) {
    this.docId = docId;
    this.name = name;
    this._localPath = localPath;
    this.io = { ...DEFAULT_IO, ...io };
  }

  /**
   * Bring the file and shadow back in line with the server after a reconnect, under
   * this doc's lock so it can't interleave with a save or a remote op. Merges against
   * what the server last confirmed (see resync), so an edit that was in flight when the
   * connection dropped is kept, and pushed again if it never arrived.
   */
  reconcile(): Promise<void> {
    return this.mutex.runExclusive(() => this.resync());
  }

  get localPath(): string {
    return this._localPath;
  }

  setLocalPath(path: string): void {
    this._localPath = path;
  }

  /** Handle a local file write: diff against shadow, submit ops. */
  handleLocalEdit(_content?: string): Promise<void> {
    return this.mutex.runExclusive(async () => {
      const shadow = getShadow(this.docId);
      if (!shadow) return;

      // The watcher's captured `content` is a snapshot taken at event time and
      // debounced; between then and now a remote op may have advanced the
      // shadow. Diffing against that snapshot would misattribute remote content
      // as user-deleted. The disk is the user's ground truth — re-read it under
      // the mutex so we always diff against the current shadow AND current disk.
      let content: string;
      try {
        content = readFileSync(this.localPath, "utf-8");
      } catch {
        return;
      }
      if (content === shadow.text) {
        // No effective change (e.g. the daemon's own remote pull already
        // updated the disk and shadow in lockstep).
        return;
      }

      const transition = onLocalEdit(this.docId, content);
      logger.info(`Local edit: ${this.name} -> ${transition.newState}`);
      if (transition.opToSend) {
        await this.submitOps(transition.opToSend);
      }
    });
  }

  /** Handle an incoming remote op broadcast (already filtered to not be our own). */
  handleRemoteOp(update: RemoteUpdate): Promise<void> {
    return this.mutex.runExclusive(async () => {
      const shadow = getShadow(this.docId);
      if (!shadow) return;

      if (update.v < shadow.version) {
        // Concurrent op: our optimistic ack advanced shadow.version past this
        // op's base (the server applied a collaborator op before/with ours).
        // The in-flight transform context is already gone, so applying blindly
        // would corrupt — resync to the authoritative state instead. Never
        // silently drop a collaborator's edit.
        logger.warn(`Concurrent op (v${update.v} < shadow v${shadow.version}) - resyncing ${this.name}`);
        await this.resync();
        return;
      }
      if (update.v > shadow.version) {
        logger.warn(`Version gap: server v${update.v} > shadow v${shadow.version} - resyncing ${this.name}`);
        await this.resync();
        return;
      }

      let localText: string;
      try {
        localText = readFileSync(this.localPath, "utf-8");
      } catch {
        localText = shadow.text;
      }

      // Was the shadow synchronized BEFORE we fold? If so, the fold will create
      // a NEW in-flight op that has never been sent to the server — it must be
      // submitted after transforming. If we were already awaitingAck, the
      // in-flight op was ALREADY sent; the server transformed it itself, and
      // re-submitting it would DUPLICATE the edit on the server.
      const wasSynchronized = shadow.state === "synchronized";

      // CRITICAL: fold any pending local disk edit into the state machine
      // BEFORE applying the remote op. If the disk diverges from the shadow
      // (a local save the watcher hasn't turned into an op yet), the divergence
      // is a USER edit that must be preserved and OT-transformed against the
      // remote op — never clobbered. `onLocalEdit` records it as the
      // in-flight/buffered op; `onRemoteOp` then transforms it correctly and
      // `newShadowText` reflects both sides' intent.
      if (localText !== shadow.text) {
        const transition = onLocalEdit(this.docId, localText);
        if (transition.opToSend) {
          logger.debug(`  Folded pending local edit of ${this.name} before remote op (${transition.newState})`);
        }
      }

      // ShareJS bumps the version by 1 per applied update, regardless of how
      // many op components are in the array.
      const newVersion = update.v + 1;

      try {
        const result = onRemoteOp(this.docId, update.op, newVersion, localText, true);
        if (update.hash && update.hash !== blobHash(result.newShadowText)) {
          logger.warn(`  Hash mismatch after applying remote op — server state may differ`);
        }
        // Only write to disk if the disk actually differs from the converged
        // shadow. (If we folded a pending local edit, newShadowText already
        // includes it, so this write preserves the user's intent + the remote.)
        if (result.newShadowText !== localText) {
          markSelfWrite(this.localPath, result.newShadowText);
          writeFileSync(this.localPath, result.newShadowText, "utf-8");
          logger.info(`Remote edit: ${this.name} (v${update.v} -> v${newVersion}, ${update.op.length} ops)`);
        }
        // Submit ONLY if the fold created a new op that was never transmitted.
        // A pre-existing in-flight op was already sent; the server transformed
        // it against this remote op itself, so resending would duplicate it.
        const shadowNow = getShadow(this.docId);
        if (wasSynchronized && shadowNow && shadowNow.inFlightOp && shadowNow.state !== "synchronized") {
          await this.submitOps(shadowNow.inFlightOp);
        }
      } catch (err) {
        logger.error(`Remote op could not be applied to ${this.name}: ${(err as Error).message} - resyncing`);
        await this.resync();
      }
    });
  }

  /** Resolve a pending edit confirmation (op-less otUpdateApplied echo). */
  confirmEdit(version: number): void {
    if (this.pendingEdit && version >= this.pendingEdit.baseVersion) {
      const resolve = this.pendingEdit.resolve;
      this.pendingEdit = null;
      resolve();
    }
  }

  /**
   * Liveness probe: re-join the doc (refreshing the room subscription) and
   * verify the socket is actually responsive. Runs under this engine's
   * mutex so it cannot interleave with handleLocalEdit/handleRemoteOp mutating
   * the same shadow. A joinDoc timeout means the socket is silently dead
   * (half-open) — the caller forces a reconnect.
   */
  async probe(): Promise<void> {
    return this.mutex.runExclusive(async () => {
      const result = await this.io.joinDoc(this.docId);
      const shadow = getShadow(this.docId);
      if (shadow && result.version > shadow.version) {
        // Missed remote ops. Resetting only the shadow would leave the disk stale,
        // and the next save would push the collaborators' text as a deletion:
        // reconcile the disk too.
        logger.warn(`  ${this.name} was behind (v${shadow.version} -> v${result.version}); resyncing`);
        await this.resync();
      }
    });
  }

  /**
   * Push a local edit (already on disk) up to the server. Used by the reconciliation
   * path after a 3-way merge so the server converges to the merged state too.
   * Returns the new state (awaitingAck unless the edit was a no-op).
   */
  async pushLocalEdit(content: string): Promise<string> {
    return this.mutex.runExclusive(async () => {
      const transition = onLocalEdit(this.docId, content);
      if (transition.opToSend) {
        await this.submitOps(transition.opToSend);
      }
      return transition.newState;
    });
  }

  /**
   * Re-fetch the doc from the server and reset the shadow, WITHOUT abandoning
   * a diverged local disk. The disk is the user's ground truth: if it diverges
   * from the last shadow we knew (a pending local edit), we 3-way merge it
   * against the authoritative server text (old shadow as base) so BOTH sides'
   * changes survive, then push the local portion up. If the merge overlaps it
   * is a genuine conflict — keep local, preserve server in a `.remote` sidecar.
   * Never let a stale debounced local edit reinterpret server content as a
   * user deletion (that was the silent data-loss path).
   */
  async resync(): Promise<void> {
    try {
      const prevShadow = getShadow(this.docId);
      const known = prevShadow ? { version: prevShadow.version, text: confirmedOf(prevShadow) } : null;
      const result = await joinFresh(this.io.joinDoc, this.docId, this.name, known, this.io.staleDelaysMs);
      const serverText = result.docLines.join("\n");

      let diskText: string;
      try {
        diskText = readFileSync(this.localPath, "utf-8");
      } catch {
        diskText = prevShadow?.text ?? serverText;
      }

      // What the disk should become, and whether a local delta needs pushing up.
      // The merge base is what the server last CONFIRMED, not the shadow text: the
      // shadow already holds an unconfirmed local edit, and treating it as agreed
      // would make the disk look unchanged and overwrite the edit with the server.
      let nextDisk = serverText;
      let localDelta: ShareJsOp[] | null = null;
      let conflict = false;

      if (diskText !== serverText && prevShadow) {
        const r = mergeUnconfirmed(confirmedOf(prevShadow), diskText, serverText);
        if (r === null) {
          conflict = true;
        } else {
          nextDisk = r.text;
          if (r.push) localDelta = textToOps(serverText, r.text);
        }
      }

      setShadow({
        docId: this.docId,
        path: this.name,
        text: serverText,
        version: result.version,
        inFlightOp: null,
        bufferedOp: null,
        state: "synchronized",
      });

      if (conflict) {
        writeFileSync(`${this.localPath}.remote`, serverText, "utf-8");
        logger.warn(`  Resync conflict for ${this.name}: local and server overlap. Server copy at ${this.localPath}.remote`);
        // Keep the local file; the user resolves the conflict. Do not push.
      } else if (nextDisk !== diskText) {
        markSelfWrite(this.localPath, nextDisk);
        writeFileSync(this.localPath, nextDisk, "utf-8");
        logger.info(`  Resynced ${this.name} -> v${result.version} (disk reconciled with server)`);
      } else {
        logger.info(`  Resynced ${this.name} -> v${result.version}`);
      }

      if (localDelta && localDelta.length > 0) {
        // Push the local portion (transformed past the missed server ops) so the
        // server converges to the merged state too.
        const transition = onLocalEdit(this.docId, nextDisk);
        if (transition.opToSend) {
          logger.info(`  Pushing merged local edit of ${this.name} after resync (${transition.newState})`);
          await this.submitOps(transition.opToSend);
        }
      }
    } catch (err) {
      logger.error(`  Resync failed for ${this.name}: ${(err as Error).message}`);
      if (err instanceof StaleDocError) {
        setTimeout(() => {
          if (getShadow(this.docId)) void this.reconcile(); // unless the doc was removed meanwhile
        }, this.io.staleRetryMs).unref?.();
      }
    }
  }

  private async submitOps(ops: ShareJsOp[]): Promise<void> {
    const shadow = getShadow(this.docId);
    if (!shadow) return;

    const update: OtUpdate = {
      doc: this.docId,
      op: ops,
      v: shadow.version,
      lastV: shadow.version,
      hash: blobHash(shadow.text),
    };
    const baseVersion = update.v;

    // Register a pending confirmation BEFORE sending. The server broadcasts an
    // op-less `otUpdateApplied` echo after applying our op — that is the proof
    // the edit landed (not just that the frame was acked).
    const confirmed = new Promise<void>((resolve) => {
      this.pendingEdit = { baseVersion, resolve };
    });

    try {
      await this.io.applyOtUpdate(this.docId, update);

      const ok = await Promise.race([
        confirmed.then(() => true),
        new Promise<boolean>((r) => setTimeout(() => r(false), this.io.confirmMs)),
      ]);

      if (!ok) {
        logger.warn(`  Edit to ${this.name} not confirmed by server echo within ${this.io.confirmMs}ms - resyncing`);
        await this.resync();
        return;
      }

      // IMPORTANT: compute the new version from the CURRENT shadow. Concurrent
      // remote ops processed during the echo wait already bumped shadow.version;
      // our op adds exactly one more. Capturing `shadow.version + 1` before the
      // await would REGRESS the version when remote ops landed in between.
      const shadowNow = getShadow(this.docId);
      const newVersion = (shadowNow?.version ?? shadow.version) + 1;
      const ackTransition = onAck(this.docId, newVersion);
      logger.info(`  Synced ${this.name} -> v${newVersion}`);

      if (ackTransition.opToSend) {
        await this.submitOps(ackTransition.opToSend);
      }
    } catch (err) {
      this.pendingEdit = null;
      logger.error(`  Sync failed for ${this.name}: ${(err as Error).message} - resyncing`);
      await this.resync();
    }
  }
}
