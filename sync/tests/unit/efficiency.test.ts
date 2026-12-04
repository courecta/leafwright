// The path index, the polling decision, and the native watcher.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { ProjectTree, type MirrorEntity } from "../../src/daemon/project_tree.js";
import { FileWatcher, shouldPoll } from "../../src/watcher/watcher.js";

const ent = (id: string, kind: MirrorEntity["kind"], path: string, parentId: string | null = null): MirrorEntity =>
  ({ id, kind, name: path.split("/").pop() ?? "", path, parentId });

test("ProjectTree finds entities by path and keeps the index through renames", () => {
  const t = new ProjectTree();
  t.set("f", ent("f", "folder", "sec")).set("a", ent("a", "doc", "sec/a.tex", "f")).set("b", ent("b", "doc", "b.tex"));
  assert.equal(t.atPath("sec/a.tex")?.id, "a");
  assert.equal(t.atPath("sec")?.kind, "folder");
  assert.equal(t.atPath("nope"), undefined);
  const moved = t.rebase("sec", "chapters");
  assert.deepEqual(moved.map((e) => e.id).sort(), ["a", "f"]);
  assert.equal(t.atPath("sec/a.tex"), undefined);
  assert.equal(t.atPath("chapters/a.tex")?.id, "a");
  assert.deepEqual(t.under("chapters").map((e) => e.id).sort(), ["a", "f"]);
  t.delete("a");
  assert.equal(t.atPath("chapters/a.tex"), undefined);
  t.set("b", ent("b", "doc", "renamed.tex")); // re-set with a new path drops the old key
  assert.equal(t.atPath("b.tex"), undefined);
  assert.equal(t.atPath("renamed.tex")?.id, "b");
  assert.equal([...t].length, 2);
});

test("path lookups stay fast on a large project", () => {
  const t = new ProjectTree();
  for (let i = 0; i < 20_000; i++) t.set(`d${i}`, ent(`d${i}`, "doc", `dir${i % 100}/f${i}.tex`));
  const start = performance.now();
  for (let i = 0; i < 20_000; i++) assert.ok(t.atPath(`dir${i % 100}/f${i}.tex`));
  // 20k lookups; a linear scan each would be 4e8 comparisons (seconds).
  assert.ok(performance.now() - start < 200, `took ${performance.now() - start}ms`);
});

test("native events by default; polling on request or on a WSL Windows drive", () => {
  assert.equal(shouldPoll("/home/me/paper", {}, false), false);
  assert.equal(shouldPoll("/home/me/paper", { OL_POLL: "1" }, false), true);
  assert.equal(shouldPoll("/mnt/c/Users/me/paper", {}, true), true);
  assert.equal(shouldPoll("/mnt/c/Users/me/paper", { OL_POLL: "0" }, true), false);
  assert.equal(shouldPoll("/home/me/paper", {}, true), false); // WSL, but a Linux path
});

test("the native watcher reports a save once, debounced, without reading it", async () => {
  const dir = mkdtempSync(join(tmpdir(), "lwsync-watch-"));
  const file = join(dir, "main.tex");
  writeFileSync(file, "a");
  const seen: string[] = [];
  const w = new FileWatcher();
  w.start({ dir, patterns: ["**/*.tex"], debounceMs: 100, usePolling: false, onChange: (p) => seen.push(p) });
  await new Promise((r) => setTimeout(r, 300)); // let the watcher attach
  for (const text of ["b", "bc", "bcd"]) writeFileSync(file, text); // a burst of saves
  await new Promise((r) => setTimeout(r, 700));
  w.stop();
  assert.deepEqual(seen, [file]);
});
