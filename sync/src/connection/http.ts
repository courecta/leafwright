// Ported from overleaf-mcp (AGPL-3.0-or-later)

import { getCsrfOverride, isInsecure } from "../config.js";
import { logger } from "../logger.js";
import { loadStored, saveStored, clearStored, type StoredCookie } from "./cookieStore.js";
import { OverleafApiError, OverleafAuthError } from "./errors.js";
import { disconnectActive } from "./socket.js";

function joinUrl(base: string, path: string): string {
  return `${base}/${path.replace(/^\/+/, "")}`;
}

function throwIfAuthBad(res: Response): void {
  if (res.status === 401 || res.status === 403) {
    throw new OverleafAuthError(`HTTP ${res.status} on ${res.url || "request"}`);
  }
  if (res.status >= 300 && res.status < 400) {
    const loc = res.headers.get("location") ?? "";
    if (/\/login(\?|$|\/)/i.test(loc)) {
      throw new OverleafAuthError(`redirected to ${loc} — session expired`);
    }
  }
}

interface ProjectMeta {
  csrf: string;
  userId?: string;
  userEmail?: string;
}

async function getProjectMeta(baseUrl: string, cookie: string): Promise<ProjectMeta> {
  const csrfOverride = getCsrfOverride();

  validateHostname(baseUrl);
  const res = await fetch(joinUrl(baseUrl, "/project"), {
    method: "GET",
    redirect: "manual",
    headers: { Cookie: cookie, Connection: "keep-alive" },
    ...fetchOptions(),
  });
  throwIfAuthBad(res);

  const html = await res.text();
  const csrf = csrfOverride ?? html.match(/<meta\s+name="ol-csrfToken"\s+content="([^"]+)"/)?.[1];
  if (!csrf) {
    throw new OverleafAuthError("Could not find ol-csrfToken meta tag — set OL_CSRF env var to override");
  }
  const userId = html.match(/<meta\s+name="ol-user_id"\s+content="([^"]+)"/)?.[1];
  const userEmail = html.match(/<meta\s+name="ol-usersEmail"\s+content="([^"]+)"/)?.[1];
  return { csrf, userId, userEmail };
}

const pending = new Map<string, Promise<StoredCookie>>();

async function runDiscovery(baseUrl: string): Promise<StoredCookie> {
  const stored = await loadStored(baseUrl);
  if (stored?.cookie) {
    logger.debug(`auth: using stored cookie for ${new URL(baseUrl).host}`);
    return stored;
  }
  throw new OverleafAuthError(
    `No stored cookie for ${new URL(baseUrl).host}. Run 'leafwright-sync init' to authenticate.`
  );
}

export async function getIdentity(baseUrl: string): Promise<StoredCookie> {
  const key = new URL(baseUrl).host;
  const existing = pending.get(key);
  if (existing) return existing;
  const p = runDiscovery(baseUrl).finally(() => {
    pending.delete(key);
  });
  pending.set(key, p);
  return p;
}

export async function discoverAndSaveCsrf(baseUrl: string, cookie: string): Promise<StoredCookie> {
  const { csrf, userId, userEmail } = await getProjectMeta(baseUrl, cookie);
  await saveStored(baseUrl, cookie, csrf, userId);
  // userEmail is not persisted in the cookie store (kept for display only).
  return { cookie, csrf, userId, userEmail: userEmail ?? "", savedAt: Date.now() } as StoredCookie & { userEmail?: string };
}

export async function getAccountEmail(baseUrl: string, identity: StoredCookie): Promise<string> {
  // Prefer the email already known from the last CSRF discovery; otherwise
  // re-fetch the dashboard HTML which always contains ol-usersEmail.
  const { userEmail } = await getProjectMeta(baseUrl, identity.cookie);
  return userEmail ?? "";
}

export async function evictAndRediscover(baseUrl: string): Promise<StoredCookie> {
  await clearStored(baseUrl).catch(() => undefined);
  pending.delete(new URL(baseUrl).host);
  // No valid session remains after eviction — the daemon cannot silently
  // re-launch a browser login. Surface a clear, actionable error so the
  // caller (or withAuthRetry) can ask the user to re-run `leafwright-sync init`.
  throw new OverleafAuthError(
    `Session for ${new URL(baseUrl).host} expired and was cleared. Run 'leafwright-sync init' to re-authenticate.`,
  );
}

export async function withAuthRetry<T>(baseUrl: string, op: () => Promise<T>): Promise<T> {
  try {
    return await op();
  } catch (err) {
    if (err instanceof OverleafAuthError) {
      logger.info(`auth error, disconnecting socket: ${err.message}`);
      disconnectActive();
      // Evict the stale session so the next CLI invocation prompts for login.
      await clearStored(baseUrl).catch(() => undefined);
      pending.delete(new URL(baseUrl).host);
    }
    throw err;
  }
}

function validateHostname(url: string): void {
  const parsed = new URL(url);
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    throw new OverleafAuthError(`Refusing to send cookie to non-HTTP(S) URL: ${url}`);
  }
}

function fetchOptions(): RequestInit {
  if (isInsecure()) {
    // For self-signed CE instances, globally disable TLS verification for
    // the process. This affects both fetch and WebSocket.
    process.env.NODE_TLS_REJECT_UNAUTHORIZED = "0";
  }
  return {};
}

export async function olGet(baseUrl: string, path: string, identity: StoredCookie): Promise<Response> {
  validateHostname(baseUrl);
  const res = await fetch(joinUrl(baseUrl, path), {
    method: "GET",
    redirect: "manual",
    headers: { Cookie: identity.cookie, Connection: "keep-alive" },
    ...fetchOptions(),
  });
  throwIfAuthBad(res);
  return res;
}

export async function olPostJson(
  baseUrl: string,
  path: string,
  body: Record<string, unknown>,
  identity: StoredCookie,
): Promise<Response> {
  validateHostname(baseUrl);
  const res = await fetch(joinUrl(baseUrl, path), {
    method: "POST",
    redirect: "manual",
    headers: {
      Cookie: identity.cookie,
      Connection: "keep-alive",
      "Content-Type": "application/json",
      "X-Csrf-Token": identity.csrf,
    },
    body: JSON.stringify({ _csrf: identity.csrf, ...body }),
    ...fetchOptions(),
  });
  throwIfAuthBad(res);
  return res;
}

export interface ProjectSummary {
  id: string;
  name: string;
  accessLevel?: string;
}

/** List the signed-in account's projects (dashboard JSON API). */
export async function listProjects(baseUrl: string, identity: StoredCookie): Promise<ProjectSummary[]> {
  validateHostname(baseUrl);
  const res = await fetch(joinUrl(baseUrl, "/api/project"), {
    method: "POST",
    headers: {
      Cookie: identity.cookie,
      "X-Csrf-Token": identity.csrf,
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: "{}",
    ...fetchOptions(),
  });
  if (res.status === 401 || res.status === 403) {
    throw new OverleafAuthError(`listing projects rejected (${res.status}) — session expired`);
  }
  if (!res.ok) {
    const body = await res.text().catch(() => "");
    throw new OverleafApiError(res.status, body, "list projects");
  }
  const data = (await res.json()) as { projects?: ProjectSummary[] };
  return data.projects ?? [];
}

export async function olDelete(
  baseUrl: string,
  path: string,
  identity: StoredCookie,
): Promise<Response> {
  validateHostname(baseUrl);
  const res = await fetch(joinUrl(baseUrl, path), {
    method: "DELETE",
    redirect: "manual",
    headers: {
      Cookie: identity.cookie,
      Connection: "keep-alive",
      "X-Csrf-Token": identity.csrf,
    },
    ...fetchOptions(),
  });
  throwIfAuthBad(res);
  return res;
}

export async function asJson<T = unknown>(res: Response): Promise<T> {
  if (!res.ok) {
    throwIfAuthBad(res);
    const body = await res.text().catch(() => "");
    throw new OverleafApiError(res.status, body);
  }
  return (await res.json()) as T;
}
