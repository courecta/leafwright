import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync, mkdirSync, rmSync, utimesSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { IgnoreMatcher, compileRule, IGNORE_FILE } from "../../src/watcher/ignore.js";

function m(rules: string): IgnoreMatcher {
  return new IgnoreMatcher(undefined, rules);
}

test("compileRule: blank lines and comments yield no rule", () => {
  assert.equal(compileRule(""), null);
  assert.equal(compileRule("   "), null);
  assert.equal(compileRule("# papers/"), null);
  assert.notEqual(compileRule("\\#literal"), null);
});

test("unanchored name matches at any depth", () => {
  const ig = m("papers");
  assert.equal(ig.ignores("papers", true), true);
  assert.equal(ig.ignores("sub/papers", true), true);
  assert.equal(ig.ignores("papers/a.pdf", false), true); // inside ignored dir
  assert.equal(ig.ignores("mypapers", true), false);
});

test("trailing slash matches directories only", () => {
  const ig = m("build/");
  assert.equal(ig.ignores("build", true), true);
  assert.equal(ig.ignores("build", false), false);
  assert.equal(ig.ignores("build/x.png", false), true);
  assert.equal(ig.ignores("a/build/x.png", false), true);
});

test("leading or inner slash anchors to the root", () => {
  const ig = m("/main.pdf\nfigs/raw");
  assert.equal(ig.ignores("main.pdf", false), true);
  assert.equal(ig.ignores("sub/main.pdf", false), false);
  assert.equal(ig.ignores("figs/raw", true), true);
  assert.equal(ig.ignores("x/figs/raw", true), false);
});

test("* and ? do not cross slashes; ** does", () => {
  const ig = m("*.pdf\nfig?.png\n/docs/**/draft.tex\nout/**");
  assert.equal(ig.ignores("a.pdf", false), true);
  assert.equal(ig.ignores("deep/dir/a.pdf", false), true);
  assert.equal(ig.ignores("fig1.png", false), true);
  assert.equal(ig.ignores("fig10.png", false), false);
  assert.equal(ig.ignores("docs/draft.tex", false), true);
  assert.equal(ig.ignores("docs/a/b/draft.tex", false), true);
  assert.equal(ig.ignores("other/docs/draft.tex", false), false);
  assert.equal(ig.ignores("out/x.png", false), true);
  assert.equal(ig.ignores("out/a/b.png", false), true);
});

test("**/ prefix matches zero or more directories", () => {
  const ig = m("**/scratch.tex");
  assert.equal(ig.ignores("scratch.tex", false), true);
  assert.equal(ig.ignores("a/b/scratch.tex", false), true);
});

test("negation: last matching rule wins", () => {
  const ig = m("*.pdf\n!keep.pdf");
  assert.equal(ig.ignores("a.pdf", false), true);
  assert.equal(ig.ignores("keep.pdf", false), false);
  assert.equal(ig.ignores("sub/keep.pdf", false), false);
});

test("a file inside an ignored directory cannot be re-included", () => {
  const ig = m("papers/\n!papers/keep.pdf");
  assert.equal(ig.ignores("papers/keep.pdf", false), true);
});

test("defaults: dependency dirs and conflict sidecars", () => {
  const ig = m("");
  assert.equal(ig.ignores("node_modules/pkg/logo.png", false), true);
  assert.equal(ig.ignores("src/__pycache__/x.png", false), true);
  assert.equal(ig.ignores("_minted-main/x.pdf", false), true);
  assert.equal(ig.ignores("main.tex.remote", false), true);
  assert.equal(ig.ignores("figures/plot.png", false), false);
});

test("user rules override defaults", () => {
  const ig = m("!*.remote");
  assert.equal(ig.ignores("main.tex.remote", false), false);
});

test("LaTeX build output: X.pdf next to X.tex is ignored, other PDFs are not", () => {
  const dir = mkdtempSync(join(tmpdir(), "leafwright-sync-ignore-"));
  try {
    writeFileSync(join(dir, "main.tex"), "\\documentclass{article}");
    writeFileSync(join(dir, "main.pdf"), "%PDF");
    mkdirSync(join(dir, "figures"));
    writeFileSync(join(dir, "figures", "plot.pdf"), "%PDF");
    writeFileSync(join(dir, "figures", "diagram.tex"), "tikz");
    writeFileSync(join(dir, "figures", "diagram.pdf"), "%PDF");

    const ig = new IgnoreMatcher(dir);
    assert.equal(ig.ignores("main.pdf", false), true);
    assert.equal(ig.ignores("figures/plot.pdf", false), false);
    assert.equal(ig.ignores("figures/diagram.pdf", false), true);

    // A user negation re-includes a standalone TikZ figure.
    writeFileSync(join(dir, IGNORE_FILE), "!figures/diagram.pdf\n");
    assert.equal(ig.ignores("figures/diagram.pdf", false), false);
    assert.equal(ig.ignores("main.pdf", false), true);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test(".overleafignore is reloaded when it changes, and infers dirs from disk", () => {
  const dir = mkdtempSync(join(tmpdir(), "leafwright-sync-ignore-"));
  try {
    mkdirSync(join(dir, "papers"));
    const ig = new IgnoreMatcher(dir);
    assert.equal(ig.ignores("papers"), false);

    const file = join(dir, IGNORE_FILE);
    writeFileSync(file, "papers/\n");
    // Force a distinct mtime in case the filesystem's resolution is coarse.
    const t = new Date(Date.now() + 5_000);
    utimesSync(file, t, t);
    assert.equal(ig.ignores("papers"), true); // isDir inferred from disk
    assert.equal(ig.ignores("papers/a.pdf"), true);

    rmSync(file);
    assert.equal(ig.ignores("papers"), false);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
