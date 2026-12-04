// A local edit whose send failed or timed out must never be lost on resync.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mergeUnconfirmed } from "../../src/reconciliation/startup.js";
import { onLocalEdit, onAck, onRemoteOp, confirmedOf } from "../../src/sync_engine/state_machine.js";
import { setShadow, getShadow, clearShadows } from "../../src/sync_engine/shadow.js";

const O = "alpha\nbeta\ngamma\ndelta\n"; // what the server confirmed
const X = "alpha\nbeta EDITED\ngamma\ndelta\n"; // the user's save, maybe not on the server
const OTHER = "alpha\nbeta\ngamma\ndelta\nepsilon\n"; // O plus a collaborator's line
const X_OTHER = "alpha\nbeta EDITED\ngamma\ndelta\nepsilon\n"; // both

test("the edit never arrived: merged and pushed again, not overwritten", () => {
  assert.deepEqual(mergeUnconfirmed(O, X, O), { text: X, push: true });
});

test("the edit arrived: nothing to do", () => {
  assert.deepEqual(mergeUnconfirmed(O, X, X), { text: X, push: false });
});

test("the edit never arrived and a collaborator edited: both kept, local part pushed", () => {
  assert.deepEqual(mergeUnconfirmed(O, X, OTHER), { text: X_OTHER, push: true });
});

test("the edit arrived and a collaborator edited: server taken, edit not duplicated", () => {
  assert.deepEqual(mergeUnconfirmed(O, X, X_OTHER), { text: X_OTHER, push: false });
});

test("no local edit: plain pull", () => {
  assert.deepEqual(mergeUnconfirmed(O, O, OTHER), { text: OTHER, push: false });
});

test("the collaborator rewrote the region the user edited: a genuine conflict", () => {
  assert.equal(mergeUnconfirmed(O, X, "alpha\nB\nG\ndelta\n"), null);
});

function shadow(text: string, version = 10) {
  return { docId: "d", path: "/d.tex", text, version, inFlightOp: null, bufferedOp: null, state: "synchronized" as const };
}

test("confirmedText: holds the server's text while an edit is in flight", () => {
  clearShadows();
  setShadow(shadow(O));
  onLocalEdit("d", X);
  const s = getShadow("d")!;
  assert.equal(s.text, X);
  assert.equal(confirmedOf(s), O); // the old code's merge base was X: the bug
  onAck("d", 11);
  assert.equal(getShadow("d")!.confirmedText, undefined);
  assert.equal(confirmedOf(getShadow("d")!), X);
});

test("confirmedText: follows remote ops, and the in-flight op on ack", () => {
  clearShadows();
  setShadow(shadow("hello world"));
  onLocalEdit("d", "hello there world"); // in flight: insert "there " at 6
  onRemoteOp("d", [{ p: 0, i: ">> " }], 11, "hello there world", true); // a collaborator's prefix
  const s = getShadow("d")!;
  assert.equal(confirmedOf(s), ">> hello world");
  assert.equal(s.text, ">> hello there world");
  onLocalEdit("d", ">> hello there world!"); // buffered behind the in-flight op
  onAck("d", 12);
  // The server has the in-flight op now, not the buffered "!".
  assert.equal(confirmedOf(getShadow("d")!), ">> hello there world");
});
