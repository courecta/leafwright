// DocSyncEngine end to end against a fake server connection: the sequences that used
// to lose edits (a failed send, a reconnect mid-edit, the liveness probe).
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { DocSyncEngine, type DocIo } from "../../src/sync_engine/doc_sync.js";
import { setShadow, getShadow, clearShadows } from "../../src/sync_engine/shadow.js";
import { confirmedOf } from "../../src/sync_engine/state_machine.js";
import { textToOps } from "../../src/diff/diff_to_op.js";
import type { OtUpdate } from "../../src/connection/socket.js";

const O = "alpha\nbeta\ngamma\ndelta\n";
const X = "alpha\nbeta EDITED\ngamma\ndelta\n";
const OTHER = "alpha\nbeta\ngamma\ndelta\nepsilon\n";
const X_OTHER = "alpha\nbeta EDITED\ngamma\ndelta\nepsilon\n";

/** A fake server: `server` is what joinDoc returns; `send` decides each applyOtUpdate. */
function rig(fileText: string, opts: { server: () => { text: string; v: number };
  send?: (u: OtUpdate, n: number) => "ok" | "fail" | "silent" }) {
  clearShadows();
  const dir = mkdtempSync(join(tmpdir(), "lwsync-engine-"));
  const file = join(dir, "main.tex");
  writeFileSync(file, fileText);
  const sent: OtUpdate[] = [];
  let engine: DocSyncEngine;
  const io: Partial<DocIo> = {
    confirmMs: 50,
    joinDoc: async () => {
      const s = opts.server();
      return { docLines: s.text.split("\n"), version: s.v, updates: [], ranges: null };
    },
    applyOtUpdate: async (_doc, u) => {
      sent.push(u);
      const how = opts.send ? opts.send(u, sent.length) : "ok";
      if (how === "fail") throw new Error("socket closed; reconnecting");
      if (how === "ok") setImmediate(() => engine.confirmEdit(u.v)); // the server's echo
    },
  };
  engine = new DocSyncEngine("d", "main.tex", file, io);
  return { engine, file, sent };
}

function synced(text: string, v: number) {
  setShadow({ docId: "d", path: "main.tex", text, version: v, inFlightOp: null, bufferedOp: null, state: "synchronized" });
}

test("a save whose send fails is kept on disk and sent again", async () => {
  // The server never got the edit; the first send fails, the retry succeeds.
  const { engine, file, sent } = rig(X, { server: () => ({ text: O, v: 1 }), send: (_u, n) => (n === 1 ? "fail" : "ok") });
  synced(O, 1);
  await engine.handleLocalEdit();
  assert.equal(readFileSync(file, "utf-8"), X); // the old code wrote O here: the edit was lost
  assert.equal(sent.length, 2);
  assert.deepEqual(sent[1].op, textToOps(O, X));
  assert.equal(getShadow("d")!.text, X);
  assert.equal(getShadow("d")!.state, "synchronized");
});

test("a save whose confirmation never comes, but which landed, is not sent twice", async () => {
  let landed = false;
  const { engine, file, sent } = rig(X, {
    server: () => (landed ? { text: X, v: 2 } : { text: O, v: 1 }),
    send: () => { landed = true; return "silent"; },
  });
  synced(O, 1);
  await engine.handleLocalEdit();
  assert.equal(readFileSync(file, "utf-8"), X);
  assert.equal(sent.length, 1);
  assert.equal(getShadow("d")!.version, 2);
});

test("a reconnect with an edit in flight keeps it and merges a collaborator's edit", async () => {
  const { engine, file, sent } = rig(X, { server: () => ({ text: OTHER, v: 2 }) });
  setShadow({ docId: "d", path: "main.tex", text: X, confirmedText: O, version: 1,
              inFlightOp: textToOps(O, X), bufferedOp: null, state: "awaitingAck" });
  await engine.reconcile();
  assert.equal(readFileSync(file, "utf-8"), X_OTHER);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].v, 2);
  assert.deepEqual(sent[0].op, textToOps(OTHER, X_OTHER));
});

test("a reconnect after the in-flight edit landed takes the server, sends nothing", async () => {
  const { engine, file, sent } = rig(X, { server: () => ({ text: X_OTHER, v: 3 }) });
  setShadow({ docId: "d", path: "main.tex", text: X, confirmedText: O, version: 1,
              inFlightOp: textToOps(O, X), bufferedOp: null, state: "awaitingAck" });
  await engine.reconcile();
  assert.equal(readFileSync(file, "utf-8"), X_OTHER);
  assert.equal(sent.length, 0);
  assert.equal(confirmedOf(getShadow("d")!), X_OTHER);
});

test("the liveness probe brings the file up to date instead of reverting collaborators", async () => {
  const { engine, file, sent } = rig(O, { server: () => ({ text: OTHER, v: 2 }) });
  synced(O, 1);
  await engine.probe();
  assert.equal(readFileSync(file, "utf-8"), OTHER); // the old probe left O on disk
  await engine.handleLocalEdit(); // the next save must not push "epsilon" as a deletion
  assert.equal(sent.length, 0);
});
