import { test } from "node:test";
import assert from "node:assert/strict";
import { transformOpAgainst, transformOps, composeOps } from "../../src/ot/transform.js";
import { applyOpsToText } from "../../src/sync_engine/state_machine.js";
import type { ShareJsOp } from "../../src/diff/diff_to_op.js";

test("insert against insert: later position shifts by insert length", () => {
  const result = transformOpAgainst({ p: 5, i: "X" }, { p: 2, i: "YZ" });
  assert.deepEqual(result, { p: 7, i: "X" });
});

test("insert against insert: earlier position stays", () => {
  const result = transformOpAgainst({ p: 1, i: "X" }, { p: 5, i: "Y" });
  assert.deepEqual(result, { p: 1, i: "X" });
});

test("insert against delete: after delete range shifts back", () => {
  const result = transformOpAgainst({ p: 10, i: "X" }, { p: 3, d: "abc" });
  assert.deepEqual(result, { p: 7, i: "X" });
});

test("insert against delete: before delete range stays", () => {
  const result = transformOpAgainst({ p: 1, i: "X" }, { p: 5, d: "abc" });
  assert.deepEqual(result, { p: 1, i: "X" });
});

test("insert against delete: inside deleted region moves to start", () => {
  const result = transformOpAgainst({ p: 6, i: "X" }, { p: 5, d: "abc" });
  assert.deepEqual(result, { p: 5, i: "X" });
});

test("delete against insert: after insert shifts forward", () => {
  const result = transformOpAgainst({ p: 5, d: "abc" }, { p: 2, i: "XY" });
  assert.deepEqual(result, { p: 7, d: "abc" });
});

test("delete against insert: before insert stays", () => {
  const result = transformOpAgainst({ p: 1, d: "abc" }, { p: 5, i: "XY" });
  assert.deepEqual(result, { p: 1, d: "abc" });
});

test("delete against delete: no overlap, after", () => {
  const result = transformOpAgainst({ p: 10, d: "xy" }, { p: 3, d: "abc" });
  assert.deepEqual(result, { p: 7, d: "xy" });
});

test("delete against delete: no overlap, before", () => {
  const result = transformOpAgainst({ p: 1, d: "ab" }, { p: 5, d: "xyz" });
  assert.deepEqual(result, { p: 1, d: "ab" });
});

test("delete against delete: full overlap becomes null", () => {
  const result = transformOpAgainst({ p: 5, d: "abc" }, { p: 5, d: "abc" });
  assert.equal(result, null);
});

test("delete against delete: partial overlap, prefix remains", () => {
  // op deletes "cde" at pos 3, against deletes "efg" at pos 5
  // overlap is "e" at pos 5; op should keep "cd" at pos 3
  const result = transformOpAgainst({ p: 3, d: "cde" }, { p: 5, d: "efg" });
  assert.deepEqual(result, { p: 3, d: "cd" });
});

test("delete against delete: partial overlap, suffix remains", () => {
  // op deletes "efg" at pos 5, against deletes "cde" at pos 3
  // overlap is "e" at pos 5; op should keep "fg" at pos 3 (after against shifts)
  const result = transformOpAgainst({ p: 5, d: "efg" }, { p: 3, d: "cde" });
  assert.deepEqual(result, { p: 3, d: "fg" });
});

test("transformOps: filters nulls and empty ops", () => {
  const local: ShareJsOp[] = [{ p: 5, d: "abc" }];
  const remote: ShareJsOp[] = [{ p: 5, d: "abc" }];
  const result = transformOps(remote, local);
  assert.deepEqual(result, []);
});

test("composeOps: merges adjacent inserts", () => {
  const result = composeOps([{ p: 5, i: "ab" }, { p: 7, i: "cd" }]);
  assert.deepEqual(result, [{ p: 5, i: "abcd" }]);
});

test("composeOps: merges consecutive deletes at same position", () => {
  const result = composeOps([{ p: 5, d: "ab" }, { p: 5, d: "cd" }]);
  assert.deepEqual(result, [{ p: 5, d: "abcd" }]);
});

test("composeOps: keeps separate ops apart", () => {
  const result = composeOps([{ p: 1, i: "a" }, { p: 5, i: "b" }]);
  assert.deepEqual(result, [{ p: 1, i: "a" }, { p: 5, i: "b" }]);
});

test("composeOps: skips empty ops", () => {
  const result = composeOps([{ p: 5, i: "" }, { p: 3, d: "" }, { p: 1, i: "x" }]);
  assert.deepEqual(result, [{ p: 1, i: "x" }]);
});

test("convergence: transform preserves final document", () => {
  const doc = "hello world";
  const op1: ShareJsOp[] = [{ p: 5, d: " " }, { p: 5, i: "_" }];
  const op2: ShareJsOp[] = [{ p: 0, i: ">> " }];

  const transformed1 = transformOps(op2, op1);
  const transformed2 = transformOps(op1, op2);

  const path1 = applyOpsToText(applyOpsToText(doc, op1), transformed2);
  const path2 = applyOpsToText(applyOpsToText(doc, op2), transformed1);

  assert.equal(path1, path2);
  assert.equal(path1, ">> hello_world");
});
