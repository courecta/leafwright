// Remote tree events (rename, move, delete) applied to the local folder must never
// lose or orphan files. Drives ProjectSync's tree logic on a temp dir, no network.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync, existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { ProjectSync } from "../../src/daemon/project_sync.js";
import { DocSyncEngine } from "../../src/sync_engine/doc_sync.js";
import { setShadow, clearShadows } from "../../src/sync_engine/shadow.js";

type Ent = { id: string; kind: "doc" | "file" | "folder"; name: string; path: string; parentId: string | null };

function setup() {
  clearShadows();
  const dir = mkdtempSync(join(tmpdir(), "olsync-tree-"));
  mkdirSync(join(dir, "sections"));
  writeFileSync(join(dir, "sections", "intro.tex"), "intro text");
  writeFileSync(join(dir, "sections", "method.tex"), "method text");
  writeFileSync(join(dir, "sections", "notes.md"), "untracked local notes");
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const ps = new ProjectSync({ server: "https://example.org", project_id: "p", watch_dir: dir, watch_globs: [], debounce_ms: 0 }) as any;
  const ents: Ent[] = [
    { id: "root", kind: "folder", name: "", path: "", parentId: null },
    { id: "f", kind: "folder", name: "sections", path: "sections", parentId: "root" },
    { id: "d1", kind: "doc", name: "intro.tex", path: "sections/intro.tex", parentId: "f" },
    { id: "d2", kind: "doc", name: "method.tex", path: "sections/method.tex", parentId: "f" },
  ];
  for (const e of ents) ps.mirror.set(e.id, e);
  for (const id of ["d1", "d2"]) {
    const e = ps.mirror.get(id);
    ps.engines.set(id, new DocSyncEngine(id, e.name, join(dir, e.path)));
    setShadow({ docId: id, path: e.name, text: readFileSync(join(dir, e.path), "utf-8"), version: 1,
                inFlightOp: null, bufferedOp: null, state: "synchronized" });
  }
  return { dir, ps };
}

test("a remote folder rename moves its children's paths and engines too", () => {
  const { dir, ps } = setup();
  ps.mirrorRename("f", "chapters");
  assert.equal(ps.mirror.get("d1").path, "chapters/intro.tex");
  assert.equal(ps.mirror.get("d2").path, "chapters/method.tex");
  assert.equal(ps.engines.get("d1").localPath, join(dir, "chapters", "intro.tex"));
  assert.ok(existsSync(join(dir, "chapters", "intro.tex")));
});

test("a remote folder move rebases the subtree", () => {
  const { dir, ps } = setup();
  ps.mirror.set("g", { id: "g", kind: "folder", name: "parts", path: "parts", parentId: "root" });
  mkdirSync(join(dir, "parts"));
  ps.mirrorMove("f", "g");
  assert.equal(ps.mirror.get("d2").path, "parts/sections/method.tex");
  assert.equal(ps.engines.get("d2").localPath, join(dir, "parts", "sections", "method.tex"));
});

test("the watcher's delete for an old path after a move does not delete remotely", async () => {
  const { dir, ps } = setup();
  ps.identity = { cookie: "c", csrf: "x", savedAt: 0 };
  const deleted: string[] = [];
  ps.deleteRemoteEntity = async (_k: string, id: string) => { deleted.push(id); };
  ps.mirrorRename("f", "chapters");
  ps.handleLocalFileRemoved(join(dir, "sections", "intro.tex")); // what polling reports
  await new Promise((r) => setTimeout(r, 1700));
  assert.deepEqual(deleted, []);
});

test("a remote delete keeps unsynced local edits and untracked files", () => {
  const { dir, ps } = setup();
  writeFileSync(join(dir, "sections", "method.tex"), "method text, edited locally and never synced");
  ps.mirrorRemove("f");
  assert.ok(!existsSync(join(dir, "sections", "intro.tex"))); // synced: deleted
  assert.equal(readFileSync(join(dir, "sections", "method.tex.unsynced"), "utf-8"),
    "method text, edited locally and never synced");
  assert.ok(existsSync(join(dir, "sections", "notes.md"))); // never tracked: untouched
  assert.equal(ps.mirror.size, 1); // only the root remains
  assert.equal(ps.engines.size, 0);
});

test("a fully synced folder is removed completely", () => {
  const { dir, ps } = setup();
  writeFileSync(join(dir, "sections", "notes.md"), "");
  ps.mirror.set("n", { id: "n", kind: "file", name: "notes.md", path: "sections/notes.md", parentId: "f" });
  ps.mirrorRemove("f");
  assert.ok(!existsSync(join(dir, "sections")));
});
