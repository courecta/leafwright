// Spawn a Chrome window pointed at Overleaf, wait for the user to land on
// the dashboard, then read the session cookie via CDP.
// Ported from overleaf-mcp (AGPL-3.0-or-later).

import { promises as fs, constants } from "node:fs";
import { spawn, type ChildProcess } from "node:child_process";
import path from "node:path";
import { logger } from "../logger.js";
import { CdpClient } from "./cdp.js";
import { findChrome } from "./chromeFinder.js";
import { pasteCookie, shouldPaste } from "./pasteLogin.js";
import { configDir, getBrowserPath, isInsecure } from "../config.js";

interface Cookie {
  name: string;
  value: string;
  domain?: string;
}

export function profileDir(): string {
  return path.join(configDir, "chrome-profile");
}

async function readDevToolsPort(profile: string, deadline: number): Promise<{ port: number; path: string }> {
  const file = path.join(profile, "DevToolsActivePort");
  while (Date.now() < deadline) {
    try {
      const txt = await fs.readFile(file, "utf8");
      const [portLine, pathLine] = txt.trim().split("\n");
      const port = Number(portLine);
      if (port > 0 && pathLine) return { port, path: pathLine };
    } catch {
      // not written yet
    }
    await new Promise((r) => setTimeout(r, 50));
  }
  const lockMsg = isWsl()
    ? `This often happens in WSL when Chrome is already running on Windows. ` +
      `Close all Chrome windows on Windows, then retry. ` +
      `The SingletonLock in the profile directory points to a Windows host.`
    : `Ensure no other Chrome instance is using this profile.`;
  throw new Error(
    `Browser auth setup failed: Chrome was spawned but did not open its DevTools port within timeout. ` +
      `${lockMsg} Profile dir: ${profile}`,
  );
}

function isWsl(): boolean {
  try {
    const os = require("node:fs").readFileSync("/proc/version", "utf-8").toLowerCase();
    return os.includes("microsoft") || os.includes("wsl");
  } catch {
    return false;
  }
}

function chromeFlags(profile: string): string[] {
  const flags = [
    "--remote-debugging-port=0",
    `--user-data-dir=${profile}`,
    "--no-first-run",
    "--no-default-browser-check",
    "--no-service-autorun",
    "--disable-features=AutofillServerCommunication,OptimizationHints,MediaRouter",
    "--password-store=basic",
    "--use-mock-keychain",
    "--new-window",
    "--disk-cache-size=10000000",
  ];
  if (isInsecure()) flags.push("--ignore-certificate-errors");
  if (isWsl()) {
    flags.push("--no-sandbox", "--disable-gpu");
  }
  flags.push("about:blank");
  return flags;
}

async function waitForDashboard(
  cdp: CdpClient,
  sessionId: string,
  baseUrl: string,
  child: ChildProcess,
  timeoutMs: number,
): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  const loginPath = new URL("/project", baseUrl).pathname;
  while (Date.now() < deadline) {
    if (child.exitCode !== null || cdp.isClosed()) {
      throw new Error("Chrome window closed before login completed");
    }
    try {
      const res = await cdp.send<{ result: { value?: string } }>(
        "Runtime.evaluate",
        { expression: "location.pathname", returnByValue: true },
        sessionId,
        5_000,
      );
      const pathname = res.result?.value;
      if (typeof pathname === "string" && new RegExp(`^${loginPath}(/|$)`).test(pathname)) {
        return;
      }
    } catch (err) {
      logger.debug(`waitForDashboard: ${(err as Error).message}`);
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`Login did not complete within ${Math.round(timeoutMs / 1000)}s`);
}

/**
 * Sign in to Overleaf and return a Cookie header: through a browser window when
 * this machine can open one, otherwise by pasting the session cookie (see pasteLogin).
 */
export async function signIn(baseUrl: string): Promise<string> {
  if (await shouldPaste()) return pasteCookie(baseUrl);
  console.log("  Opening your browser to sign in...");
  return captureCookie(baseUrl);
}

export async function captureCookie(baseUrl: string, timeoutMs = 5 * 60_000): Promise<string> {
  const chromePath = await findChrome(getBrowserPath());
  const profile = process.env.OL_CHROME_PROFILE || profileDir();
  await fs.mkdir(profile, { recursive: true });
  await fs.rm(path.join(profile, "DevToolsActivePort"), { force: true });

  if (isWsl()) {
    const lockFile = path.join(profile, "SingletonLock");
    try {
      await fs.access(lockFile, constants.F_OK);
      logger.warn(`Chrome profile is locked (Chrome may be running on Windows). Close Windows Chrome first, or set OL_CHROME_PROFILE to a different path. Profile: ${profile}`);
    } catch {
      // lock file doesn't exist — good
    }
    for (const stale of ["SingletonLock", "SingletonCookie", "SingletonSocket"]) {
      await fs.rm(path.join(profile, stale), { force: true }).catch(() => undefined);
    }
  }

  const args = chromeFlags(profile);
  logger.info(`launching ${chromePath} (profile=${profile})`);
  const child = spawn(chromePath, args, { stdio: "ignore", detached: false });

  let earlyExitErr: Error | null = null;
  child.once("exit", (code, signal) => {
    if (code !== 0 && code !== null) {
      earlyExitErr = new Error(`Chrome exited (code=${code}, signal=${signal ?? "none"})`);
    }
  });

  const portDeadline = Date.now() + 10_000;
  let cdp: CdpClient | null = null;
  try {
    const { port, path: browserWsPath } = await readDevToolsPort(profile, portDeadline);
    if (earlyExitErr) throw earlyExitErr;
    const browserWsUrl = `ws://127.0.0.1:${port}${browserWsPath}`;
    cdp = await CdpClient.connect(browserWsUrl);

    const targets = await cdp.send<{ targetInfos: Array<{ targetId: string; type: string }> }>(
      "Target.getTargets",
    );
    const pageTarget = targets.targetInfos.find((t) => t.type === "page");
    if (!pageTarget) throw new Error("Chrome opened without a page target");
    const targetId = pageTarget.targetId;
    const attached = await cdp.send<{ sessionId: string }>("Target.attachToTarget", {
      targetId,
      flatten: true,
    });
    const sessionId = attached.sessionId;

    await cdp.send("Page.enable", {}, sessionId);
    await cdp.send("Network.enable", {}, sessionId);
    await cdp.send("Page.navigate", { url: `${baseUrl}/project` }, sessionId);

    await waitForDashboard(cdp, sessionId, baseUrl, child, timeoutMs);

    const cookieRes = await cdp.send<{ cookies: Cookie[] }>(
      "Network.getCookies",
      { urls: [baseUrl] },
      sessionId,
    );
    const cookies = cookieRes.cookies ?? [];
    if (!cookies.some((c) => c.name === "overleaf_session2")) {
      throw new Error("captured page but no overleaf_session2 cookie present");
    }
    return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  } finally {
    if (cdp) cdp.close();
    if (child.exitCode === null) {
      try { child.kill("SIGTERM"); } catch { /* ignore */ }
    }
  }
}
