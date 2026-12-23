import { test, after } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { mkdtempSync, mkdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { WebSocketServer, type WebSocket } from "ws";

// The cookie store's folder is read when config.ts loads, so point it away from the
// real one before importing anything that uses it.
const home = mkdtempSync(join(tmpdir(), "leafwright-session-"));
process.env.XDG_CONFIG_HOME = home;
const { OverleafSocket, ensureSocketForProject } = await import("../../src/connection/socket.js");
const { isSignedOut } = await import("../../src/connection/session.js");
const { saveStored } = await import("../../src/connection/cookieStore.js");
const { StatusWriter } = await import("../../src/daemon/status_writer.js");
const { SyncContext } = await import("../../src/daemon/context.js");
const { DocSyncEngine } = await import("../../src/sync_engine/doc_sync.js");
const { setShadow } = await import("../../src/sync_engine/shadow.js");

/** Like Overleaf: any cookie gets a handshake, but only a live session gets the project. */
async function fakeOverleaf() {
  const valid = new Set<string>();
  const clients = new Set<WebSocket>();
  const http = createServer((req, res) => {
    if (req.url?.startsWith("/socket.io/1/?")) return void res.end("sid1:60:60:websocket");
    if (valid.has(req.headers.cookie ?? "")) return void res.end("<html>projects</html>");
    res.writeHead(302, { location: "/login?" }).end();
  });
  const wss = new WebSocketServer({ server: http });
  wss.on("connection", async (ws, req) => {
    clients.add(ws);
    await new Promise((r) => setTimeout(r, 50)); // network latency: the client attaches its listeners
    if (!valid.has(req.headers.cookie ?? "")) {
      ws.send("0::");
      return;
    }
    const project = { _id: "p1", name: "Paper", rootFolder: [{ _id: "r", name: "rootFolder", docs: [], fileRefs: [], folders: [] }] };
    ws.send(`5:::${JSON.stringify({ name: "joinProjectResponse", args: [{ publicId: "P.1", protocolVersion: 2, project }] })}`);
  });
  await new Promise<void>((r) => http.listen(0, "127.0.0.1", r));
  after(() => {
    for (const c of clients) c.terminate();
    wss.close();
    http.close();
  });
  return {
    url: `http://127.0.0.1:${(http.address() as AddressInfo).port}`,
    valid,
    drop: () => clients.forEach((c) => c.terminate()),
  };
}

async function until(what: string, cond: () => boolean, ms = 30_000): Promise<void> {
  const end = Date.now() + ms;
  while (!cond()) {
    if (Date.now() > end) assert.fail(`timed out waiting for: ${what}`);
    await new Promise((r) => setTimeout(r, 50));
  }
}

after(() => rmSync(home, { recursive: true, force: true }));

test("isSignedOut: only a clear answer counts, not an outage", async () => {
  const server = await fakeOverleaf();
  server.valid.add("s=good");
  assert.equal(await isSignedOut(server.url, "s=good"), false);
  assert.equal(await isSignedOut(server.url, "s=old"), true);
  assert.equal(await isSignedOut("http://127.0.0.1:9", "s=old"), false);
});

test("an expired session pauses the daemon until the user signs in again", { concurrency: true }, async (t) => {
  await Promise.all([
    t.test("a running link reports signed_out, then resumes after login", async () => {
      const server = await fakeOverleaf();
      server.valid.add("s=one");
      const identity = { cookie: "s=one", csrf: "c1", savedAt: 0 };
      await saveStored(server.url, identity.cookie, identity.csrf);
      const socket = new OverleafSocket(server.url, "p1", identity);
      t.after(() => socket.disconnect()); // even on failure: its reconnect loop keeps the process alive
      let resumed = 0;
      socket.onReconnect = () => void resumed++;
      await socket.connect();
      assert.deepEqual(socket.connection, { state: "connected", since: null });

      const dir = join(home, "paper");
      mkdirSync(join(dir, ".leafwright-sync"), { recursive: true });
      const ctx = new SyncContext({ server: server.url, project_id: "p1", watch_dir: dir, watch_globs: [], debounce_ms: 1 });
      ctx.engines.set("d1", new DocSyncEngine("d1", "main.tex", join(dir, "main.tex")));
      setShadow({ docId: "d1", path: "main.tex", text: "", version: 3, inFlightOp: null, bufferedOp: null, state: "synchronized" });
      const writer = new StatusWriter(ctx, () => socket.connection);
      const snapshot = () => {
        writer.write();
        return JSON.parse(readFileSync(join(dir, ".leafwright-sync", "status.json"), "utf-8"));
      };
      assert.equal(snapshot().docs[0].state, "synchronized");

      server.valid.clear();
      server.drop();
      await until("the drop", () => socket.connection.state === "reconnecting");
      await until("signed_out", () => socket.connection.state === "signed_out");
      const down = snapshot();
      assert.equal(down.connection.state, "signed_out");
      assert.ok(down.connection.since > 0);
      assert.equal(down.docs[0].state, "offline");

      server.valid.add("s=two");
      await saveStored(server.url, "s=two", "c2"); // what `login` does
      await until("the link to resume", () => socket.connection.state === "connected");
      assert.equal(resumed, 1);
      assert.equal(identity.csrf, "c2"); // HTTP requests use the new session too
      assert.equal(snapshot().docs[0].state, "synchronized");
    }),
    t.test("starting with an expired session says to sign in", async () => {
      const server = await fakeOverleaf();
      await assert.rejects(
        ensureSocketForProject(server.url, "p1", { cookie: "s=old", csrf: "c", savedAt: 0 }),
        /sign-in expired\. Run 'leafwright-sync login'/,
      );
    }),
  ]);
});
