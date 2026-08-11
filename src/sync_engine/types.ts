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
