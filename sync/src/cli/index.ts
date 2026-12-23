#!/usr/bin/env node

import { existsSync, mkdirSync, writeFileSync, readFileSync } from "node:fs";
import { resolve, join } from "node:path";
import { homedir } from "node:os";
import { createInterface } from "node:readline";
import { getServerUrl, loadProjectConfig, stateDir, CONFIG_DIR, CONFIG_FILE } from "../config.js";
import { logger } from "../logger.js";
import { startDaemon, daemonize, stop as stopDaemon, status as daemonStatus, tailLog, type DaemonConfig } from "../daemon/index.js";
import { loadStored } from "../connection/cookieStore.js";
import { ensureSocketForProject, joinDoc, leaveDoc, disconnectActive, decodePackedUtf8, type ConnectionStatus } from "../connection/socket.js";
import { signIn } from "../connection/browserLogin.js";
import { discoverAndSaveCsrf, listProjects, getAccountEmail, olGet, asJson } from "../connection/http.js";
import { joinFresh } from "../sync_engine/fresh_join.js";
import { flattenTree } from "../connection/projectTypes.js";
import { buildComments, parseThreads, type ReviewComment } from "../review/comments.js";
import { OverleafAuthError } from "../connection/errors.js";
import { cmdTui } from "../tui/index.js";
import * as registry from "../registry.js";
import { IGNORE_FILE, IGNORE_TEMPLATE } from "../watcher/ignore.js";

interface CliArgs {
  command: string;
  args: string[];
  flags: Record<string, string | boolean>;
}

let currentDaemon: Awaited<ReturnType<typeof startDaemon>> | null = null;

function parseArgs(argv: string[]): CliArgs {
  const args: string[] = [];
  const flags: Record<string, string | boolean> = {};
  let command = "";

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!command) {
      command = arg;
    } else if (arg.startsWith("--")) {
      const eq = arg.indexOf("=");
      if (eq > 0) {
        flags[arg.slice(2, eq)] = arg.slice(eq + 1);
      } else {
        flags[arg.slice(2)] = true;
      }
    } else {
      args.push(arg);
    }
  }

  return { command, args, flags };
}

function ask(question: string): Promise<string> {
  const rl = createInterface({ input: process.stdin, output: process.stdout });
  return new Promise((resolve) => {
    rl.question(question, (ans) => {
      rl.close();
      resolve(ans.trim());
    });
  });
}

/** Sign in (browser window, or a pasted cookie on a headless machine) and store the session. */
async function freshSession(server: string) {
  const cookie = await signIn(server);
  try {
    return await discoverAndSaveCsrf(server, cookie);
  } catch (err) {
    if (err instanceof OverleafAuthError) {
      throw new Error("Overleaf didn't accept that session (expired, or copied incompletely). Sign in and copy it again.");
    }
    throw err;
  }
}

/** `leafwright-sync login`: sign in again, replacing any stored session (e.g. after it expired). */
async function cmdLogin(): Promise<void> {
  const server = getServerUrl();
  console.log(`leafwright-sync login: ${server}`);
  const identity = await freshSession(server);
  const email = await getAccountEmail(server, identity).catch(() => "");
  console.log(`  Signed in${email ? ` as ${email}` : ""}. Paused syncs resume within seconds.`);
}

async function cmdInit(localDir: string, explicitProjectId?: string): Promise<void> {
  const dir = resolve(localDir);
  const configPath = join(dir, CONFIG_DIR, CONFIG_FILE);

  if (existsSync(configPath)) {
    logger.error(`Config already exists at ${configPath}. Use 'leafwright-sync start' to begin syncing.`);
    process.exit(1);
  }

  const server = getServerUrl();
  console.log(`leafwright-sync init: ${dir}`);
  console.log(`  Server: ${server}`);

  // 1) Ensure a valid session (browser login if none stored).
  let identity = await loadStored(server);
  if (!identity) {
    console.log("  No stored Overleaf session.");
    identity = await freshSession(server);
    console.log("  Signed in.");
  } else if (!identity.csrf || identity.csrf === "placeholder") {
    identity = await discoverAndSaveCsrf(server, identity.cookie);
  }

  // 2) Resolve the project id: explicit arg, or interactive picker.
  let projectId = explicitProjectId;
  if (!projectId) {
    let projects: Awaited<ReturnType<typeof listProjects>> = [];
    try {
      projects = await listProjects(server, identity);
    } catch (err) {
      if (err instanceof OverleafAuthError) {
        console.log("  Stored session expired: sign in again.");
        identity = await freshSession(server);
        console.log("  Signed in.");
        projects = await listProjects(server, identity);
      } else throw err;
    }
    if (projects.length === 0) {
      console.log("  No projects found for this account.");
      projectId = (await ask("  Paste a project id (or Enter to abort): ")) || "";
      if (!projectId) process.exit(0);
    } else {
      console.log("  Projects:");
      projects.forEach((p, i) => console.log(`    [${i + 1}] ${p.name}  (${p.id})`));
      const sel = await ask(`  Select project [1-${projects.length}] or paste an id: `);
      const n = Number(sel);
      if (Number.isInteger(n) && n >= 1 && n <= projects.length) {
        projectId = projects[n - 1].id;
      } else if (sel) {
        projectId = sel;
      } else {
        process.exit(0);
      }
    }
  }

  mkdirSync(join(dir, CONFIG_DIR), { recursive: true });
  const config = {
    server,
    project_id: projectId,
    watch_paths: ["**/*.tex", "**/*.bib"],
    debounce_ms: 400,
    cookie_path: "",
  };
  writeFileSync(configPath, JSON.stringify(config, null, 2), "utf-8");
  registry.addProject(dir);
  console.log(`  Wrote ${configPath}`);
  const ignorePath = join(dir, IGNORE_FILE);
  if (!existsSync(ignorePath)) {
    writeFileSync(ignorePath, IGNORE_TEMPLATE, "utf-8");
    console.log(`  Wrote ${ignorePath} (edit it to keep local files out of Overleaf)`);
  }
  console.log("  Done. Run 'leafwright-sync start' (from anywhere) or 'leafwright-sync start --daemonize' to begin syncing.");
}

function sanitizeForPath(name: string): string {
  // Keep it filesystem-friendly: lower-ish, no slashes, no leading dots.
  let s = name.trim().replace(/[\/\\]+/g, "-").replace(/[^a-zA-Z0-9._-]+/g, "-").replace(/^-+|-+$/g, "");
  if (!s || s === "." || s === "..") s = "project";
  // Cap length to avoid ENAMETOOLONG.
  if (s.length > 80) s = s.slice(0, 80).replace(/-+$/g, "");
  return s;
}

async function deriveAccountHome(server: string, identity: { cookie: string; csrf: string }): Promise<string> {
  let email = "";
  try {
    email = await getAccountEmail(server, identity as unknown as Parameters<typeof getAccountEmail>[1]);
  } catch {
    /* ignore — fallback below */
  }
  const localPart = email ? email.split("@")[0] : "";
  const baseName = localPart ? sanitizeForPath(localPart) : sanitizeForPath(new URL(server).host);
  return join(homedir(), `overleaf-${baseName}`);
}

async function cmdClone(projectQuery?: string, explicitDir?: string): Promise<void> {
  const server = getServerUrl();

  // Ensure auth (browser login if needed).
  let identity = await loadStored(server);
  if (!identity) {
    console.log("  No stored Overleaf session.");
    identity = await freshSession(server);
    console.log("  Signed in.");
  } else if (!identity.csrf || identity.csrf === "placeholder") {
    identity = await discoverAndSaveCsrf(server, identity.cookie);
  }

  // Resolve project (by id or name, or interactive picker).
  let projects: Awaited<ReturnType<typeof listProjects>> = [];
  try {
    projects = await listProjects(server, identity);
  } catch (err) {
    if (err instanceof OverleafAuthError) {
      console.log("  Stored session expired: sign in again.");
      identity = await freshSession(server);
      console.log("  Signed in.");
      projects = await listProjects(server, identity);
    } else throw err;
  }
  let project: { id: string; name: string } | undefined;
  if (projectQuery) {
    project = projects.find((p) => p.id === projectQuery) ?? projects.find((p) => p.name === projectQuery);
    if (!project) {
      logger.error(`No project matching '${projectQuery}'. Use 'leafwright-sync clone' with no args to pick interactively.`);
      process.exit(1);
    }
  } else if (projects.length === 0) {
    const id = (await ask("  Paste a project id (or Enter to abort): ")).trim();
    if (!id) process.exit(0);
    const found = projects.find((p) => p.id === id);
    project = found ?? { id, name: sanitizeForPath(id.slice(0, 8)) };
  } else {
    console.log("  Projects:");
    projects.forEach((p, i) => console.log(`    [${i + 1}] ${p.name}  (${p.id})`));
    const sel = await ask(`  Select project [1-${projects.length}] or paste an id: `);
    const n = Number(sel);
    if (Number.isInteger(n) && n >= 1 && n <= projects.length) project = projects[n - 1];
    else if (sel) project = projects.find((p) => p.id === sel) ?? { id: sel, name: sanitizeForPath(sel.slice(0, 8)) };
    else process.exit(0);
  }

  // Determine target directory: explicit --dir / positional, or derived home.
  let targetDir: string;
  if (explicitDir) {
    targetDir = resolve(explicitDir);
  } else {
    const home = await deriveAccountHome(server, identity);
    targetDir = join(home, sanitizeForPath(project.name));
  }

  // Delegate to init (which writes config and registers). Reuse its logic.
  console.log(`  Cloning '${project.name}' → ${targetDir}`);
  await cmdInit(targetDir, project.id);
}

async function cmdStart(localDir: string, daemonizeFlag: boolean): Promise<void> {
  const dir = resolve(localDir);
  const config = loadProjectConfig(dir);

  if (!config.project_id) {
    logger.error("project_id not set in .leafwright-sync/config.json. Run 'leafwright-sync init' first.");
    process.exit(1);
  }

  const daemonConfig: DaemonConfig = {
    server: config.server || getServerUrl(),
    project_id: config.project_id,
    watch_dir: dir,
    watch_globs: config.watch_paths || ["**/*.tex", "**/*.bib"],
    debounce_ms: config.debounce_ms || 400,
  };

  if (daemonizeFlag) {
    const res = await daemonize(dir);
    if (res.ok) {
      logger.info(`Daemon running in background (PID ${res.pid}).`);
      logger.info(`Log: ${resolve(dir, CONFIG_DIR, "daemon.log")}`);
    } else {
      logger.error(`Daemon failed to become ready (PID ${res.pid}). Check the log.`);
      process.exit(1);
    }
    return;
  }

  currentDaemon = await startDaemon(daemonConfig);

  const shutdown = async () => {
    logger.info("Shutting down...");
    if (currentDaemon) {
      await currentDaemon.stop();
      currentDaemon = null;
    }
    process.exit(0);
  };

  process.on("SIGINT", shutdown);
  process.on("SIGTERM", shutdown);
}

async function cmdStop(localDir: string): Promise<void> {
  await stopDaemon(resolve(localDir));
}

async function cmdStatus(localDir: string): Promise<void> {
  const dir = resolve(localDir);
  const st = daemonStatus(dir);
  console.log(`leafwright-sync status: ${dir}`);
  if (st.running) {
    console.log(`  Daemon: RUNNING (PID ${st.pid})`);
  } else {
    console.log(`  Daemon: not running${st.pid ? ` (stale PID ${st.pid})` : ""}`);
  }

  // Per-file sync state from the daemon's status snapshot.
  try {
    const status = JSON.parse(readFileSync(join(dir, CONFIG_DIR, "status.json"), "utf-8")) as {
      docs: Array<{ name: string; state: string; version: number; localPath?: string }>;
      updatedAt: number;
      connection?: ConnectionStatus;
    };
    if (st.running && status.connection && status.connection.state !== "connected") {
      const since = new Date(status.connection.since ?? status.updatedAt).toISOString();
      console.log(status.connection.state === "signed_out"
        ? `  NOT SYNCING since ${since}: the Overleaf sign-in expired. Run 'leafwright-sync login'.`
        : `  NOT SYNCING since ${since}: disconnected from Overleaf, reconnecting.`);
    }
    console.log("");
    console.log("  Documents:");
    for (const d of status.docs) {
      console.log(`    ${d.name}  [${d.state}]  v${d.version}`);
    }
    const age = Date.now() - status.updatedAt;
    console.log(`    (status snapshot ${Math.round(age / 1000)}s ago)`);
  } catch {
    /* no status snapshot yet */
  }

  console.log("");
  console.log("  Recent log:");
  console.log(st.logTail.split("\n").map((l) => "    " + l).join("\n") || "    (empty)");
}

async function cmdLog(localDir: string, n: number): Promise<void> {
  const dir = resolve(localDir);
  console.log(tailLog(dir, n));
}

async function cmdDoctor(localDir: string): Promise<void> {
  const dir = resolve(localDir);
  console.log("leafwright-sync doctor");

  const config = loadProjectConfig(dir);
  const server = config.server || getServerUrl();
  console.log(`  Config: OK (server=${server}, project=${config.project_id})`);

  const identity = await loadStored(server);
  if (!identity) {
    console.log(`  Auth: FAIL - no stored session for ${server}. Run 'leafwright-sync login'.`);
    process.exit(1);
  }
  console.log("  Auth: OK (stored session)");

  try {
    const socket = await ensureSocketForProject(server, config.project_id, identity);
    console.log(`  Socket: OK (publicId=${socket.publicId})`);
    const rootFolder = socket.joinedProject?.rootFolder?.[0];
    if (rootFolder && rootFolder.docs.length > 0) {
      const doc = rootFolder.docs[0];
      const r = await joinDoc(doc._id);
      console.log(`  joinDoc: OK (${doc.name}, v${r.version})`);
    } else {
      console.log("  joinDoc: no docs in project to smoke-test");
    }
    disconnectActive();
    console.log("doctor: all checks passed.");
  } catch (err) {
    console.log(`  FAIL: ${(err as Error).message}`);
    process.exit(1);
  }
}

/**
 * The project's review comments: file, line, the commented text and the thread.
 * Read-only; a second connection, so it works while the daemon runs.
 */
async function cmdComments(localDir: string, asJsonOut: boolean, includeResolved: boolean): Promise<void> {
  const dir = resolve(localDir);
  const config = loadProjectConfig(dir);
  const server = config.server || getServerUrl();
  const identity = await loadStored(server);
  if (!identity) {
    logger.error(`No stored session for ${server}. Run 'leafwright-sync login' first.`);
    process.exit(1);
  }
  let comments: ReviewComment[];
  try {
    const socket = await ensureSocketForProject(server, config.project_id, identity);
    const root = socket.joinedProject?.rootFolder?.[0];
    const docs: Array<{ path: string; content: string; ranges: unknown }> = [];
    for (const entity of root ? flattenTree(root) : []) {
      if (entity.kind !== "doc") continue;
      const r = await joinFresh(joinDoc, entity._id, entity.path, null);
      docs.push({ path: entity.path, content: r.docLines.join("\n"), ranges: r.ranges });
      await leaveDoc(entity._id).catch(() => undefined);
    }
    const threads = parseThreads(await asJson(await olGet(server, `/project/${config.project_id}/threads`, identity)));
    comments = buildComments(docs, threads, { includeResolved, decode: decodePackedUtf8 });
  } finally {
    disconnectActive();
  }
  if (asJsonOut) {
    console.log(JSON.stringify({ project_id: config.project_id, comments }, null, 2));
    return;
  }
  if (comments.length === 0) {
    console.log("No open comments.");
    return;
  }
  for (const c of comments) {
    console.log(`${c.path}:${c.line}${c.resolved ? " (resolved)" : ""}  "${c.quote}"`);
    for (const m of c.messages) console.log(`    ${m.author}: ${m.content}`);
  }
}

function resolveTargetDirs(rawDir: string | undefined, flags: CliArgs["flags"]): string[] {
  const wantAll = flags["all"] === true || rawDir === undefined;
  if (!wantAll) {
    stateDir(resolve(rawDir!)); // moves an old `.olsync` folder to the new name
    return [resolve(rawDir!)];
  }
  const all = registry.listProjects();
  for (const d of all) stateDir(d);
  if (all.length === 0) {
    logger.error("No projects registered — run 'leafwright-sync init <dir>' first.");
    process.exit(1);
  }
  return all;
}

async function main(): Promise<void> {
  const { command, args, flags } = parseArgs(process.argv.slice(2));
  const rawDir = args[0] as string | undefined;
  const dir = rawDir ? resolve(rawDir) : ".";
  stateDir(dir); // moves an old `.olsync` folder to the new name
  const daemonizeFlag = flags["daemonize"] === true;
  const logN = typeof flags["lines"] === "string" ? Number(flags["lines"]) || 20 : 20;

  switch (command) {
    case "init":
      await cmdInit(dir, args[1]);
      break;
    case "login":
      await cmdLogin();
      break;
    case "clone": {
      // `leafwright-sync clone [project] [dir]` — project can be name or id; dir optional.
      // No bulk clone: one project per invocation.
      const q = args[0] as string | undefined;
      // Support `leafwright-sync clone --dir <path> <project>` style as well.
      const dirFlag = typeof flags["dir"] === "string" ? (flags["dir"] as string) : undefined;
      const positionalDir = args[1] as string | undefined;
      await cmdClone(q, dirFlag ?? positionalDir);
      break;
    }
    case "start": {
      const dirs = resolveTargetDirs(rawDir, flags);
      // Multiple dirs only make sense as background daemons.
      const bg = daemonizeFlag || dirs.length > 1;
      for (const d of dirs) await cmdStart(d, bg);
      break;
    }
    case "stop": {
      const dirs = resolveTargetDirs(rawDir, flags);
      for (const d of dirs) await cmdStop(d);
      break;
    }
    case "status": {
      const dirs = resolveTargetDirs(rawDir, flags);
      for (const d of dirs) await cmdStatus(d);
      break;
    }
    case "log": {
      const dirs = resolveTargetDirs(rawDir, flags);
      for (const d of dirs) await cmdLog(d, logN);
      break;
    }
    case "doctor":
      await cmdDoctor(dir);
      break;
    case "comments":
      await cmdComments(dir, flags["json"] === true, flags["resolved"] === true);
      break;
    case "tui": {
      // No dir given: if cwd is a project use it, otherwise pick the sole
      // registered project (if exactly one) so `leafwright-sync tui` from anywhere works.
      let tuiDir = dir;
      if (!rawDir) {
        const all = registry.listProjects();
        const cwdHasConfig = existsSync(join(dir, ".leafwright-sync", "config.json"));
        if (!cwdHasConfig && all.length === 1) tuiDir = all[0];
        else if (!cwdHasConfig && all.length > 1) {
          logger.error("Multiple projects registered — pass a directory to 'leafwright-sync tui <dir>'.");
          process.exit(1);
        }
      }
      await cmdTui(tuiDir, flags["render"] === true);
      break;
    }
    case "":
    case "help":
    case "--help":
    case "-h":
      console.log(`leafwright-sync - headless real-time sync daemon for Overleaf

Usage:
  leafwright-sync init <local-dir>         Initialize a directory for syncing
  leafwright-sync login                    Sign in again (no browser here: paste the session cookie)
  leafwright-sync clone [project] [dir]    Clone a project into ~/overleaf-<user>/<name> (per-project, no bulk)
    --dir <path>                   Override target directory
  leafwright-sync start [--daemonize] [--all]  Start the daemon (no dir = all registered projects)
  leafwright-sync stop [--all]             Stop the daemon(s) (no dir = all)
  leafwright-sync status [--all]           Show daemon + per-file sync state
  leafwright-sync log [--lines=N] [--all]  Tail the daemon log(s)
  leafwright-sync doctor                   Run connectivity + auth checks
  leafwright-sync comments [--json] [--resolved]  List review comments: file, line, text, thread
  leafwright-sync tui                      Open a tmux workspace: file tree + editor + agent
`);
      break;
    default:
      logger.error(`Unknown command: ${command}`);
      process.exit(1);
  }
}

main().catch((err) => {
  logger.error(`Fatal: ${err.message}`);
  process.exit(1);
});
