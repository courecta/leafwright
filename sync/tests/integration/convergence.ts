// Concurrency convergence test (§15).
//
// Daemonizes a fresh leafwright-sync instance against a throwaway doc, then interleaves
// local-file edits with fake-collaborator (server) edits so the OT state machine
// must transform concurrent ops. Asserts that after settling, the local file and
// the server converge to identical text.
//
// Run:  npm run build && npx tsx tests/integration/convergence.ts

import { mkdtempSync, writeFileSync, readFileSync, mkdirSync, rmSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { getServerUrl } from "../../src/config.js";
import { loadStored } from "../../src/connection/cookieStore.js";
import { discoverAndSaveCsrf, olPostJson, olDelete, listProjects } from "../../src/connection/http.js";
import { OverleafSocket } from "../../src/connection/socket.js";
import { FakeCollaborator } from "../../src/dev/fake-collaborator.js";
import { daemonize, stop, status } from "../../src/daemon/index.js";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function main(): Promise<void> {
  const base = getServerUrl();
  let identity = await loadStored(base);
  if (!identity?.csrf || identity.csrf === "placeholder") {
    identity = await discoverAndSaveCsrf(base, identity!.cookie);
  }

  // 1) Create a throwaway doc.
  const projects = await listProjects(base, identity);
  const project = projects.find((p) => p.name === "CV");
  if (!project) throw new Error("CV project not found");
  const projectId = project.id;

  const socket = new OverleafSocket(base, projectId, identity);
  await socket.connect();
  const rootFolderId = (socket.joinedProject as any)?.rootFolder?.[0]?._id;
  const docName = `leafwright-sync-conv-${Date.now()}.tex`;
  const createdRes = await olPostJson(base, `/project/${projectId}/doc`, { name: docName, parent_folder_id: rootFolderId }, identity);
  if (!createdRes.ok) throw new Error("create doc failed");
  const createdBody = (await createdRes.json()) as { _id: string };
  const docId = createdBody._id;
  socket.disconnect();

  // 2) Set up a fresh local dir with the doc, config, and daemonized leafwright-sync.
  const dir = mkdtempSync(join(tmpdir(), "leafwright-sync-conv-"));
  mkdirSync(join(dir, ".leafwright-sync"), { recursive: true });
  writeFileSync(join(dir, ".leafwright-sync", "config.json"), JSON.stringify({
    server: base,
    project_id: projectId,
    watch_paths: ["**/*.tex"],
    debounce_ms: 200,
  }));
  const initialFc = new FakeCollaborator(base, identity);
  await initialFc.connect(projectId);
  const initial = (await initialFc.readDoc(docId)).text;
  initialFc.disconnect();
  writeFileSync(join(dir, docName), initial, "utf-8");

  const daemonRes = await daemonize(dir);
  if (!daemonRes.ok) throw new Error("daemonize failed");
  await sleep(2500);

  // 3) Interleave local + remote edits.
  const fc = new FakeCollaborator(base, identity);
  await fc.connect(projectId);

  const ROUNDS = 5;
  for (let r = 0; r < ROUNDS; r++) {
    // remote edit first
    await fc.append(docId, `\n% remote-round-${r}`);
    await sleep(120);
    // then a local edit while the remote op may still be in flight
    const cur = readFileSync(join(dir, docName), "utf-8");
    writeFileSync(join(dir, docName), cur + `\n% local-round-${r}`, "utf-8");
    await sleep(300); // debounce + ack
  }
  fc.disconnect();

  // 4) Settle, then assert convergence.
  await sleep(2500);
  const localText = readFileSync(join(dir, docName), "utf-8");
  const fc2 = new FakeCollaborator(base, identity);
  await fc2.connect(projectId);
  const server = await fc2.readDoc(docId);
  fc2.disconnect();

  // CONTENT COMPLETENESS: every marker from every round must survive on BOTH
  // sides. Equality alone is unsound — if the daemon's remote-pull race erases
  // a marker on both ends, local === server still holds while content is lost.
  const markers: string[] = [];
  for (let r = 0; r < ROUNDS; r++) {
    markers.push(`remote-round-${r}`, `local-round-${r}`);
  }
  const missingLocal = markers.filter((m) => !localText.includes(m));
  const missingServer = markers.filter((m) => !server.text.includes(m));
  const localOk = missingLocal.length === 0;
  const converged = localText === server.text;

  console.log(`\nmarkers present: ${markers.length - missingLocal.length}/${markers.length}`);
  if (missingLocal.length) console.log(`  missing local: ${missingLocal.join(", ")}`);
  console.log(`converged (local === server): ${converged}`);
  console.log(`local length: ${localText.length}, server length: ${server.text.length}`);
  if (!converged) {
    // diff hint
    for (let i = 0; i < Math.min(localText.length, server.text.length); i++) {
      if (localText[i] !== server.text[i]) {
        console.log(`first divergence at ${i}: local=${JSON.stringify(localText.slice(i, i + 40))} server=${JSON.stringify(server.text.slice(i, i + 40))}`);
        break;
      }
    }
  }

  // 5) Cleanup.
  await stop(dir);
  try {
    await olDelete(base, `/project/${projectId}/doc/${docId}`, identity);
  } catch { /* ignore */ }
  rmSync(dir, { recursive: true, force: true });

  if (!localOk || !converged) {
    console.log("CONVERGENCE TEST FAILED");
    process.exit(1);
  }
  console.log("CONVERGENCE TEST PASSED");
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
