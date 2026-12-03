// OT transform for Overleaf's absolute-position op format.
//
// Overleaf uses ShareJS-lineage text OT with ops like:
//   { p: 5, i: "hello" }  — insert "hello" at position 5
//   { p: 3, d: "abc" }    — delete "abc" starting at position 3
//
// This module implements transform() which adjusts ops so they can be applied
// in different orders while producing the same final document.
//
// Reference: ShareJS text OT transform (same algorithm Overleaf's server uses).
// DOC.md §9 transition 6 requires: "transform against whatever local op(s) are
// outstanding before applying to shadow."

import type { ShareJsOp } from "../diff/diff_to_op.js";

export interface TransformedPair {
  op1: ShareJsOp | null;
  op2: ShareJsOp | null;
}

export function transformOpAgainst(op: ShareJsOp, against: ShareJsOp, side: TransformSide = "right"): ShareJsOp | null {
  if (op.i !== undefined) {
    return transformInsertAgainst(op as { p: number; i: string }, against, side);
  }
  if (op.d !== undefined) {
    return transformDeleteAgainst(op as { p: number; d: string }, against);
  }
  return op;
}

function transformInsertAgainst(
  op: { p: number; i: string },
  against: ShareJsOp,
  side: TransformSide = "right",
): ShareJsOp | null {
  if (op.i === "") return null;

  if (against.i !== undefined) {
    if (op.p > against.p) {
      return { p: op.p + against.i.length, i: op.i };
    }
    if (op.p === against.p) {
      // Two concurrent inserts at the same position. The `side` picks who keeps
      // the position (matches ShareJS/ot-text: `transform(op, otherOp, side)`,
      // where 'left' keeps op's insert first). The server applies concurrent
      // ops as `transform(incoming, existing, 'left')` — the INCOMING op wins.
      if (side === "left") {
        return { p: op.p, i: op.i };
      }
      return { p: op.p + against.i.length, i: op.i };
    }
    return { p: op.p, i: op.i };
  }

  if (against.d !== undefined) {
    const againstEnd = against.p + against.d.length;
    if (op.p >= againstEnd) {
      return { p: op.p - against.d.length, i: op.i };
    }
    if (op.p > against.p) {
      return { p: against.p, i: op.i };
    }
    return { p: op.p, i: op.i };
  }

  return { p: op.p, i: op.i };
}

function transformDeleteAgainst(
  op: { p: number; d: string },
  against: ShareJsOp,
): ShareJsOp | null {
  if (op.d === "") return null;

  if (against.i !== undefined) {
    if (op.p >= against.p) {
      return { p: op.p + against.i.length, d: op.d };
    }
    return { p: op.p, d: op.d };
  }

  if (against.d !== undefined) {
    const opEnd = op.p + op.d.length;
    const againstEnd = against.p + against.d.length;

    if (op.p >= againstEnd) {
      return { p: op.p - against.d.length, d: op.d };
    }

    if (opEnd <= against.p) {
      return { p: op.p, d: op.d };
    }

    const overlapStart = Math.max(op.p, against.p);
    const overlapEnd = Math.min(opEnd, againstEnd);
    const overlapLen = Math.max(0, overlapEnd - overlapStart);

    if (overlapLen <= 0) {
      return { p: op.p, d: op.d };
    }

    if (overlapLen >= op.d.length) {
      return null;
    }

    if (op.p < against.p) {
      const keepLen = against.p - op.p;
      return { p: op.p, d: op.d.slice(0, keepLen) };
    } else {
      const skipChars = againstEnd - op.p;
      const remaining = op.d.slice(skipChars);
      if (remaining.length === 0) return null;
      return { p: against.p, d: remaining };
    }
  }

  return { p: op.p, d: op.d };
}

export type TransformSide = "left" | "right";

export function transformOps(remote: ShareJsOp[], local: ShareJsOp[], side: TransformSide = "right"): ShareJsOp[] {
  let result = [...local];
  for (const remoteOp of remote) {
    result = result
      .map((localOp) => transformOpAgainst(localOp, remoteOp, side))
      .filter((op): op is ShareJsOp => op !== null && (op.i === undefined || op.i !== "") && (op.d === undefined || op.d !== ""));
  }
  return result;
}

export function composeOps(ops: ShareJsOp[]): ShareJsOp[] {
  const composed: ShareJsOp[] = [];
  for (const op of ops) {
    if (op.i !== undefined && op.i === "") continue;
    if (op.d !== undefined && op.d === "") continue;

    const last = composed[composed.length - 1];
    if (last && last.i !== undefined && op.i !== undefined && last.p <= op.p && op.p <= last.p + last.i.length) {
      composed[composed.length - 1] = {
        p: last.p,
        i: last.i.slice(0, op.p - last.p) + op.i + last.i.slice(op.p - last.p),
      };
    } else if (last && last.d !== undefined && op.d !== undefined && op.p === last.p) {
      composed[composed.length - 1] = { p: last.p, d: last.d + op.d };
    } else {
      composed.push({ ...op });
    }
  }
  return composed;
}

/**
 * Apply an op to text, validating that every delete matches the text at its
 * position. Throws if a delete does not match — this is how we detect that the
 * local mirror has diverged from the server (mirrors the server's
 * `DeleteMismatchError`). Positions are relative to the text produced by all
 * previous components (sequential application).
 */
export function applyOp(text: string, op: ShareJsOp[]): string {
  let result = text;
  for (const comp of op) {
    const pos = comp.p;
    if (pos < 0 || pos > result.length) {
      throw new Error(`op position ${pos} out of range for length ${result.length}`);
    }
    if (comp.i !== undefined) {
      result = result.slice(0, pos) + comp.i + result.slice(pos);
    } else if (comp.d !== undefined) {
      const actual = result.slice(pos, pos + comp.d.length);
      if (actual !== comp.d) {
        throw new Error(
          `delete mismatch at ${pos}: expected ${JSON.stringify(comp.d)} but found ${JSON.stringify(actual)}`,
        );
      }
      result = result.slice(0, pos) + result.slice(pos + comp.d.length);
    }
  }
  return result;
}

/**
 * Overleaf surfaces each UTF-8 byte of a string as a separate Latin-1 code
 * unit on the wire. Mapping those back to bytes and decoding UTF-8 recovers
 * the real text. This applies ONLY to joinDoc doc lines (the server packs
 * them via `encodeForWebsockets`). Op text in `otUpdateApplied` broadcasts is
 * RAW Unicode and must NOT be decoded — decoding it truncates non-ASCII
 * characters (e.g. ☕ U+2615 -> 0x15).
 */
export function decodeWireText(wire: string): string {
  return Buffer.from(wire, "latin1").toString("utf8");
}
