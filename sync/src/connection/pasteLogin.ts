// Sign in without a browser on this machine: the user signs in to Overleaf in a
// browser anywhere, copies the session cookie, and pastes it at a hidden prompt.
// Used on headless servers (no display, no Chrome) or when OL_LOGIN=paste.

import { findChrome } from "./chromeFinder.js";
import { getBrowserPath } from "../config.js";
import { readFileSync } from "node:fs";

function isWsl(): boolean {
  try {
    return /microsoft|wsl/i.test(readFileSync("/proc/version", "utf-8"));
  } catch {
    return false;
  }
}

const COOKIE = "overleaf_session2";

/** A Cookie header from what the user pasted: the bare value, `name=value`, or a whole header. */
export function normalizeCookie(raw: string): string {
  let s = raw.replace(/\x1b\[20[01]~/g, "").trim(); // bracketed-paste markers
  s = s.replace(/^cookie:\s*/i, "").trim();
  if (s.length >= 2 && (s[0] === '"' || s[0] === "'") && s[s.length - 1] === s[0]) s = s.slice(1, -1);
  if (!s) throw new Error("nothing was pasted");
  if (/[\r\n]/.test(s)) throw new Error("paste the cookie on one line");
  if (s.includes(`${COOKIE}=`)) return s;
  if (s.includes("=") || /\s/.test(s)) {
    throw new Error(`that doesn't look like the ${COOKIE} cookie's value`);
  }
  return `${COOKIE}=${s}`;
}

/** Read a line from the terminal without echoing it. */
export function readHidden(prompt: string): Promise<string> {
  const stdin = process.stdin;
  if (!stdin.isTTY) {
    return Promise.reject(new Error("signing in needs a terminal: run this command yourself, in a terminal"));
  }
  process.stdout.write(prompt);
  stdin.setRawMode(true);
  stdin.resume();
  stdin.setEncoding("utf8");
  return new Promise((resolve, reject) => {
    let buf = "";
    const finish = () => {
      stdin.off("data", onData);
      stdin.setRawMode(false);
      stdin.pause();
      process.stdout.write("\n");
    };
    const onData = (chunk: string) => {
      for (const ch of chunk) {
        if (ch === "\r" || ch === "\n") {
          finish();
          resolve(buf);
          return;
        }
        if (ch === "\u0003" || ch === "\u0004") {
          finish();
          reject(new Error("sign-in cancelled"));
          return;
        }
        if (ch === "\u007f" || ch === "\b") buf = buf.slice(0, -1);
        else buf += ch;
      }
    };
    stdin.on("data", onData);
  });
}

/** Whether to sign in by pasting a cookie rather than opening a browser here. */
export async function shouldPaste(): Promise<boolean> {
  const mode = (process.env.OL_LOGIN ?? "").toLowerCase();
  if (mode === "paste") return true;
  if (mode === "browser") return false;
  // On Linux without a display a browser window can't open (WSL opens Windows' Chrome).
  if (process.platform === "linux" && !process.env.DISPLAY && !process.env.WAYLAND_DISPLAY && !isWsl()) return true;
  try {
    await findChrome(getBrowserPath());
    return false;
  } catch {
    return true;
  }
}

export async function pasteCookie(baseUrl: string): Promise<string> {
  const host = new URL(baseUrl).host;
  console.log(
    [
      `  Sign in without a browser here:`,
      `    1. In a browser on any computer, sign in to ${baseUrl}`,
      `    2. Open the developer tools: Application (Chrome) or Storage (Firefox) > Cookies > ${host}`,
      `    3. Copy the value of ${COOKIE}`,
      `  Paste it below (hidden). It is stored only on this machine, readable by you alone.`,
      `  Never paste it into a chat or share it: it is your Overleaf login.`,
    ].join("\n"),
  );
  return normalizeCookie(await readHidden(`  ${COOKIE}: `));
}
