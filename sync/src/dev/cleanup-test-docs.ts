// Clean up any leftover leafwright-sync-test-* docs from discovery runs.
import { getServerUrl } from "../config.js";
import { loadStored } from "../connection/cookieStore.js";
import { discoverAndSaveCsrf } from "../connection/http.js";
import { OverleafSocket } from "../connection/socket.js";

async function main(): Promise<void> {
  const base = getServerUrl();
  const projectId = process.argv[2];
  if (!projectId) {
    console.error("Usage: tsx src/dev/cleanup-test-docs.ts <project_id>");
    process.exit(1);
  }
  let identity = await loadStored(base);
  if (!identity?.csrf || identity.csrf === "placeholder") {
    identity = await discoverAndSaveCsrf(base, identity!.cookie);
  }
  const sock = new OverleafSocket(base, projectId, identity);
  await sock.connect();
  const project = sock.joinedProject as any;
  const walk = (folder: any, out: any[] = []): any[] => {
    for (const d of folder.docs ?? []) out.push(d);
    for (const f of folder.folders ?? []) walk(f, out);
    return out;
  };
  const docs = walk(project?.rootFolder?.[0] ?? {});
  const testDocs = docs.filter((d: any) => String(d.name).startsWith("leafwright-sync-test-"));
  console.log(`Found ${testDocs.length} leftover test doc(s)`);
  for (const d of testDocs) {
    console.log(`  Deleting ${d.name} (${d._id})`);
    const res = await fetch(`${base}/project/${projectId}/doc/${d._id}`, {
      method: "DELETE",
      headers: {
        Cookie: identity.cookie,
        "X-CSRF-Token": identity.csrf,
        Accept: "application/json",
        Referer: `${base}/project`,
      },
    });
    console.log(`    -> ${res.status}`);
    await new Promise((r) => setTimeout(r, 500));
  }
  sock.disconnect();
  process.exit(0);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
