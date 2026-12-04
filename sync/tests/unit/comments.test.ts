import { test } from "node:test";
import assert from "node:assert/strict";
import { buildComments, lineOf, parseRanges, parseThreads } from "../../src/review/comments.js";

const DOC = "\\section{Intro}\nWe train for 300 epochs.\nThe batch size is 4096.\n";

const RANGES = {
  comments: [
    { id: "t2", op: { c: "batch size is 4096", p: DOC.indexOf("batch size"), t: "t2" } },
    { id: "t1", op: { c: "300 epochs", p: DOC.indexOf("300"), t: "t1" } },
    { id: "bad", op: { c: "no position" } },
  ],
  changes: [{ id: "x", op: { i: "tracked insert", p: 3 } }],
};

const THREADS = {
  t1: { messages: [{ content: "Cite the page for this?", timestamp: 1700000000000,
                     user: { first_name: "Ada", last_name: "Lovelace", email: "ada@example.com" } }] },
  t2: { messages: [{ content: "Is this per GPU?", user: { email: "bob@example.com" } }], resolved: true },
};

test("parseRanges keeps comments with a thread and a position, not tracked changes", () => {
  const r = parseRanges(RANGES);
  assert.deepEqual(r.map((c) => c.threadId), ["t2", "t1"]);
  assert.equal(parseRanges(null).length, 0);
  assert.equal(parseRanges({ comments: "nope" }).length, 0);
});

test("parseRanges decodes the quote", () => {
  const packed = Buffer.from("größe", "utf8").toString("latin1");
  const [c] = parseRanges({ comments: [{ op: { c: packed, p: 0, t: "t" } }] },
    (s) => Buffer.from(s, "latin1").toString("utf8"));
  assert.equal(c.quote, "größe");
});

test("lineOf counts lines and recovers from a wrong offset", () => {
  assert.equal(lineOf(DOC, 0, "\\section"), 1);
  assert.equal(lineOf(DOC, DOC.indexOf("300"), "300 epochs"), 2);
  assert.equal(lineOf(DOC, 2, "batch size"), 3); // offset off: found by its text
  assert.equal(lineOf(DOC, 10_000, ""), 4); // clamped to the end
});

test("parseThreads reads authors, messages and resolution", () => {
  const t = parseThreads(THREADS);
  assert.equal(t.get("t1")?.messages[0].author, "Ada Lovelace");
  assert.equal(t.get("t2")?.messages[0].author, "bob@example.com");
  assert.equal(t.get("t2")?.resolved, true);
  assert.equal(parseThreads(null).size, 0);
});

test("buildComments lists open comments by file and line", () => {
  const docs = [{ path: "main.tex", content: DOC, ranges: RANGES }];
  const open = buildComments(docs, parseThreads(THREADS));
  assert.deepEqual(open.map((c) => [c.path, c.line, c.quote, c.messages[0].content]),
    [["main.tex", 2, "300 epochs", "Cite the page for this?"]]);
  const all = buildComments(docs, parseThreads(THREADS), { includeResolved: true });
  assert.deepEqual(all.map((c) => [c.line, c.resolved]), [[2, false], [3, true]]);
  // A comment whose thread the server didn't return is still listed.
  assert.equal(buildComments(docs, new Map()).length, 2);
});
