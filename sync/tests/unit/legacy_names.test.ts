// Setups made before the tool joined leafwright (olsyncd's `.olsync` folder and
// `.olsyncignore`) keep working under the new names.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync, existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { stateDir, CONFIG_DIR, loadProjectConfig } from "../../src/config.js";
import { IgnoreMatcher } from "../../src/watcher/ignore.js";

test("an old .olsync folder is moved to the new state folder", () => {
  const dir = mkdtempSync(join(tmpdir(), "lwsync-legacy-"));
  mkdirSync(join(dir, ".olsync"));
  writeFileSync(join(dir, ".olsync", "config.json"), JSON.stringify({ project_id: "abc" }));
  assert.equal(CONFIG_DIR, ".leafwright-sync");
  assert.equal(loadProjectConfig(dir).project_id, "abc");
  assert.ok(!existsSync(join(dir, ".olsync")) && existsSync(join(dir, ".leafwright-sync", "config.json")));
  assert.equal(stateDir(dir), join(dir, ".leafwright-sync")); // idempotent
});

test("an existing new folder is never overwritten by an old one", () => {
  const dir = mkdtempSync(join(tmpdir(), "lwsync-legacy-"));
  mkdirSync(join(dir, ".olsync"));
  mkdirSync(join(dir, ".leafwright-sync"));
  writeFileSync(join(dir, ".leafwright-sync", "config.json"), "{\"project_id\": \"new\"}");
  stateDir(dir);
  assert.equal(JSON.parse(readFileSync(join(dir, ".leafwright-sync", "config.json"), "utf-8")).project_id, "new");
  assert.ok(existsSync(join(dir, ".olsync")));
});

test("an old .olsyncignore is read when there is no .overleafignore", () => {
  const dir = mkdtempSync(join(tmpdir(), "lwsync-legacy-"));
  writeFileSync(join(dir, ".olsyncignore"), "drafts/\n");
  assert.equal(new IgnoreMatcher(dir).ignores("drafts/a.tex"), true);
  writeFileSync(join(dir, ".overleafignore"), "notes/\n"); // the new name wins once present
  const m = new IgnoreMatcher(dir);
  assert.equal(m.ignores("notes/a.tex"), true);
  assert.equal(m.ignores("drafts/a.tex"), false);
});
