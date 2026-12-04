// Remote tree events (rename, move, delete) applied to the local folder must never
// lose or orphan files. Drives RemoteTree and LocalChanges on a temp dir, no network.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync, existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { SyncContext } from "../../src/daemon/context.js";
import { RemoteTree } from "../../src/daemon/remote_tree.js";
import { LocalChanges } from "../../src/daemon/local_changes.js";
import type { MirrorEntity } from "../../src/daemon/project_tree.js";
import { DocSyncEngine } from "../../src/sync_engine/doc_sync.js";
import { setShadow, clearShadows } from "../../src/sync_engine/shadow.js";

type Ent = MirrorEntity;

function setup() {
  clearShadows();
  const dir = mkdtempSync(join(tmpdir(), "lwsync-tree-"));
  mkdirSync(join(dir, "sections"));
  writeFileSync(join(dir, "sections", "intro.tex"), "intro text");
  writeFileSync(join(dir, "sections", "method.tex"), "method text");
  writeFileSync(join(dir, "sections", "notes.md"), "untracked local notes");
  const ctx = new SyncContext({ server: "https://example.org", project_id: "p", watch_dir: dir, watch_globs: [], debounce_ms: 0 });
  const remote = new RemoteTree(ctx);
  const local = new LocalChanges(ctx);
  const ents: Ent[] = [
    { id: "root", kind: "folder", name: "", path: "", parentId: null },
    { id: "f", kind: "folder", name: "sections", path: "sections", parentId: "root" },
    { id: "d1", kind: "doc", name: "intro.tex", path: "sections/intro.tex", parentId: "f" },
    { id: "d2", kind: "doc", name: "method.tex", path: "sections/method.tex", parentId: "f" },
  ];
  for (const e of ents) ctx.mirror.set(e.id, e);
  for (const id of ["d1", "d2"]) {
    const e = ctx.mirror.get(id)!;
    ctx.engines.set(id, new DocSyncEngine(id, e.name, join(dir, e.path)));
    setShadow({ docId: id, path: e.name, text: readFileSync(join(dir, e.path), "utf-8"), version: 1,
                inFlightOp: null, bufferedOp: null, state: "synchronized" });
  }
  return { dir, ctx, remote, local };
}

test("a remote folder rename moves its children's paths and engines too", () => {
  const { dir, ctx, remote, local } = setup();
  remote.rename("f", "chapters");
  assert.equal(ctx.mirror.get("d1")!.path, "chapters/intro.tex");
  assert.equal(ctx.mirror.get("d2")!.path, "chapters/method.tex");
  assert.equal(ctx.engines.get("d1")!.localPath, join(dir, "chapters", "intro.tex"));
  assert.ok(existsSync(join(dir, "chapters", "intro.tex")));
});

test("a remote folder move rebases the subtree", () => {
  const { dir, ctx, remote, local } = setup();
  ctx.mirror.set("g", { id: "g", kind: "folder", name: "parts", path: "parts", parentId: "root" });
  mkdirSync(join(dir, "parts"));
  remote.move("f", "g");
  assert.equal(ctx.mirror.get("d2")!.path, "parts/sections/method.tex");
  assert.equal(ctx.engines.get("d2")!.localPath, join(dir, "parts", "sections", "method.tex"));
});

test("the watcher's delete for an old path after a move does not delete remotely", async () => {
  const { dir, ctx, remote, local } = setup();
  ctx.identity = { cookie: "c", csrf: "x", savedAt: 0 };
  const deleted: string[] = [];
  local.deleteRemote = async (_k: string, id: string) => { deleted.push(id); };
  remote.rename("f", "chapters");
  local.onUnlink(join(dir, "sections", "intro.tex")); // what the watcher reports
  await new Promise((r) => setTimeout(r, 1700));
  assert.deepEqual(deleted, []);
});

test("a remote delete keeps unsynced local edits and untracked files", () => {
  const { dir, ctx, remote, local } = setup();
  writeFileSync(join(dir, "sections", "method.tex"), "method text, edited locally and never synced");
  remote.remove("f");
  assert.ok(!existsSync(join(dir, "sections", "intro.tex"))); // synced: deleted
  assert.equal(readFileSync(join(dir, "sections", "method.tex.unsynced"), "utf-8"),
    "method text, edited locally and never synced");
  assert.ok(existsSync(join(dir, "sections", "notes.md"))); // never tracked: untouched
  assert.equal(ctx.mirror.size, 1); // only the root remains
  assert.equal(ctx.engines.size, 0);
});

test("a fully synced folder is removed completely", () => {
  const { dir, ctx, remote, local } = setup();
  writeFileSync(join(dir, "sections", "notes.md"), "");
  ctx.mirror.set("n", { id: "n", kind: "file", name: "notes.md", path: "sections/notes.md", parentId: "f" });
  remote.remove("f");
  assert.ok(!existsSync(join(dir, "sections")));
});
