import type { ShareJsOp } from "../diff/diff_to_op.js";

export type SyncState = "synchronized" | "awaitingAck" | "awaitingAckWithBuffer";

export interface ShadowDoc {
  docId: string;
  path: string;
  text: string;
  version: number;
  inFlightOp: ShareJsOp[] | null;
  bufferedOp: ShareJsOp[] | null;
  state: SyncState;
  /**
   * The text as the server last confirmed it: `text` minus any local edit that is
   * in flight or buffered. Undefined means "same as text" (nothing unconfirmed).
   * It is the merge base when a send fails: without it, an unconfirmed local edit
   * looks like the agreed state and a resync overwrites it.
   */
  confirmedText?: string;
}

export interface FileChangeEvent {
  path: string;
  content: string;
  timestamp: number;
}

export interface RemoteOtEvent {
  docId: string;
  op: ShareJsOp[];
  v: number;
  meta?: { source?: string; user_id?: string };
}
