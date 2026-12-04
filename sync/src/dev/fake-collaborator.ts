// Simulated collaborator / "write to cloud".
//
// A second, independent Overleaf client (NOT the global `active` socket) that
// submits real applyOtUpdate ops — exactly what a browser or collaborator
// would send. Lets us test the daemon's remote->local pull without a browser.
//
// Usage (dev): npx tsx src/dev/fake-collaborator.ts <project_id> <doc_id> <insert|delete|replace|set> ...
// Examples:
//   insert <doc_id> "marker text"        # append marker to end
//   insertat <doc_id> <offset> "text"
//   set <doc_id> "full new content"
//   replace <doc_id> "old" "new"
//   raw <doc_id> '{"p":0,"i":"x"}'       # submit a raw op

import { getServerUrl } from "../config.js";
import { loadStored } from "../connection/cookieStore.js";
import { discoverAndSaveCsrf } from "../connection/http.js";
import { OverleafSocket } from "../connection/socket.js";
import { textToOps } from "../diff/diff_to_op.js";
import { createHash } from "node:crypto";

function blobHash(content: string): string {
  return createHash("sha1").update("blob " + content.length + "\x00" + content).digest("hex");
}

export class FakeCollaborator {
  private socket: OverleafSocket | null = null;

  constructor(private baseUrl: string, private identity: import("../connection/cookieStore.js").StoredCookie) {}

  async connect(projectId: string): Promise<void> {
    this.socket = new OverleafSocket(this.baseUrl, projectId, this.identity);
    await this.socket.connect();
  }

  get publicId(): string | null {
    return this.socket?.publicId ?? null;
  }

  async readDoc(docId: string): Promise<{ text: string; version: number }> {
    if (!this.socket) throw new Error("not connected");
    const ret = await this.socket.emit<[string[], number] | unknown>("joinDoc", [docId, { encodeRanges: true }]);
    const tuple = Array.isArray(ret) ? ret : [ret];
    const [lines, version] = tuple as [string[], number];
    // Leave so repeated edits on the same connection can re-join cleanly
    // (Overleaf's joinLeaveEpoch rejects an immediate re-join otherwise).
    await this.socket.emit("leaveDoc", [docId]).catch(() => undefined);
    return { text: lines.map((l) => Buffer.from(l, "latin1").toString("utf8")).join("\n"), version: version ?? 0 };
  }

  async leaveDoc(docId: string): Promise<void> {
    await this.socket?.emit("leaveDoc", [docId]).catch(() => undefined);
  }

  async applyText(docId: string, op: Array<{ p: number; i?: string; d?: string }>, baseVersion: number, postText: string): Promise<void> {
    if (!this.socket) throw new Error("not connected");
    await this.socket.emit("applyOtUpdate", [docId, {
      doc: docId,
      op,
      v: baseVersion,
      lastV: baseVersion,
      hash: blobHash(postText),
    }], { retryOnDrop: false });
  }

  async insertAt(docId: string, offset: number, text: string): Promise<void> {
    const { text: cur, version } = await this.readDoc(docId);
    const pos = Math.max(0, Math.min(offset, cur.length));
    const post = cur.slice(0, pos) + text + cur.slice(pos);
    await this.applyText(docId, [{ p: pos, i: text }], version, post);
  }

  async append(docId: string, text: string): Promise<void> {
    const { text: cur, version } = await this.readDoc(docId);
    const post = cur.endsWith("\n") ? cur + text : cur + "\n" + text;
    await this.applyText(docId, [{ p: cur.length, i: post.slice(cur.length) }], version, post);
  }

  async deleteRange(docId: string, start: number, end: number): Promise<void> {
    const { text: cur, version } = await this.readDoc(docId);
    const s = Math.max(0, Math.min(start, cur.length));
    const e = Math.max(s, Math.min(end, cur.length));
    if (s === e) return;
    const removed = cur.slice(s, e);
    const post = cur.slice(0, s) + cur.slice(e);
    await this.applyText(docId, [{ p: s, d: removed }], version, post);
  }

  async setText(docId: string, newText: string): Promise<void> {
    const { text: cur, version } = await this.readDoc(docId);
    const op = textToOps(cur, newText);
    await this.applyText(docId, op, version, newText);
  }

  async replaceText(docId: string, oldStr: string, newStr: string): Promise<number> {
    const { text: cur, version } = await this.readDoc(docId);
    const idx = cur.indexOf(oldStr);
    if (idx === -1) return 0;
    const op: Array<{ p: number; i?: string; d?: string }> = [];
    if (oldStr) op.push({ p: idx, d: oldStr });
    if (newStr) op.push({ p: idx, i: newStr });
    const post = cur.slice(0, idx) + newStr + cur.slice(idx + oldStr.length);
    await this.applyText(docId, op, version, post);
    return 1;
  }

  disconnect(): void {
    this.socket?.disconnect();
    this.socket = null;
  }
}

async function main(): Promise<void> {
  const baseUrl = getServerUrl();
  const projectId = process.argv[2];
  const docId = process.argv[3];
  const action = process.argv[4];
  if (!projectId || !docId || !action) {
    console.error("Usage: fake-collaborator <project> <doc_id> <action> [args...]");
    process.exit(1);
  }
  let identity = await loadStored(baseUrl);
  if (!identity?.csrf || identity.csrf === "placeholder") {
    identity = await discoverAndSaveCsrf(baseUrl, identity!.cookie);
  }
  const fc = new FakeCollaborator(baseUrl, identity);
  await fc.connect(projectId);
  console.log(`Fake collaborator connected. publicId=${fc.publicId}`);

  try {
    switch (action) {
      case "append": {
        const text = process.argv[5] ?? "marker";
        await fc.append(docId, text);
        console.log(`appended: ${JSON.stringify(text)}`);
        break;
      }
      case "insertat": {
        const offset = Number(process.argv[5]);
        const text = process.argv[6] ?? "x";
        await fc.insertAt(docId, offset, text);
        console.log(`inserted at ${offset}: ${JSON.stringify(text)}`);
        break;
      }
      case "set": {
        const text = process.argv[5] ?? "";
        await fc.setText(docId, text);
        console.log(`set content (${text.length} chars)`);
        break;
      }
      case "replace": {
        const oldStr = process.argv[5];
        const newStr = process.argv[6] ?? "";
        const n = await fc.replaceText(docId, oldStr, newStr);
        console.log(`replaced ${n} occurrence(s): ${JSON.stringify(oldStr)} -> ${JSON.stringify(newStr)}`);
        break;
      }
      default:
        console.error(`unknown action: ${action}`);
        process.exit(1);
    }
  } finally {
    fc.disconnect();
  }
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((e) => {
    console.error(e);
    process.exit(1);
  });
}
