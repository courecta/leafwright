import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { readStatus, stateIcon, stateColor, statusAgeMs } from "../../src/tui/status.js";
import { buildTree, flatten } from "../../src/tui/tree.js";
import { LogTail } from "../../src/tui/logtail.js";

function tmpDir(): string {
  return mkdtempSync(join(tmpdir(), "leafwright-sync-tui-"));
}

test("stateIcon maps sync states", () => {
  assert.equal(stateIcon("synchronized"), "\u2713");
  assert.equal(stateIcon("awaitingAck"), "\u21bb");
  assert.equal(stateIcon("awaitingAckWithBuffer"), "\u21bb");
  assert.equal(stateIcon("whatever"), "\u00b7");
});

test("stateColor maps sync states", () => {
  assert.equal(stateColor("synchronized"), "32");
  assert.equal(stateColor("awaitingAck"), "33");
  assert.equal(stateColor("unknown"), "90");
});

test("readStatus returns null for missing/unparseable file", () => {
  const dir = tmpDir();
  mkdirSync(join(dir, ".leafwright-sync"), { recursive: true });
  assert.equal(readStatus(dir), null);
  writeFileSync(join(dir, ".leafwright-sync", "status.json"), "not json", "utf-8");
  assert.equal(readStatus(dir), null);
});

test("readStatus parses a valid snapshot", () => {
  const dir = tmpDir();
  mkdirSync(join(dir, ".leafwright-sync"), { recursive: true });
  writeFileSync(join(dir, ".leafwright-sync", "status.json"), JSON.stringify({
    pid: 1234,
    project: "abc",
    docs: [{ name: "main.tex", localPath: join(dir, "main.tex"), state: "synchronized", version: 7 }],
    updatedAt: 1700000000000,
  }), "utf-8");
  const s = readStatus(dir);
  assert.ok(s);
  assert.equal(s.pid, 1234);
  assert.equal(s.docs[0].state, "synchronized");
  assert.equal(s.docs[0].version, 7);
  assert.equal(statusAgeMs(s), Date.now() - 1700000000000);
});

test("buildTree skips .leafwright-sync and marks doc states + conflicts", () => {
  const dir = tmpDir();
  mkdirSync(join(dir, ".leafwright-sync"), { recursive: true });
  mkdirSync(join(dir, "figures"), { recursive: true });
  writeFileSync(join(dir, ".leafwright-sync", "status.json"), "{}", "utf-8");
  writeFileSync(join(dir, "main.tex"), "hi", "utf-8");
  writeFileSync(join(dir, "main.tex.remote"), "conflict copy", "utf-8");
  writeFileSync(join(dir, "figures", "plot.png"), "bin", "utf-8");
  writeFileSync(join(dir, "notes.txt"), "not a doc", "utf-8");

  const docs = [
    { name: "main.tex", localPath: join(dir, "main.tex"), state: "synchronized", version: 3 },
    { name: "notes.txt", localPath: join(dir, "notes.txt"), state: "awaitingAck", version: 1 },
  ];

  const tree = buildTree(dir, docs);
  assert.equal(tree.length, 3); // figures, main.tex, notes.txt; .leafwright-sync + .remote excluded

  const folder = tree.find((n) => n.kind === "folder");
  assert.ok(folder);
  assert.equal(folder.name, "figures");
  assert.equal(folder.children.length, 1);
  assert.equal(folder.children[0].name, "plot.png");
  assert.equal(folder.children[0].kind, "file"); // binary

  const main = tree.find((n) => n.name === "main.tex");
  assert.ok(main);
  assert.equal(main.state, "synchronized");
  assert.equal(main.conflicted, true); // .remote sidecar present
  assert.equal(main.kind, "doc");

  const notes = tree.find((n) => n.name === "notes.txt");
  assert.ok(notes);
  assert.equal(notes.state, "awaitingAck");
});

test("flatten produces pre-order with open folders only", () => {
  const dir = tmpDir();
  mkdirSync(join(dir, "a"), { recursive: true });
  mkdirSync(join(dir, "a", "b"), { recursive: true });
  writeFileSync(join(dir, "a", "b", "x.tex"), "", "utf-8");
  writeFileSync(join(dir, "a", "y.tex"), "", "utf-8");
  writeFileSync(join(dir, "z.tex"), "", "utf-8");

  const tree = buildTree(dir, []);
  // closed: only top level visible
  const closed = flatten(tree, new Set());
  assert.equal(closed.length, 2); // a, z.tex
  // open a: shows a, its children
  const openA = flatten(tree, new Set(["a"]));
  assert.equal(openA.length, 4); // a, b, y.tex, z.tex (b closed)
  // open a + a/b
  const openBoth = flatten(tree, new Set(["a", "a/b"]));
  assert.equal(openBoth.length, 5);
  const depths = openBoth.map((f) => f.depth);
  assert.deepEqual(depths, [0, 1, 2, 1, 0]);
});

test("LogTail reads incremental lines and keeps capacity", async () => {
  const dir = tmpDir();
  mkdirSync(join(dir, ".leafwright-sync"), { recursive: true });
  const log = join(dir, ".leafwright-sync", "daemon.log");
  writeFileSync(log, "line1\n", "utf-8");

  const tail = new LogTail(dir, 3);
  let added = tail.poll();
  assert.deepEqual(added, ["line1"]);

  // Append more lines.
  const fs = await import("node:fs");
  fs.appendFileSync(log, "line2\nline3\nline4\n", "utf-8");
  added = tail.poll();
  assert.deepEqual(added, ["line2", "line3", "line4"]);

  // Capacity is bounded (capacity 3).
  assert.deepEqual(tail.snapshot(), ["line2", "line3", "line4"]);

  // A partial line (no trailing newline) is held back until completed.
  fs.appendFileSync(log, "partial", "utf-8");
  added = tail.poll();
  assert.deepEqual(added, []);
  fs.appendFileSync(log, "done\n", "utf-8");
  added = tail.poll();
  assert.deepEqual(added, ["partialdone"]);

  tail.destroy();
});

test("LogTail handles rotation (file replaced)", async () => {
  const dir = tmpDir();
  mkdirSync(join(dir, ".leafwright-sync"), { recursive: true });
  const log = join(dir, ".leafwright-sync", "daemon.log");
  const fs = await import("node:fs");
  fs.writeFileSync(log, "old-a\nold-b\n", "utf-8");

  const tail = new LogTail(dir);
  tail.poll();
  assert.equal(tail.snapshot().length, 2);

  // Rotation: replace with a shorter file.
  fs.writeFileSync(log, "new-only\n", "utf-8");
  const added = tail.poll();
  assert.deepEqual(added, ["new-only"]);
  assert.deepEqual(tail.snapshot(), ["old-a", "old-b", "new-only"]);

  tail.destroy();
});
