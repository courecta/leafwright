// OT client state machine — implements §9 of DOC.md.
//
// Three states per document:
//   synchronized           — shadow matches server exactly, no op in flight
//   awaitingAck            — one op sent to server, not yet acknowledged
//   awaitingAckWithBuffer  — op in flight AND further local changes accumulated

import type { ShareJsOp } from "../diff/diff_to_op.js";
import { textToOps } from "../diff/diff_to_op.js";
import { logger } from "../logger.js";
import { getShadow, setShadow } from "./shadow.js";
import type { ShadowDoc } from "./types.js";
import { transformOps, composeOps, applyOp } from "../ot/transform.js";

/** The server-confirmed text of a shadow (see ShadowDoc.confirmedText). */
export function confirmedOf(shadow: ShadowDoc): string {
  return shadow.confirmedText ?? shadow.text;
}

export interface StateTransition {
  newState: ShadowDoc["state"];
  opToSend: ShareJsOp[] | null;
}

export function onLocalEdit(docId: string, newText: string): StateTransition {
  const shadow = getShadow(docId);
  if (!shadow) {
    logger.error("no shadow for doc", { docId });
    return { newState: "synchronized", opToSend: null };
  }

  const diff = textToOps(shadow.text, newText);
  if (diff.length === 0) {
    return { newState: shadow.state, opToSend: null };
  }

  switch (shadow.state) {
    case "synchronized": {
      shadow.confirmedText = shadow.text; // what the server has, until it confirms this op
      shadow.inFlightOp = diff;
      shadow.text = newText;
      shadow.state = "awaitingAck";
      setShadow(shadow);
      return { newState: "awaitingAck", opToSend: diff };
    }
    case "awaitingAck": {
      shadow.bufferedOp = composeOps([...(shadow.bufferedOp ?? []), ...diff]);
      shadow.text = newText;
      shadow.state = "awaitingAckWithBuffer";
      setShadow(shadow);
      return { newState: "awaitingAckWithBuffer", opToSend: null };
    }
    case "awaitingAckWithBuffer": {
      shadow.bufferedOp = composeOps([...(shadow.bufferedOp ?? []), ...diff]);
      shadow.text = newText;
      setShadow(shadow);
      return { newState: "awaitingAckWithBuffer", opToSend: null };
    }
  }
}

export function onAck(docId: string, newVersion: number): StateTransition {
  const shadow = getShadow(docId);
  if (!shadow) {
    logger.error("no shadow for doc on ack", { docId });
    return { newState: "synchronized", opToSend: null };
  }

  shadow.version = newVersion;
  // The server now has the in-flight op on top of what it had confirmed.
  if (shadow.inFlightOp && shadow.confirmedText !== undefined) {
    try {
      shadow.confirmedText = applyOp(shadow.confirmedText, shadow.inFlightOp);
    } catch {
      shadow.confirmedText = undefined;
    }
  }
  shadow.inFlightOp = null;

  switch (shadow.state) {
    case "awaitingAck": {
      shadow.confirmedText = undefined; // nothing unconfirmed left: same as text
      shadow.state = "synchronized";
      setShadow(shadow);
      return { newState: "synchronized", opToSend: null };
    }
    case "awaitingAckWithBuffer": {
      const buffered = shadow.bufferedOp!;
      shadow.inFlightOp = buffered;
      shadow.bufferedOp = null;
      shadow.state = "awaitingAck";
      setShadow(shadow);
      return { newState: "awaitingAck", opToSend: buffered };
    }
    default: {
      logger.warn("ack received while synchronized", { docId });
      shadow.confirmedText = undefined;
      shadow.state = "synchronized";
      setShadow(shadow);
      return { newState: "synchronized", opToSend: null };
    }
  }
}

export function onRemoteOp(
  docId: string,
  op: ShareJsOp[],
  newVersion: number,
  localText: string,
  skipLocalDiff = false,
): { newShadowText: string; version: number } {
  const shadow = getShadow(docId);
  if (!shadow) {
    logger.error("no shadow for remote op", { docId });
    return { newShadowText: localText, version: newVersion };
  }

  let shadowText = shadow.text;
  // A remote op is relative to the server's state, which is the confirmed text.
  const confirmedBefore = shadow.confirmedText;

  try {
    if (shadow.inFlightOp && shadow.inFlightOp.length > 0) {
      // The server transforms concurrent ops as
      // `transform(incoming, existing, 'left')` — the INCOMING op (ours) wins
      // the same-position insert tiebreak. So our in-flight local op keeps its
      // position ('left'), while the remote op is shifted to apply after it
      // ('right'). Using the old symmetric tiebreak (both shift) produced a
      // different final ordering than the server, which made the blob hash we
      // send diverge → server rejects our op with "Invalid hash" + disconnect.
      const transformedLocal = transformOps(op, shadow.inFlightOp, "left");
      const transformedRemote = transformOps(shadow.inFlightOp, op, "right");
      shadowText = applyOp(shadowText, transformedRemote);
      shadow.inFlightOp = transformedLocal;
    } else {
      shadowText = applyOp(shadowText, op);
    }
  } catch (err) {
    logger.warn(`remote op failed to apply cleanly (mirror diverged): ${(err as Error).message}`);
    throw err;
  }

  shadow.text = shadowText;
  shadow.version = newVersion;
  if (confirmedBefore !== undefined) {
    try {
      shadow.confirmedText = applyOp(confirmedBefore, op);
    } catch {
      shadow.confirmedText = undefined;
    }
  }

  if (shadow.state === "awaitingAckWithBuffer" && shadow.bufferedOp) {
    shadow.bufferedOp = transformOps(op, shadow.bufferedOp, "left");
  }

  setShadow(shadow);

  if (!skipLocalDiff) {
    const localDiff = textToOps(shadowText, localText);
    if (localDiff.length > 0) {
      const result = onLocalEdit(docId, localText);
      if (result.opToSend) {
        logger.debug("re-triggering local edit after remote op", { docId });
      }
    }
  }

  return { newShadowText: shadowText, version: newVersion };
}

export function applyOpsToText(text: string, ops: ShareJsOp[]): string {
  let result = text;
  for (const op of ops) {
    if (op.i !== undefined) {
      result = result.slice(0, op.p) + op.i + result.slice(op.p);
    } else if (op.d !== undefined) {
      result = result.slice(0, op.p) + result.slice(op.p + op.d.length);
    }
  }
  return result;
}
