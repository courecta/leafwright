// Overleaf review comments as a plain list: which file and line, the text the comment is
// anchored to, and its thread. Pure functions; `leafwright-sync comments` does the fetching.
//
// Where the data comes from (Overleaf's web and real-time services):
// - joinDoc(docId, {encodeRanges: true}) returns the doc's `ranges`:
//   {comments: [{id, op: {c, p, t}}], changes: [...]}, where c is the commented text
//   (packed UTF-8 when encodeRanges is set), p its offset in the doc and t the thread id.
// - GET /project/:id/threads returns {threadId: {messages: [...], resolved?: true}}, with
//   each message {content, timestamp, user: {first_name, last_name, email}}.

export interface CommentRange {
  threadId: string;
  quote: string; // the text the comment is anchored to
  offset: number; // where it starts in the doc
}

export interface ThreadMessage {
  author: string;
  content: string;
  timestamp: number | null;
}

export interface Thread {
  messages: ThreadMessage[];
  resolved: boolean;
}

export interface ReviewComment {
  threadId: string;
  path: string;
  line: number; // 1-based
  quote: string;
  resolved: boolean;
  messages: ThreadMessage[];
}

/** Comment ranges in a joinDoc `ranges` value; anything malformed is skipped. */
export function parseRanges(ranges: unknown, decode: (s: string) => string = (s) => s): CommentRange[] {
  const comments = (ranges as { comments?: unknown } | null | undefined)?.comments;
  if (!Array.isArray(comments)) return [];
  const out: CommentRange[] = [];
  for (const c of comments) {
    const rec = c as { id?: unknown; op?: { c?: unknown; p?: unknown; t?: unknown } };
    const threadId = rec.op?.t ?? rec.id;
    if (typeof threadId !== "string" || typeof rec.op?.p !== "number") continue;
    out.push({ threadId, quote: typeof rec.op.c === "string" ? decode(rec.op.c) : "", offset: rec.op.p });
  }
  return out;
}

/** The 1-based line of a comment. Offsets should point at the quote; when they don't
 *  (an encoding mismatch), the quote's first occurrence is used instead. */
export function lineOf(content: string, offset: number, quote: string): number {
  let at = offset;
  if (quote && content.slice(offset, offset + quote.length) !== quote) {
    const found = content.indexOf(quote);
    if (found >= 0) at = found;
  }
  at = Math.max(0, Math.min(at, content.length));
  let line = 1;
  for (let i = 0; i < at; i++) if (content.charCodeAt(i) === 10) line++;
  return line;
}

function authorName(user: unknown): string {
  const u = user as { first_name?: string; last_name?: string; email?: string } | null | undefined;
  const name = [u?.first_name, u?.last_name].filter(Boolean).join(" ").trim();
  return name || u?.email || "unknown";
}

/** GET /project/:id/threads, as a map from thread id to its messages. */
export function parseThreads(json: unknown): Map<string, Thread> {
  const out = new Map<string, Thread>();
  if (!json || typeof json !== "object") return out;
  for (const [id, raw] of Object.entries(json as Record<string, unknown>)) {
    const t = raw as { messages?: unknown; resolved?: unknown };
    const messages = Array.isArray(t.messages)
      ? t.messages.map((m) => {
          const msg = m as { content?: unknown; timestamp?: unknown; user?: unknown };
          return {
            author: authorName(msg.user),
            content: typeof msg.content === "string" ? msg.content : "",
            timestamp: typeof msg.timestamp === "number" ? msg.timestamp : null,
          };
        })
      : [];
    out.set(id, { messages, resolved: t.resolved === true });
  }
  return out;
}

/** Every comment in the docs, in file and line order. Resolved threads are left out
 *  unless includeResolved; a range whose thread is missing is kept, with no messages. */
export function buildComments(
  docs: Array<{ path: string; content: string; ranges: unknown }>,
  threads: Map<string, Thread>,
  options: { includeResolved?: boolean; decode?: (s: string) => string } = {},
): ReviewComment[] {
  const out: ReviewComment[] = [];
  for (const doc of docs) {
    for (const r of parseRanges(doc.ranges, options.decode)) {
      const thread = threads.get(r.threadId);
      const resolved = thread?.resolved ?? false;
      if (resolved && !options.includeResolved) continue;
      out.push({
        threadId: r.threadId,
        path: doc.path,
        line: lineOf(doc.content, r.offset, r.quote),
        quote: r.quote,
        resolved,
        messages: thread?.messages ?? [],
      });
    }
  }
  return out.sort((a, b) => a.path.localeCompare(b.path) || a.line - b.line);
}
