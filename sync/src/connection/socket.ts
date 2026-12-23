// Minimal Socket.IO 0.9 client tailored for Overleaf.
// Ported from overleaf-mcp (AGPL-3.0-or-later), with reconnect/robustness
// patterns informed by claudeleaf (MIT) and the Overleaf CE source (AGPL).
//
// Overleaf's bundled `socket.io-client@0.9.17-overleaf-N` fork accepts an
// `extraHeaders` option but never forwards it to either transport — XMLHttpRequest
// forbids the `Cookie` header and the WebSocket transport calls
// `new WebSocket(url)` with no header argument. We instead speak the wire
// protocol ourselves: handshake via `fetch` (cookies propagate naturally),
// upgrade via `ws@8` (which supports a `headers` option).
//
// Protocol reference: https://github.com/learnboost/socket.io-spec (v0.9.x)
// Frame format: `<type>:<id>:<endpoint>:<data>`
//   0 disconnect | 1 connect | 2 heartbeat | 3 message | 4 json
//   5 event { name, args } | 6 ack `:::<id>+<json>` | 7 error

import WebSocket from "ws";
import { isInsecure } from "../config.js";
import { OverleafApiError, OverleafAuthError } from "./errors.js";
import { logger } from "../logger.js";
import { loadStored, type StoredCookie } from "./cookieStore.js";
import { EXPIRED_MESSAGE, isSignedOut } from "./session.js";
import type { ProjectEntity } from "./projectTypes.js";

export interface OtUpdate {
  doc: string;
  op?: Array<{ p: number; i?: string; d?: string; u?: boolean }>;
  v: number;
  lastV?: number;
  hash?: string;
  meta?: { source: string; ts: number; user_id: string; tc?: string };
}

export function submitOtUpdate(docId: string, update: OtUpdate): Promise<void> {
  return applyOtUpdate(docId, update);
}

export interface JoinDocResult {
  docLines: string[];
  version: number;
  updates: unknown[];
  ranges: unknown;
}

type EventListener = (args: unknown[]) => void;

export interface EmitOptions {
  wantAck?: boolean;
  timeout?: number;
  retryOnDrop?: boolean;
}

interface PendingAck {
  resolve: (data: unknown[]) => void;
  reject: (err: Error) => void;
  timer: NodeJS.Timeout;
}

export function decodePackedUtf8(line: string): string {
  return Buffer.from(line, "latin1").toString("utf8");
}

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms));
}

function mergeSetCookies(existing: string, responseHeaders: Headers): string {
  const headersAny = responseHeaders as Headers & { getSetCookie?: () => string[] };
  const raw: string[] = headersAny.getSetCookie?.() ?? [];
  if (!raw.length) {
    const single = responseHeaders.get("set-cookie");
    if (single) raw.push(single);
  }
  const existingNames = new Set(existing.split(";").map((p) => p.split("=")[0].trim().toLowerCase()));
  const adds: string[] = [];
  for (const sc of raw) {
    const first = sc.split(";")[0].trim();
    const name = first.split("=")[0].trim().toLowerCase();
    if (!name || existingNames.has(name)) continue;
    adds.push(first);
    existingNames.add(name);
  }
  if (!adds.length) return existing;
  return `${existing}; ${adds.join("; ")}`;
}

const USER_AGENT = "leafwright-sync/0.1 (+https://github.com/courecta/leafwright)";
const RECONNECT_BASE_MS = 1_000;
const RECONNECT_MAX_MS = 30_000;
const SETTLE_AFTER_RECONNECT_MS = 500;
const SIGN_IN_POLL_MS = 5_000;
const SIGN_IN_RECHECK_MS = 10 * 60_000;

/** The link to Overleaf. "signed_out": the session expired and the user has to sign in. */
export interface ConnectionStatus {
  state: "connected" | "reconnecting" | "signed_out";
  /** When the link dropped (ms since the epoch); null while connected. */
  since: number | null;
}

export class OverleafSocket {
  private ws: WebSocket | null = null;
  private nextAckId = 1;
  private pending = new Map<number, PendingAck>();
  private listeners = new Map<string, EventListener[]>();
  private heartbeatInterval: number = 60_000;
  private heartbeatTimer: NodeJS.Timeout | null = null;
  private closing = false;
  private connectedFlag = false;
  private connectedWaiters: Array<() => void> = [];
  private gen = 0;
  private reconnecting = false;
  private droppedAt: number | null = null;
  private signedOut = false;

  onReconnect: (() => Promise<void> | void) | null = null;

  publicId: string | null = null;
  protocolVersion: number | null = null;
  joinedProject: ProjectEntity | null = null;

  constructor(
    public readonly baseUrl: string,
    public readonly projectId: string,
    public readonly identity: StoredCookie,
  ) {}

  get generation(): number {
    return this.gen;
  }

  get isConnected(): boolean {
    return this.connectedFlag && !this.closing;
  }

  get connection(): ConnectionStatus {
    if (this.droppedAt === null) return { state: "connected", since: null };
    return { state: this.signedOut ? "signed_out" : "reconnecting", since: this.droppedAt };
  }

  async connect(timeoutMs = 15_000): Promise<void> {
    this.closing = false;
    await this.doConnect(timeoutMs);
    await this.awaitReady(timeoutMs);
    if (!this.publicId) {
      logger.info("no joinProjectResponse received, falling back to explicit joinProject emit");
      await this.emit("joinProject", [{ project_id: this.projectId }], { retryOnDrop: false });
    }
  }

  // -- connection lifecycle --------------------------------------------

  private async doConnect(timeoutMs: number): Promise<void> {
    const { sid, upgradeCookie } = await this.handshake(timeoutMs);
    const wsUrl = `${this.baseUrl.replace(/^http/, "ws")}/socket.io/1/websocket/${sid}`;
    if (isInsecure()) process.env.NODE_TLS_REJECT_UNAUTHORIZED = "0";
    const ws = new WebSocket(wsUrl, {
      headers: { Cookie: upgradeCookie, Origin: new URL(this.baseUrl).origin },
      handshakeTimeout: timeoutMs,
    });

    await new Promise<void>((resolve, reject) => {
      const settleTimer = setTimeout(
        () => reject(new OverleafApiError(0, "", `WebSocket upgrade did not complete within ${timeoutMs}ms`)),
        timeoutMs,
      );
      ws.once("open", () => {
        clearTimeout(settleTimer);
        resolve();
      });
      ws.once("error", (err) => {
        clearTimeout(settleTimer);
        reject(err instanceof Error ? err : new Error(String(err)));
      });
    });

    const oldWs = this.ws;
    this.ws = ws;
    this.gen += 1;
    const generation = this.gen;
    if (oldWs) {
      oldWs.removeAllListeners();
      try { oldWs.close(); } catch { /* ignore */ }
    }
    this.connectedFlag = false;
    this.publicId = null;
    this.joinedProject = null;

    ws.on("message", (data) => this.handleFrame(data.toString("utf8"), generation));
    ws.on("close", (code, reason) => this.onClose(generation, code, reason));
    ws.on("error", () => { /* close follows */ });

    this.startHeartbeats(generation);
    logger.info(`socket.io connected (sid=${sid}, gen=${generation})`);
  }

  private async handshake(timeoutMs: number): Promise<{ sid: string; upgradeCookie: string }> {
    const base = this.baseUrl;
    const t = Date.now();
    const hsUrl = `${base}/socket.io/1/?projectId=${encodeURIComponent(this.projectId)}&esh=1&ssp=1&t=${t}`;
    if (isInsecure()) process.env.NODE_TLS_REJECT_UNAUTHORIZED = "0";
    const hsRes = await fetch(hsUrl, {
      method: "GET",
      redirect: "manual",
      headers: {
        Cookie: this.identity.cookie,
        Origin: new URL(base).origin,
        Connection: "keep-alive",
        Referer: `${base}/project/${this.projectId}`,
        "User-Agent": USER_AGENT,
      },
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (hsRes.status >= 300 && hsRes.status < 400) {
      const loc = hsRes.headers.get("location") ?? "";
      if (/\/login(\?|$|\/)/i.test(loc)) {
        throw new OverleafAuthError(`Socket.IO handshake redirected to ${loc} — session expired`);
      }
      throw new OverleafAuthError(`Socket.IO handshake returned ${hsRes.status} -> ${loc}`);
    }
    if (hsRes.status !== 200) {
      const body = await hsRes.text().catch(() => "");
      throw new OverleafAuthError(`Socket.IO handshake returned ${hsRes.status}: ${body.slice(0, 200)}`);
    }
    const hsBody = await hsRes.text();
    const [sid, hbStr, , transports] = hsBody.split(":");
    if (!sid || !transports?.includes("websocket")) {
      throw new OverleafApiError(0, hsBody, "handshake response did not include a sid or websocket transport");
    }
    this.heartbeatInterval = Math.max(15_000, (Number(hbStr) || 60) * 1000 - 5_000);
    const upgradeCookie = mergeSetCookies(this.identity.cookie, hsRes.headers);
    return { sid, upgradeCookie };
  }

  private startHeartbeats(generation: number): void {
    if (this.heartbeatTimer) clearInterval(this.heartbeatTimer);
    const timer = setInterval(() => {
      if (this.closing || generation !== this.gen) {
        clearInterval(timer);
        return;
      }
      if (this.ws?.readyState === WebSocket.OPEN) {
        try { this.ws.send("2::"); } catch { /* ignore */ }
      }
    }, this.heartbeatInterval);
    timer.unref?.();
    this.heartbeatTimer = timer;
  }

  private stopHeartbeats(): void {
    if (this.heartbeatTimer) clearInterval(this.heartbeatTimer);
    this.heartbeatTimer = null;
  }

  private onClose(generation: number, code: number, reason: Buffer): void {
    if (this.closing || generation !== this.gen) return;
    const r = reason?.toString?.() ?? "";
    logger.warn(`socket closed code=${code} reason=${r} (gen=${generation})`);
    this.handleDrop();
  }

  private handleDrop(): void {
    if (this.closing) return;
    this.connectedFlag = false;
    this.droppedAt ??= Date.now();
    this.failPending(new Error("socket closed; reconnecting"));
    if (this.reconnecting) {
      // a drop during the reconnect settle window — the loop will re-run
      return;
    }
    this.reconnecting = true;
    void this.reconnectLoop();
  }

  private async reconnectLoop(): Promise<void> {
    try {
      let attempt = 0;
      let delay = RECONNECT_BASE_MS;
      for (;;) {
        if (this.closing) return;
        attempt += 1;
        if (attempt > 1) {
          await sleep(delay);
          delay = Math.min(delay * 2, RECONNECT_MAX_MS) + Math.floor(Math.random() * 250);
        }
        try {
          logger.info(`reconnect attempt ${attempt} (gen=${this.gen + 1})`);
          await this.doConnect(15_000);
          await this.awaitReady(15_000);
          // settle before re-joining docs (Overleaf's joinLeaveEpoch protection)
          await sleep(SETTLE_AFTER_RECONNECT_MS);
          if (this.onReconnect) {
            try {
              await this.onReconnect();
            } catch (err) {
              logger.warn(`onReconnect failed: ${(err as Error).message}`);
            }
          }
          if (this.isConnected) {
            this.droppedAt = null;
            logger.info("reconnected");
            return;
          }
        } catch (err) {
          if (this.closing) return;
          logger.warn(`reconnect attempt ${attempt} failed: ${(err as Error).message}`);
          // Never give up: a laptop asleep or a long outage must not leave the daemon
          // permanently disconnected while it reports itself running. The delay is
          // capped (RECONNECT_MAX_MS), so this costs one attempt every ~30s.
          if (attempt === 10) {
            logger.error("still disconnected after 10 attempts; retrying every 30s");
            this.failPending(new Error("still reconnecting"));
          }
          if (await isSignedOut(this.baseUrl, this.identity.cookie)) {
            await this.waitForSignIn();
            attempt = 0;
            delay = RECONNECT_BASE_MS;
          }
        }
      }
    } finally {
      this.reconnecting = false;
    }
  }

  /**
   * The session expired: retrying can't help until the user signs in again. Watch the
   * stored session and return once `login` has replaced it. Overleaf is also asked again
   * now and then, in case its answer was a passing fault.
   */
  private async waitForSignIn(): Promise<void> {
    this.signedOut = true;
    logger.error(`${EXPIRED_MESSAGE} Syncing is paused until then.`);
    try {
      let recheckAt = Date.now() + SIGN_IN_RECHECK_MS;
      while (!this.closing) {
        const stored = await loadStored(this.baseUrl);
        if (stored?.cookie && stored.cookie !== this.identity.cookie) {
          Object.assign(this.identity, stored); // shared with the daemon's HTTP requests
          logger.info("Signed in again: reconnecting.");
          return;
        }
        if (Date.now() >= recheckAt) {
          if (!(await isSignedOut(this.baseUrl, this.identity.cookie))) return;
          recheckAt = Date.now() + SIGN_IN_RECHECK_MS;
        }
        await sleep(SIGN_IN_POLL_MS);
      }
    } finally {
      this.signedOut = false;
    }
  }

  private notifyConnected(): void {
    this.connectedFlag = true;
    const waiters = this.connectedWaiters;
    this.connectedWaiters = [];
    for (const w of waiters) w();
  }

  private async awaitReady(timeoutMs: number): Promise<void> {
    const deadline = Date.now() + timeoutMs;
    for (;;) {
      if (this.closing) throw new OverleafApiError(0, "", "socket is closed");
      if (this.isConnected) return;
      const remaining = deadline - Date.now();
      if (remaining <= 0) throw new OverleafApiError(0, "", "socket not connected (timeout waiting for ready)");
      await new Promise<void>((resolve) => {
        this.connectedWaiters.push(resolve);
        setTimeout(resolve, Math.min(remaining, 250));
      });
    }
  }

  private failPending(error: Error): void {
    const pending = [...this.pending.values()];
    this.pending.clear();
    for (const p of pending) {
      clearTimeout(p.timer);
      p.reject(error);
    }
  }

  // -- framing ----------------------------------------------------------

  private handleFrame(frame: string, generation: number): void {
    if (!frame || generation !== this.gen) return;
    const m = frame.match(/^(\d+):([^:]*):([^:]*):?([\s\S]*)$/);
    if (!m) {
      logger.debug("ignoring unparseable frame", { frame: frame.slice(0, 120) });
      return;
    }
    const type = m[1];
    const data = m[4];
    switch (type) {
      case "0":
        logger.warn("server sent disconnect frame");
        try { this.ws?.close(); } catch { /* ignore */ }
        return;
      case "1":
        return;
      case "2":
        try { this.ws?.send("2::"); } catch { /* ignore */ }
        return;
      case "5": {
        let obj: { name?: string; args?: unknown[] } = {};
        try { obj = JSON.parse(data); } catch { return; }
        const name = obj.name;
        if (!name) return;
        const args = obj.args ?? [];
        if (name === "joinProjectResponse") {
          const payload = args[0] as {
            publicId?: string;
            protocolVersion?: number;
            project?: ProjectEntity;
          } | undefined;
          if (payload) {
            this.publicId = payload.publicId ?? null;
            this.protocolVersion = payload.protocolVersion ?? null;
            this.joinedProject = payload.project ?? null;
          }
          this.notifyConnected();
          return;
        }
        if (name === "serverPing") {
          // Overleaf pings clients; reply with clientPong (same args)
          try {
            this.ws?.send(`5:${this.nextAckId}::${JSON.stringify({ name: "clientPong", args })}`);
          } catch { /* ignore */ }
          return;
        }
        const ls = this.listeners.get(name);
        if (ls) for (const l of ls) try { l(args); } catch (e) { logger.error(`listener for ${name} threw: ${e}`); }
        return;
      }
      case "6": {
        const plus = data.indexOf("+");
        const ackIdStr = plus >= 0 ? data.slice(0, plus) : data;
        const ackDataRaw = plus >= 0 ? data.slice(plus + 1) : "";
        const ackId = Number(ackIdStr);
        const pending = this.pending.get(ackId);
        if (!pending) return;
        this.pending.delete(ackId);
        clearTimeout(pending.timer);
        let arr: unknown[] = [];
        if (ackDataRaw) {
          try { arr = JSON.parse(ackDataRaw); } catch { arr = [ackDataRaw]; }
          if (!Array.isArray(arr)) arr = [arr];
        }
        const err = arr[0];
        if (err) pending.reject(err instanceof Error ? err : new Error(typeof err === "string" ? err : JSON.stringify(err)));
        else pending.resolve(arr.slice(1));
        return;
      }
      case "7": {
        logger.error("server error frame, treating as auth-recoverable", { data });
        const authErr = new OverleafAuthError(`server error frame: ${data}`);
        this.failPending(authErr);
        this.connectedFlag = false;
        try { this.ws?.close(); } catch { /* ignore */ }
        return;
      }
      default:
        return;
    }
  }

  // -- event API --------------------------------------------------------

  on(event: string, listener: EventListener): void {
    const arr = this.listeners.get(event) ?? [];
    arr.push(listener);
    this.listeners.set(event, arr);
  }

  once(event: string, listener: EventListener): void {
    const wrap: EventListener = (args) => {
      this.off(event, wrap);
      listener(args);
    };
    this.on(event, wrap);
  }

  off(event: string, listener: EventListener): void {
    const arr = this.listeners.get(event);
    if (!arr) return;
    const i = arr.indexOf(listener);
    if (i >= 0) arr.splice(i, 1);
  }

  async emit<T = unknown>(name: string, args: unknown[] = [], opts: EmitOptions = {}): Promise<T> {
    const wantAck = opts.wantAck ?? true;
    const timeoutMs = opts.timeout ?? 15_000;
    const retryOnDrop = opts.retryOnDrop ?? true;
    const deadline = Date.now() + timeoutMs;

    for (;;) {
      const remaining = deadline - Date.now();
      if (remaining <= 0) throw new OverleafApiError(0, "", `event '${name}' timed out after ${timeoutMs}ms`);

      if (!this.isConnected) {
        if (!retryOnDrop || this.closing) {
          throw new OverleafApiError(0, "", "socket not open");
        }
        await this.awaitReady(remaining);
        continue;
      }

      if (!wantAck) {
        try { this.sendFrame(`5::${JSON.stringify({ name, args })}`); } catch { /* ignore */ }
        return [] as unknown as T;
      }

      const ackId = this.nextAckId++;
      const frame = `5:${ackId}+::${JSON.stringify({ name, args })}`;
      try {
        this.sendFrame(frame);
      } catch (e) {
        if (this.closing || !retryOnDrop) throw e;
        await sleep(200);
        continue;
      }

      const result = await new Promise<T>((resolve, reject) => {
        const timer = setTimeout(() => {
          this.pending.delete(ackId);
          reject(new Error(`event '${name}' timed out after ${timeoutMs}ms`));
        }, remaining);
        this.pending.set(ackId, {
          resolve: (data) => resolve((data.length <= 1 ? data[0] : data) as T),
          reject,
          timer,
        });
      }).finally(() => {
        this.pending.delete(ackId);
      });

      // If the socket dropped after we sent the frame but before the ack,
      // failPending will have rejected our ack — we surface it as ambiguous
      // and do NOT auto-retry (at-most-once).
      return result;
    }
  }

  private sendFrame(frame: string): void {
    const ws = this.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      throw new OverleafApiError(0, "", "socket not open");
    }
    ws.send(frame);
  }

  isOpen(): boolean {
    return !this.closing && this.isConnected;
  }

  /**
   * Force a reconnect (for liveness probing). Closes the underlying socket
   * without setting `closing`, so the close handler triggers the reconnect loop
   * instead of a clean shutdown. Use when a probe detects the socket is
   * silently dead (half-open) yet still reports connected.
   */
  forceReconnect(): void {
    if (this.closing) return;
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      try { this.ws.close(); } catch { /* ignore */ } // the close handler reconnects
      return;
    }
    // Already closed (or never opened): closing again fires no event, so start
    // the reconnect directly.
    this.handleDrop();
  }

  disconnect(): void {
    this.closing = true;
    this.connectedFlag = false;
    this.stopHeartbeats();
    if (this.ws) {
      this.ws.removeAllListeners();
      try { this.ws.close(); } catch { /* ignore */ }
      this.ws = null;
    }
    this.failPending(new Error("socket closed by client"));
  }
}

let active: OverleafSocket | null = null;

export async function ensureSocketForProject(
  baseUrl: string,
  projectId: string,
  identity: StoredCookie,
): Promise<OverleafSocket> {
  if (active && active.projectId === projectId && active.isOpen()) {
    return active;
  }
  if (active) {
    logger.info(`switching project: ${active.projectId} -> ${projectId}`);
    active.disconnect();
    active = null;
  }
  const s = new OverleafSocket(baseUrl, projectId, identity);
  try {
    await s.connect();
  } catch (err) {
    s.disconnect(); // or its reconnect loop would keep running
    if (await isSignedOut(baseUrl, identity.cookie)) throw new OverleafAuthError(EXPIRED_MESSAGE);
    throw err;
  }
  active = s;
  return active;
}

export function getActiveSocket(): OverleafSocket | null {
  return active;
}

export async function joinDoc(docId: string): Promise<JoinDocResult> {
  if (!active) throw new OverleafApiError(0, "", "no active project");
  const ret = await active.emit<[string[], number, unknown[], unknown] | unknown>(
    "joinDoc",
    [docId, { encodeRanges: true }],
  );
  const tuple = Array.isArray(ret) ? ret : [ret];
  const [docLinesAscii, version, updates, ranges] = tuple as [string[], number, unknown[], unknown];
  const docLines = (docLinesAscii ?? []).map(decodePackedUtf8);
  return { docLines, version: version ?? 0, updates: updates ?? [], ranges };
}

export function getJoinedContent(result: JoinDocResult): string {
  return result.docLines.join("\n");
}

export async function leaveDoc(docId: string): Promise<void> {
  if (!active) return;
  await active.emit("leaveDoc", [docId]).catch(() => undefined);
}

export async function applyOtUpdate(docId: string, update: OtUpdate): Promise<void> {
  if (!active) throw new OverleafApiError(0, "", "no active project");
  // at-most-once: never auto-retry a frame that may have been transmitted
  await active.emit("applyOtUpdate", [docId, update], { retryOnDrop: false });
}

export function disconnectActive(): void {
  if (active) {
    active.disconnect();
    active = null;
  }
}
