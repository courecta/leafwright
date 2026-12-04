import { test } from "node:test";
import assert from "node:assert/strict";

// Test the Socket.IO 0.9 frame parsing logic in isolation by simulating
// the regex and dispatch from connection/socket.ts.

const FRAME_RE = /^(\d+):([^:]*):([^:]*):?([\s\S]*)$/;

function parseFrame(frame: string) {
  const m = frame.match(FRAME_RE);
  if (!m) return null;
  return { type: m[1], id: m[2], endpoint: m[3], data: m[4] };
}

test("parseFrame: event frame", () => {
  const result = parseFrame('5:::{"name":"connectionAccepted","args":[null,"P.6vLTpX18sx6gQxvDAAAS"]}');
  assert.equal(result?.type, "5");
  assert.equal(result?.endpoint, "");
  const parsed = JSON.parse(result?.data ?? "");
  assert.equal(parsed.name, "connectionAccepted");
});

test("parseFrame: event with ack id", () => {
  const result = parseFrame('5:4+::{"name":"joinProject","args":[{"project_id":"abc123"}]}');
  assert.equal(result?.type, "5");
  assert.equal(result?.id, "4+");
  const parsed = JSON.parse(result?.data ?? "");
  assert.equal(parsed.name, "joinProject");
  assert.equal(parsed.args[0].project_id, "abc123");
});

test("parseFrame: heartbeat", () => {
  const result = parseFrame("2::");
  assert.equal(result?.type, "2");
});

test("parseFrame: ack frame", () => {
  const result = parseFrame("6:::4+[null,123]");
  assert.equal(result?.type, "6");
  assert.equal(result?.data, "4+[null,123]");
});

test("parseFrame: disconnect frame", () => {
  const result = parseFrame("0::");
  assert.equal(result?.type, "0");
});

test("parseFrame: server error frame", () => {
  const result = parseFrame('7:::{"message":"session expired"}');
  assert.equal(result?.type, "7");
});

test("parseFrame: unparseable returns null", () => {
  const result = parseFrame("not-a-valid-frame");
  assert.equal(result, null);
});

test("parseFrame: data with colons is preserved", () => {
  const result = parseFrame('5:::{"name":"test","args":["a:b:c"]}');
  const parsed = JSON.parse(result?.data ?? "");
  assert.equal(parsed.args[0], "a:b:c");
});
