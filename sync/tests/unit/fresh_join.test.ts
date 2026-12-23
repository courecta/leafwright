// Overleaf sometimes answers joinDoc with "v0, empty" for a doc that has content. That
// used to blank the local file until the next liveness probe.
import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { joinFresh, StaleDocError } from "../../src/sync_engine/fresh_join.js";
import { DocSyncEngine } from "../../src/sync_engine/doc_sync.js";
import { clearShadows, getShadow, setShadow } from "../../src/sync_engine/shadow.js";
import { StatusWriter, lastVersions } from "../../src/daemon/status_writer.js";
import { SyncContext } from "../../src/daemon/context.js";

type Answer = [text: string, version: number];

/** Answers in order, repeating the last one. */
function server(...answers: Answer[]) {
  let calls = 0;
  const joinDoc = async () => {
    const [text, version] = answers[Math.min(calls++, answers.length - 1)];
    return { docLines: text.split("\n"), version, updates: [], ranges: null };
  };
  return { joinDoc, calls: () => calls };
}

const NOW = [1, 1];
const text = (r: { docLines: string[] }) => r.docLines.join("\n");

test("joinFresh asks again after a blank answer, whatever is known", async () => {
  for (const known of [null, { version: 7 }, { version: 7, text: "table" }, { version: 0, text: "table" }]) {
    const s = server(["", 0], ["table", 7]);
    assert.equal(text(await joinFresh(s.joinDoc, "d", "d.tex", known, NOW)), "table");
    assert.equal(s.calls(), 2);
  }
});

test("joinFresh doesn't ask twice when the answer is plausible", async () => {
  for (const [answer, known] of [
    [["table", 7], null],
    [["", 8], { version: 7, text: "table" }], // someone really cleared it
    [["", 0], { version: 0, text: "" }], // a doc nobody has typed in
  ] as [Answer, { version: number; text: string } | null][]) {
    const s = server(answer);
    assert.equal((await joinFresh(s.joinDoc, "d", "d.tex", known, NOW)).version, answer[1]);
    assert.equal(s.calls(), 1);
  }
});

test("joinFresh: always blank is refused if the doc had content, believed if unknown", async () => {
  await assert.rejects(joinFresh(server(["", 0]).joinDoc, "d", "d.tex", { version: 7 }, NOW), StaleDocError);
  await assert.rejects(joinFresh(server(["", 0]).joinDoc, "d", "d.tex", { version: 0, text: "x" }, NOW), StaleDocError);
  assert.equal(text(await joinFresh(server(["", 0]).joinDoc, "d", "d.tex", null, NOW)), "");
  // A lower version with real text, every time: our count was off, so follow the server.
  assert.equal((await joinFresh(server(["x", 5]).joinDoc, "d", "d.tex", { version: 6, text: "x" }, NOW)).version, 5);
});

function engineOn(fileText: string, s: ReturnType<typeof server>, sent: unknown[] = []) {
  clearShadows();
  const file = join(mkdtempSync(join(tmpdir(), "lwsync-stale-")), "tab.tex");
  writeFileSync(file, fileText);
  setShadow({ docId: "d", path: "tab.tex", text: "table", version: 2, inFlightOp: null, bufferedOp: null, state: "synchronized" });
  const engine = new DocSyncEngine("d", "tab.tex", file, {
    joinDoc: s.joinDoc, applyOtUpdate: async (_d, u) => void sent.push(u), confirmMs: 20, staleDelaysMs: NOW, staleRetryMs: 20,
  });
  return { engine, file };
}

test("a reconnect that gets a blank answer leaves the file alone", async () => {
  const { engine, file } = engineOn("table", server(["", 0], ["table", 2]));
  await engine.reconcile();
  assert.equal(readFileSync(file, "utf-8"), "table"); // was blanked
  assert.equal(getShadow("d")!.version, 2);
});

test("blank every time: file and state are kept, and it is tried again later", async () => {
  const s = server(["", 0], ["", 0], ["", 0], ["table, edited on Overleaf", 3]);
  const { engine, file } = engineOn("table", s);
  await engine.reconcile();
  assert.equal(readFileSync(file, "utf-8"), "table");
  assert.equal(getShadow("d")!.version, 2);
  assert.ok(!existsSync(`${file}.remote`));
  await new Promise((r) => setTimeout(r, 80));
  assert.equal(readFileSync(file, "utf-8"), "table, edited on Overleaf");
});

test("versions survive a daemon restart through status.json", () => {
  clearShadows();
  const dir = mkdtempSync(join(tmpdir(), "lwsync-versions-"));
  mkdirSync(join(dir, ".leafwright-sync"));
  assert.equal(lastVersions(dir, "p1").size, 0);
  const ctx = new SyncContext({ server: "https://x", project_id: "p1", watch_dir: dir, watch_globs: [], debounce_ms: 1 });
  ctx.engines.set("d", new DocSyncEngine("d", "tab.tex", join(dir, "tab.tex")));
  ctx.engines.set("e", new DocSyncEngine("e", "never joined.tex", join(dir, "e.tex")));
  setShadow({ docId: "d", path: "tab.tex", text: "table", version: 2, inFlightOp: null, bufferedOp: null, state: "synchronized" });
  new StatusWriter(ctx).write();
  assert.deepEqual([...lastVersions(dir, "p1")], [["d", 2]]);
  assert.equal(lastVersions(dir, "another project").size, 0);
});
