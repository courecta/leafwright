// Ported from overleaf-mcp (AGPL-3.0-or-later)

import DiffMatchPatch from "diff-match-patch";

export interface ShareJsOp {
  p: number;
  i?: string;
  d?: string;
}

const dmp = new DiffMatchPatch.diff_match_patch();

const DIFF_DELETE = -1;
const DIFF_EQUAL = 0;
const DIFF_INSERT = 1;

export function textToOps(oldText: string, newText: string): ShareJsOp[] {
  if (oldText === newText) return [];
  const diffs = dmp.diff_main(oldText, newText);
  dmp.diff_cleanupSemantic(diffs);
  const ops: ShareJsOp[] = [];
  let pos = 0;
  for (const [kind, text] of diffs) {
    if (kind === DIFF_EQUAL) {
      pos += text.length;
    } else if (kind === DIFF_INSERT) {
      ops.push({ p: pos, i: text });
      pos += text.length;
    } else if (kind === DIFF_DELETE) {
      ops.push({ p: pos, d: text });
    }
  }
  return ops;
}

export function opsToText(text: string, ops: ShareJsOp[]): string {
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
