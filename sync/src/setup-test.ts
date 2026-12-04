// Quick setup: fetch Overleaf doc content to local files for daemon testing.
import { resolve } from "node:path";
import { writeFileSync, mkdirSync } from "node:fs";
import { getServerUrl } from "./config.js";
import { loadStored } from "./connection/cookieStore.js";
import { discoverAndSaveCsrf } from "./connection/http.js";
import { ensureSocketForProject, joinDoc, disconnectActive } from "./connection/socket.js";
import { flattenTree } from "./connection/projectTypes.js";

async function main() {
  const serverUrl = getServerUrl();
  const projectId = process.argv[2];
  const outDir = process.argv[3] || "/tmp/leafwright-sync-test";

  if (!projectId) {
    console.error("Usage: tsx src/setup-test.ts <project_id> [output_dir]");
    process.exit(1);
  }

  let identity = await loadStored(serverUrl);
  if (!identity?.csrf || identity.csrf === "placeholder") {
    identity = await discoverAndSaveCsrf(serverUrl, identity!.cookie);
  }

  const socket = await ensureSocketForProject(serverUrl, projectId, identity);
  const project = socket.joinedProject;
  if (!project) throw new Error("No project entity");

  const rootFolder = project.rootFolder[0];
  if (!rootFolder) throw new Error("No root folder");

  const all = flattenTree(rootFolder);
  const docs = all.filter((e) => e.kind === "doc");

  mkdirSync(outDir, { recursive: true });

  for (const doc of docs) {
    const result = await joinDoc(doc._id);
    const content = result.docLines.join("\n");
    const filePath = resolve(outDir, doc.name);
    writeFileSync(filePath, content, "utf-8");
    console.log(`Saved: ${doc.name} (${content.length} chars) → ${filePath}`);
  }

  disconnectActive();
  console.log(`\n${docs.length} file(s) saved to ${outDir}`);
  console.log(`Now run: leafwright-sync start ${outDir}`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
