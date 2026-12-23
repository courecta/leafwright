// Joining a doc without trusting a stale answer.
//
// Now and then (1-2% of joins, measured on overleaf.com) Overleaf answers joinDoc with
// "version 0, no text" for a doc that has content, and gives the real text when asked
// again. Taken at face value, that answer blanks the local file, so it is asked again
// until it is plausible, and refused if it never is.

import { logger } from "../logger.js";
import type { JoinDocResult } from "../connection/socket.js";

export const RETRY_DELAYS_MS = [250, 500, 1_000, 2_000];

/** What we last knew of the doc on the server. `text` is absent when only the version was kept. */
export interface KnownDoc {
  version: number;
  text?: string;
}

/** Overleaf kept answering with a version older than one it has already given us. */
export class StaleDocError extends Error {
  constructor(name: string, known: KnownDoc) {
    super(`Overleaf keeps returning an empty old copy of ${name} (it had v${known.version}); local file left as it is`);
    this.name = "StaleDocError";
  }
}

export function isBlank(r: JoinDocResult): boolean {
  return r.version === 0 && r.docLines.join("\n") === "";
}

function looksStale(r: JoinDocResult, known: KnownDoc | null): boolean {
  if (known && r.version < known.version) return true;
  // Blank is right only for a doc nobody has typed in yet.
  return isBlank(r) && known?.text !== "";
}

export async function joinFresh(
  join: (docId: string) => Promise<JoinDocResult>,
  docId: string,
  name: string,
  known: KnownDoc | null,
  delays: number[] = RETRY_DELAYS_MS,
): Promise<JoinDocResult> {
  let result = await join(docId);
  for (const ms of delays) {
    if (!looksStale(result, known)) return result;
    logger.debug(`  ${name}: Overleaf returned v${result.version}, ${known ? `had v${known.version}` : "empty"}; asking again`);
    await new Promise((r) => setTimeout(r, ms));
    result = await join(docId);
  }
  // Certainly wrong: the doc had content or edits before. Otherwise the same answer
  // every time is the truth (a doc that really is empty, or our own count was off).
  if (looksStale(result, known) && isBlank(result) && known && (known.version > 0 || known.text)) {
    throw new StaleDocError(name, known);
  }
  return result;
}
