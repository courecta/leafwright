import { test } from "node:test";
import assert from "node:assert/strict";
import { execSync } from "node:child_process";
import { mkdtempSync, writeFileSync, readFileSync, existsSync, rmSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { attemptGitMerge, attemptThreeWayMerge, reconcileFile, relPath } from "../../src/reconciliation/startup.js";

function makeGitRepo(): string {
  const dir = mkdtempSync(join(tmpdir(), "leafwright-sync-reconcile-"));
  execSync("git init -q", { cwd: dir });
  execSync("git config user.email test@test", { cwd: dir });
  execSync("git config user.name test", { cwd: dir });
  return dir;
}

test("reconcileFile: identical content is in_sync", () => {
  const dir = mkdtempSync(join(tmpdir(), "leafwright-sync-reconcile-"));
  const p = join(dir, "doc.tex");
  writeFileSync(p, "hello", "utf-8");
  const r = reconcileFile(p, "hello", 5);
  assert.equal(r.status, "in_sync");
  rmSync(dir, { recursive: true, force: true });
});

test("reconcileFile: missing local writes server content (remote_only)", () => {
  const dir = mkdtempSync(join(tmpdir(), "leafwright-sync-reconcile-"));
  const p = join(dir, "doc.tex");
  const r = reconcileFile(p, "server text", 3);
  assert.equal(r.status, "remote_only");
  assert.equal(readFileSync(p, "utf-8"), "server text");
  rmSync(dir, { recursive: true, force: true });
});

test("reconcileFile: missing local in a missing subfolder creates the folder (fresh clone)", () => {
  const dir = mkdtempSync(join(tmpdir(), "leafwright-sync-reconcile-"));
  const p = join(dir, "sections", "intro", "doc.tex");
  const r = reconcileFile(p, "server text", 3);
  assert.equal(r.status, "remote_only");
  assert.equal(readFileSync(p, "utf-8"), "server text");
  rmSync(dir, { recursive: true, force: true });
});

test("reconcileFile: divergence without git writes .remote sidecar, keeps local (conflict)", () => {
  const dir = mkdtempSync(join(tmpdir(), "leafwright-sync-reconcile-"));
  const p = join(dir, "doc.tex");
  writeFileSync(p, "LOCAL VERSION", "utf-8");
  const r = reconcileFile(p, "SERVER VERSION", 7);
  assert.equal(r.status, "conflict");
  assert.equal(readFileSync(p, "utf-8"), "LOCAL VERSION"); // local preserved
  assert.equal(readFileSync(p + ".remote", "utf-8"), "SERVER VERSION"); // server sidecar
  rmSync(dir, { recursive: true, force: true });
});

test("attemptGitMerge: clean merge when edits are disjoint", () => {
  const dir = makeGitRepo();
  writeFileSync(join(dir, "doc.tex"), "base\nline2\nline3\n", "utf-8");
  execSync("git add -A && git commit -qm base", { cwd: dir });

  // local edits line1, server edits line3 (disjoint from base)
  const local = "LOCAL change\nline2\nline3\n";
  const server = "base\nline2\nSERVER change\n";
  const merged = attemptGitMerge(dir, "doc.tex", local, server);
  assert.ok(merged !== null, "should produce a clean merge");
  assert.ok(merged.includes("LOCAL change"));
  assert.ok(merged.includes("SERVER change"));
  rmSync(dir, { recursive: true, force: true });
});

test("attemptGitMerge: returns null on conflict", () => {
  const dir = makeGitRepo();
  writeFileSync(join(dir, "doc.tex"), "base\n", "utf-8");
  execSync("git add -A && git commit -qm base", { cwd: dir });

  // both edit the same line differently -> conflict
  const local = "LOCAL\n";
  const server = "SERVER\n";
  const merged = attemptGitMerge(dir, "doc.tex", local, server);
  assert.equal(merged, null);
  rmSync(dir, { recursive: true, force: true });
});

test("attemptGitMerge: returns null without a git repo", () => {
  const dir = mkdtempSync(join(tmpdir(), "leafwright-sync-reconcile-"));
  const r = attemptGitMerge(dir, "doc.tex", "a", "b");
  assert.equal(r, null);
  rmSync(dir, { recursive: true, force: true });
});

test("attemptThreeWayMerge: adjacent disjoint edits merge cleanly", () => {
  // The case that breaks `git merge-file` (2 lines, adjacent edits).
  const base = "base\nmid\n";
  const local = "LOCAL\nmid\n";
  const server = "base\nSERVER\n";
  const merged = attemptThreeWayMerge(base, local, server);
  assert.equal(merged, "LOCAL\nSERVER\n");
});

test("attemptThreeWayMerge: overlapping edits return null (conflict)", () => {
  const base = "line1\nline2\nline3\n";
  const local = "LOCAL-EDITED\nline2\nline3\n";
  const server = "SERVER-EDITED\nline2\nline3\n";
  assert.equal(attemptThreeWayMerge(base, local, server), null);
});

test("attemptThreeWayMerge: one side unchanged -> other wins", () => {
  const base = "hello\n";
  assert.equal(attemptThreeWayMerge(base, base, "server changed\n"), "server changed\n");
  assert.equal(attemptThreeWayMerge(base, "local changed\n", base), "local changed\n");
});

test("attemptThreeWayMerge: both identical -> that content", () => {
  const base = "x\n";
  assert.equal(attemptThreeWayMerge(base, "same\n", "same\n"), "same\n");
});

test("reconcileFile: clean git merge writes merged result (merged)", () => {
  const dir = makeGitRepo();
  writeFileSync(join(dir, "doc.tex"), "base\nmid\n", "utf-8");
  execSync("git add -A && git commit -qm base", { cwd: dir });

  const p = join(dir, "doc.tex");
  writeFileSync(p, "LOCAL\nmid\n", "utf-8");
  const r = reconcileFile(p, "base\nSERVER\n", 9, dir, relPath(dir, p));
  assert.equal(r.status, "merged");
  const content = readFileSync(p, "utf-8");
  assert.ok(content.includes("LOCAL"));
  assert.ok(content.includes("SERVER"));
  rmSync(dir, { recursive: true, force: true });
});
