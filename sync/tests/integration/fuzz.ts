// Property-based concurrency fuzz (§15).
//
// Daemonizes a fresh leafwright-sync against a throwaway doc, then runs many random
// interleaved edits from BOTH the local file and a fake collaborator (server),
// with random delays to force OT concurrency. After settling, asserts the local
// file EXACTLY equals the server content (convergence + no silent data loss),
// and reports how often the daemon had to resync under concurrency.
//
// Run: npm run build && npx tsx tests/integration/fuzz.ts [iterations]
import { mkdtempSync, writeFileSync, mkdirSync, readFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { getServerUrl } from "../../src/config.js";
import { loadStored } from "../../src/connection/cookieStore.js";
import { discoverAndSaveCsrf, olPostJson, olDelete, listProjects } from "../../src/connection/http.js";
import { OverleafSocket } from "../../src/connection/socket.js";
import { FakeCollaborator } from "../../src/dev/fake-collaborator.js";
import { daemonize, stop, tailLog } from "../../src/daemon/index.js";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

// mulberry32 seeded PRNG for reproducibility
function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const WORDS = ["alpha", "beta", "gamma", "delta", "eps", "zeta", "\u00e9t\u00e9", "\u2615", "test", "foo", "bar"];

async function main(): Promise<void> {
  const iterations = Number(process.argv[2]) || 40;
  const seed = Number(process.argv[3]) || 1337;
  const rand = mulberry32(seed);

  const base = getServerUrl();
  let identity = await loadStored(base);
  if (!identity?.csrf || identity.csrf === "placeholder") {
    identity = await discoverAndSaveCsrf(base, identity!.cookie);
  }
  const projectId = (await listProjects(base, identity)).find((p) => p.name === "CV")!.id;

  // throwaway doc
  const socket = new OverleafSocket(base, projectId, identity);
  await socket.connect();
  const rootFolderId = (socket.joinedProject as any)?.rootFolder?.[0]?._id;
  const docName = `leafwright-sync-fuzz-${Date.now()}.tex`;
  const res = await olPostJson(base, `/project/${projectId}/doc`, { name: docName, parent_folder_id: rootFolderId }, identity);
  const docId = ((await res.json()) as { _id: string })._id;
  socket.disconnect();

  const dir = mkdtempSync(join(tmpdir(), "leafwright-sync-fuzz-"));
  mkdirSync(join(dir, ".leafwright-sync"), { recursive: true });
  writeFileSync(join(dir, ".leafwright-sync", "config.json"), JSON.stringify({
    server: base, project_id: projectId, watch_paths: ["**/*.tex"], debounce_ms: 100,
  }));
  writeFileSync(join(dir, docName), "", "utf-8");

  const d = await daemonize(dir);
  if (!d.ok) throw new Error("daemonize failed");
  await sleep(2500);

  const fc = new FakeCollaborator(base, identity);
  await fc.connect(projectId);

  for (let i = 0; i < iterations; i++) {
    const pick = Math.floor(rand() * 5);
    try {
      if (pick === 0) {
        await fc.append(docId, `\n% R${i}-${WORDS[Math.floor(rand() * WORDS.length)]}`);
      } else if (pick === 1) {
        const cur = readFileSync(join(dir, docName), "utf-8");
        const pos = Math.floor(rand() * (cur.length + 1));
        writeFileSync(join(dir, docName), cur.slice(0, pos) + ` L${i}-${WORDS[Math.floor(rand() * WORDS.length)]} ` + cur.slice(pos), "utf-8");
      } else if (pick === 2) {
        const cur = readFileSync(join(dir, docName), "utf-8");
        if (cur.length > 5) {
          const start = Math.floor(rand() * (cur.length - 1));
          const len = Math.floor(rand() * Math.min(cur.length - start, 20)) + 1;
          writeFileSync(join(dir, docName), cur.slice(0, start) + cur.slice(start + len), "utf-8");
        }
      } else if (pick === 3) {
        const cur = readFileSync(join(dir, docName), "utf-8");
        const pos = Math.floor(rand() * (cur.length + 1));
        await fc.insertAt(docId, pos, `${WORDS[Math.floor(rand() * WORDS.length)]}@`);
      } else {
        const cur = readFileSync(join(dir, docName), "utf-8");
        if (cur.length > 3) {
          const start = Math.floor(rand() * (cur.length - 1));
          const end = Math.min(cur.length, start + 1 + Math.floor(rand() * 10));
          await fc.deleteRange(docId, start, end);
        }
      }
    } catch (err) {
      console.log(`iteration ${i} (pick ${pick}) errored: ${(err as Error).message}`);
    }
    await sleep(30 + Math.floor(rand() * 250));
  }
  fc.disconnect();

  // settle, then DEFINITIVE verification
  await sleep(3000);
  const localText = readFileSync(join(dir, docName), "utf-8");
  const fc2 = new FakeCollaborator(base, identity);
  await fc2.connect(projectId);
  const server = await fc2.readDoc(docId);
  fc2.disconnect();

  const converged = localText === server.text;
  const log = tailLog(dir, 2000);
  const concurrentResyncs = (log.match(/Concurrent op/g) ?? []).length;
  const versionGaps = (log.match(/Version gap/g) ?? []).length;
  const hashMismatches = (log.match(/Hash mismatch/g) ?? []).length;
  const crash = /Fatal|exhausted reconnect/g.test(log);
  // Server rejection of our applyOtUpdate (invalid hash/version) + the
  // resulting forced disconnect is a HARD failure: it means the daemon's
  // optimistic shadow diverged from the server and ops were rejected.
  const serverRejections = (log.match(/otUpdateError/g) ?? []).length;
  const forcedDisconnects = (log.match(/server sent disconnect frame/g) ?? []).length;

  console.log(`\niterations=${iterations} seed=${seed}`);
  console.log(`local length=${localText.length} server length=${server.text.length}`);
  console.log(`converged (local === server): ${converged}`);
  console.log(`concurrent-op resyncs: ${concurrentResyncs}, version-gap resyncs: ${versionGaps}, hash mismatches: ${hashMismatches}`);
  console.log(`server op rejections: ${serverRejections}, forced disconnects: ${forcedDisconnects}`);
  console.log(`daemon crashed: ${crash}`);

  // cleanup
  await stop(dir);
  try { await olDelete(base, `/project/${projectId}/doc/${docId}`, identity); } catch { /* ignore */ }
  rmSync(dir, { recursive: true, force: true });

  if (!converged || crash || serverRejections > 0 || forcedDisconnects > 0) {
    console.log("FUZZ FAILED");
    process.exit(1);
  }
  console.log("FUZZ PASSED");
}

main().catch((e) => { console.error(e); process.exit(1); });
