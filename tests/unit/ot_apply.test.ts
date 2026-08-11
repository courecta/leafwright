import { test } from "node:test";
import assert from "node:assert/strict";
import { applyOp, decodeWireText } from "../../src/ot/transform.js";
import type { ShareJsOp } from "../../src/diff/diff_to_op.js";

test("applyOp: applies insert", () => {
  assert.equal(applyOp("hello", [{ p: 5, i: " world" }]), "hello world");
});

test("applyOp: applies delete", () => {
  assert.equal(applyOp("hello world", [{ p: 5, d: " world" }]), "hello");
});

test("applyOp: sequential ops", () => {
  const op: ShareJsOp[] = [{ p: 0, d: "hello " }, { p: 0, i: "goodbye " }];
  assert.equal(applyOp("hello world", op), "goodbye world");
});

test("applyOp: throws on delete mismatch", () => {
  assert.throws(() => applyOp("hello world", [{ p: 5, d: "world" }]), /delete mismatch/);
});

test("applyOp: throws on out-of-range position", () => {
  assert.throws(() => applyOp("hi", [{ p: 10, i: "x" }]), /out of range/);
});

test("decodeWireText: decodes Latin-1-packed UTF-8", () => {
  const packed = Buffer.from("caf\u00e9", "utf8").toString("latin1");
  assert.equal(decodeWireText(packed), "caf\u00e9");
});

// Op text in otUpdateApplied broadcasts is RAW Unicode (not packed), so
// applyOp must preserve it verbatim — decoding as Latin-1 would corrupt it.
test("applyOp: preserves raw unicode insert (emoji not packed)", () => {
  const text = "accented text test)\ncoffee cup emoji\n";
  const op: ShareJsOp[] = [{ p: 33, i: "\u2615" }];
  const result = applyOp(text, op);
  assert.ok(result.includes("\u2615"));
  assert.ok(!result.includes("\u0015"), "must not corrupt to 0x15");
});

test("applyOp: round-trip with unicode", () => {
  const text = "hello caf\u00e9";
  const op: ShareJsOp[] = [{ p: 6, i: "beautiful " }];
  assert.equal(applyOp(text, op), "hello beautiful caf\u00e9");
});
