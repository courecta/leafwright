import { test } from "node:test";
import assert from "node:assert/strict";
import { textToOps, opsToText } from "../../src/diff/diff_to_op.js";

test("textToOps returns empty for identical text", () => {
  assert.deepEqual(textToOps("hello", "hello"), []);
});

test("textToOps computes insert", () => {
  const ops = textToOps("helo", "hello");
  assert.equal(ops.length, 1);
  assert.equal(ops[0].p, 3);
  assert.equal(ops[0].i, "l");
});

test("textToOps computes delete", () => {
  const ops = textToOps("hello", "helo");
  assert.equal(ops.length, 1);
  assert.equal(ops[0].p, 3);
  assert.equal(ops[0].d, "l");
});

test("opsToText applies insert", () => {
  const result = opsToText("helo", [{ p: 3, i: "l" }]);
  assert.equal(result, "hello");
});

test("opsToText applies delete", () => {
  const result = opsToText("hello", [{ p: 3, d: "l" }]);
  assert.equal(result, "helo");
});

test("round-trip: text -> ops -> text", () => {
  const original = "The quick brown fox";
  const modified = "The slow brown fox jumped";
  const ops = textToOps(original, modified);
  assert.equal(opsToText(original, ops), modified);
});
