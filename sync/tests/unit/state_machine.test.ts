import { test } from "node:test";
import assert from "node:assert/strict";
import { onLocalEdit, onAck, onRemoteOp, applyOpsToText } from "../../src/sync_engine/state_machine.js";
import { setShadow, getShadow, clearShadows } from "../../src/sync_engine/shadow.js";
import type { ShadowDoc } from "../../src/sync_engine/types.js";

function makeShadow(docId: string, text: string, version: number): ShadowDoc {
  return { docId, path: `/${docId}.tex`, text, version, inFlightOp: null, bufferedOp: null, state: "synchronized" };
}

test("onLocalEdit: synchronized -> awaitingAck, updates shadow text", () => {
  clearShadows();
  setShadow(makeShadow("doc1", "hello", 10));
  const result = onLocalEdit("doc1", "hallo");
  assert.equal(result.newState, "awaitingAck");
  assert.ok(result.opToSend);
  const shadow = getShadow("doc1")!;
  assert.equal(shadow.state, "awaitingAck");
  assert.equal(shadow.text, "hallo");
});

test("onLocalEdit: awaitingAck -> awaitingAckWithBuffer", () => {
  clearShadows();
  setShadow({ ...makeShadow("doc1", "hello", 10), state: "awaitingAck", inFlightOp: [{ p: 1, d: "e" }] });
  const result = onLocalEdit("doc1", "hallo world");
  assert.equal(result.newState, "awaitingAckWithBuffer");
  assert.equal(result.opToSend, null);
  const shadow = getShadow("doc1")!;
  assert.equal(shadow.text, "hallo world");
});

test("onLocalEdit: no diff returns same state", () => {
  clearShadows();
  setShadow(makeShadow("doc1", "hello", 10));
  const result = onLocalEdit("doc1", "hello");
  assert.equal(result.newState, "synchronized");
  assert.equal(result.opToSend, null);
});

test("onAck: awaitingAck -> synchronized", () => {
  clearShadows();
  setShadow({ ...makeShadow("doc1", "hallo", 10), state: "awaitingAck", inFlightOp: [{ p: 1, d: "e" }, { p: 1, i: "a" }] });
  const result = onAck("doc1", 11);
  assert.equal(result.newState, "synchronized");
  const shadow = getShadow("doc1")!;
  assert.equal(shadow.version, 11);
  assert.equal(shadow.inFlightOp, null);
});

test("onAck: awaitingAckWithBuffer sends buffered op", () => {
  clearShadows();
  setShadow({
    ...makeShadow("doc1", "hello!", 10),
    state: "awaitingAckWithBuffer",
    inFlightOp: [{ p: 1, d: "e" }, { p: 1, i: "a" }],
    bufferedOp: [{ p: 5, i: "!" }],
  });
  const result = onAck("doc1", 11);
  assert.equal(result.newState, "awaitingAck");
  assert.ok(result.opToSend);
  assert.equal(result.opToSend.length, 1);
  assert.equal(result.opToSend[0].i, "!");
});

test("applyOpsToText: insert", () => {
  assert.equal(applyOpsToText("hello", [{ p: 5, i: " world" }]), "hello world");
});

test("applyOpsToText: delete", () => {
  assert.equal(applyOpsToText("hello world", [{ p: 5, d: " world" }]), "hello");
});

test("applyOpsToText: multiple ops applied sequentially", () => {
  const ops = [{ p: 0, d: "hello " }, { p: 0, i: "goodbye " }];
  assert.equal(applyOpsToText("hello world", ops), "goodbye world");
});

test("onRemoteOp: updates shadow text and version", () => {
  clearShadows();
  setShadow(makeShadow("doc1", "hello world", 10));
  const result = onRemoteOp("doc1", [{ p: 5, d: " world" }], 11, "hello world");
  assert.equal(result.version, 11);
  assert.equal(result.newShadowText, "hello");
});

test("onRemoteOp: transforms in-flight op against remote (incoming op wins tiebreak)", () => {
  clearShadows();
  setShadow({
    ...makeShadow("doc1", ">> hello world", 10),
    state: "awaitingAck",
    inFlightOp: [{ p: 0, i: ">> " }],
  });
  // Remote op inserts "!! " at position 0.
  // Verified against overleaf.com + ot-text (ShareJS): the server transforms
  // the incoming op as `transform(incoming, existing, 'left')` — the INCOMING
  // op (ours, still in flight) KEEPS the position; the remote shifts past it.
  // So our in-flight ">> " stays at 0, and the shadow text = ">> ! hello world".
  const result = onRemoteOp("doc1", [{ p: 0, i: "!! " }], 11, ">> hello world");
  const shadow = getShadow("doc1")!;
  assert.equal(shadow.inFlightOp![0].p, 0);
  assert.equal(shadow.inFlightOp![0].i, ">> ");
  assert.equal(result.newShadowText, ">> !! hello world");
});
