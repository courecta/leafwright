// Non-OT file sync (§10.4) — images, PDFs, and other binary assets.
//
// These aren't part of the OT text channel. We sync them whole-file via
// Overleaf's upload/download REST endpoints (verified from overleaf-workshop's
// `base.ts`):
//   upload:   POST /project/{id}/upload?folder_id={parentFolderId}  (multipart)
//   download: GET  /project/{id}/file/{fileId}

import { readFileSync, writeFileSync } from "node:fs";
import { extname } from "node:path";
import { logger } from "../logger.js";
import { isInsecure } from "../config.js";
import { OverleafApiError, OverleafAuthError } from "../connection/errors.js";
import type { StoredCookie } from "../connection/cookieStore.js";

function fetchOpts(): RequestInit {
  if (isInsecure()) process.env.NODE_TLS_REJECT_UNAUTHORIZED = "0";
  return {};
}

const BINARY_EXTENSIONS = [
  ".png", ".jpg", ".jpeg", ".gif", ".svg", ".pdf",
  ".eps", ".bmp", ".tiff", ".ico", ".woff", ".woff2",
];

export const BINARY_GLOBS = BINARY_EXTENSIONS.map((e) => `**/*${e}`);

export function isBinaryPath(path: string): boolean {
  return BINARY_EXTENSIONS.includes(extname(path).toLowerCase());
}

function mimeFor(path: string): string {
  const ext = extname(path).toLowerCase();
  const map: Record<string, string> = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".svg": "image/svg+xml", ".pdf": "application/pdf",
    ".eps": "application/postscript", ".bmp": "image/bmp", ".tiff": "image/tiff",
    ".ico": "image/x-icon", ".woff": "font/woff", ".woff2": "font/woff2",
  };
  return map[ext] ?? "application/octet-stream";
}

export async function uploadFile(
  baseUrl: string,
  projectId: string,
  parentFolderId: string,
  identity: StoredCookie,
  localPath: string,
  remoteName: string,
): Promise<void> {
  const content = readFileSync(localPath);
  const form = new FormData();
  form.append("targetFolderId", parentFolderId);
  form.append("name", remoteName);
  form.append("type", mimeFor(localPath));
  form.append("qqfile", new Blob([content]), remoteName);

  const res = await fetch(`${baseUrl}/project/${projectId}/upload?folder_id=${encodeURIComponent(parentFolderId)}`, {
    method: "POST",
    headers: {
      Cookie: identity.cookie,
      "X-Csrf-Token": identity.csrf,
    },
    body: form,
    ...fetchOpts(),
  });

  if (res.status === 401 || res.status === 403 || (res.status >= 300 && res.status < 400 && /\/login/.test(res.headers.get("location") ?? ""))) {
    throw new OverleafAuthError(`upload rejected (${res.status}) — session expired`);
  }
  if (!res.ok) {
    const body = await res.text().catch(() => "");
    throw new OverleafApiError(res.status, body, `upload ${remoteName}`);
  }
  logger.info(`  Binary: uploaded ${remoteName}`);
}

export async function downloadFile(
  baseUrl: string,
  projectId: string,
  fileId: string,
  identity: StoredCookie,
  localPath: string,
): Promise<void> {
  const res = await fetch(`${baseUrl}/project/${projectId}/file/${fileId}`, {
    method: "GET",
    redirect: "manual",
    headers: { Cookie: identity.cookie, Connection: "keep-alive" },
    ...fetchOpts(),
  });
  if (res.status === 401 || res.status === 403 || (res.status >= 300 && res.status < 400 && /\/login/.test(res.headers.get("location") ?? ""))) {
    throw new OverleafAuthError(`download rejected (${res.status}) — session expired`);
  }
  if (!res.ok) {
    throw new OverleafApiError(res.status, "", `download ${fileId}`);
  }
  const buffer = Buffer.from(await res.arrayBuffer());
  writeFileSync(localPath, buffer);
  logger.info(`  Binary: downloaded ${fileId} (${buffer.length} bytes)`);
}
