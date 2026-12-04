# `leafwright-sync` — A Headless Real-Time Sync Daemon for Overleaf

**Status:** Design draft, v0.2 — **implementation status: core done, live-tested.** Phases 0–3 complete; Phase 4 partially (project-structure sync + docs done; CE test harness & packaging pending); Phase 5 deferred. See `README.md` "Roadmap & Status" for the authoritative live status.
**License target:** AGPL-3.0-or-later (see [§14 Licensing](#14-licensing))
**Audience:** Contributors starting implementation

---

## 0. TL;DR

A background process that watches a local directory of `.tex`/`.bib`/asset files, and mirrors every save to the corresponding Overleaf project **within ~1 second, with no manual push/pull**, by speaking Overleaf's own real-time protocol (Socket.IO + Operational Transformation) instead of the Git bridge. It also pulls remote edits (from human collaborators in the browser) back down to disk, so the local folder and the Overleaf project stay convergent in both directions.

This is not a from-scratch protocol reverse-engineering effort. Overleaf's server-side implementation is open source (AGPL), and at least two independent open-source clients already speak this protocol successfully against `overleaf.com` in 2026. Section 2 documents exactly what to reuse.

---


## 1. Goals & Non-Goals

### Goals
- **G1 — Automatic:** file save → visible on the Overleaf web editor with no invoked command, in low-single-digit seconds.
- **G2 — Bidirectional:** remote edits (collaborators, or you editing in the browser) flow back down to the local files.
- **G3 — Editor-agnostic:** works no matter what wrote the file — a human in Vim, a script, or an LLM coding agent using ordinary file-write tools. The daemon watches the filesystem, not a specific editor's API.
- **G4 — Free-tier compatible:** no dependency on Overleaf's paid Git Sync feature.
- **G5 — Self-hosted compatible:** works against Overleaf Community Edition / Server Pro as well as overleaf.com, since the wire protocol is the same.
- **G6 — Safe by default:** never silently discards a collaborator's edit or corrupts a document; when in doubt, stop and surface a conflict rather than guess.

### Non-Goals (v1)
- **Not** a general Overleaf API client (compiling, managing project settings, comment threads) — expose these later as optional extras, not core.
- **Not** trying to replicate Overleaf's rich-text track-changes UI. Track-changes support is a stretch goal (see §18).
- **Not** a multi-project sync manager in v1 — one daemon instance per project is the initial scope; multi-project orchestration is a thin wrapper you can add later.
- **Not** trying to handle binary assets (images, PDFs) with OT — those sync as whole-file uploads/downloads, which Overleaf's REST endpoints already support.


---

## 2. Prior Art — Read These Before Writing Code


This is the single most important section. Three things exist today that materially de-risk this project:

### 2.1 The protocol's reference implementation is open source
Overleaf Community Edition is AGPL-licensed, and the real-time layer is the *same code* the hosted `overleaf.com` service runs. You do not need to reverse-engineer a black box — you need to read source. Prioritize:

| Path (in `overleaf/overleaf` monorepo) | What it tells you |
|---|---|
| `services/real-time/app/js/WebsocketController.js` | Socket event names, what payload each expects, how updates are broadcast to a project "room" |
| `services/document-updater/app/js/ShareJsUpdateManager.js` | How an incoming text op is validated and applied server-side |
| `services/document-updater/app/js/sharejs/types/text.js` | The exact OT type — this is a ShareJS-lineage text OT (insert/delete/retain-style ops), **not** a CRDT |
| `services/document-updater/app/js/DiffCodec.js` | Reference logic for turning a "new full text" into a minimal OT op — mirror this in your client instead of inventing your own diff-to-op mapping |
| `libraries/ranges-tracker/` and `services/document-updater/app/js/RangesManager.js` | How tracked-changes / comment ranges are represented, if you pursue that later |

Treat the running production service as this code, deployed. Where behavior is ambiguous, the source is the authority, not guesswork.

### 2.2 Two actively maintained open-source clients already do the hard part
As of 2026 there are multiple Overleaf MCP servers built for AI coding agents. Two are notable because they use the **native Socket.IO/OT channel** (not the Git bridge) — the same approach this project needs:

- **`overleaf-mcp`** (npm: `@netique/overleaf-mcp`, AGPL-3.0) — a minimal Socket.IO client implemented directly over raw `ws` + `fetch` (no socket.io-client dependency), verified working end-to-end against `overleaf.com`. Its README explicitly documents:

  - It implements the **old Socket.IO 0.9 wire protocol** (pre-Engine.IO), not modern socket.io-client v4+. This is a critical, non-obvious detail — Overleaf has not migrated off this legacy transport, so a modern `socket.io-client` npm/pip package will *not* connect correctly out of the box.
  - Auth is via a captured browser session cookie (handles SSO/2FA/captcha by literally driving a real Chromium session once, then reusing the cookie), plus a CSRF token auto-discovered from a meta tag on the `/project` page.
  - Edits are computed via `diff-match-patch` against the last-known doc text, then submitted as an OT op over `applyOtUpdate`.
  - It explicitly credits `overleaf-workshop` and `overleaf/overleaf` source as its protocol reference — confirming §2.1's approach is the right one, not a shortcut.

- **A second, similarly-scoped "real-time MCP over native OT protocol for self-hosted Overleaf"** project exists and was actively updated as recently as a few months before this document was written — worth locating and diffing your understanding of the protocol against, since two independent implementations agreeing on wire details is strong signal.

- **`Overleaf Workshop`** (VS Code extension, AGPL, ~1.6k stars) — the original from which the above MCP servers borrowed protocol understanding. Its `docs/anatomy.md` and source under `src/api/` document the HTTP endpoints (project list, login, file tree) that complement the Socket.IO channel for things OT doesn't cover (uploads, project metadata, history). It's also the most relevant existing code for **§8.4's open question**, since it must keep a live file tree in sync with the browser to work at all.

**Implication for this project:** don't write an OT/Socket.IO client from a blank page. Port the client-side connection/auth/OT-op logic from `overleaf-mcp` (see §4 for exactly how), and focus your original engineering effort on the part that doesn't exist yet: **the filesystem-watching daemon and the local/remote convergence engine** (§8–10). That's the actual gap.


### 2.3 What does *not* exist yet (the real gap)
None of the above projects watch a real local directory and auto-sync on save without an explicit tool call. They're all pull-model: an agent or a human, on request, calls `edit_file` / `open_project` / clicks a button. This project's actual novel contribution is the push-model daemon wrapped around that already-solved protocol layer.

---


## 3. Language & Runtime Choice

**Recommendation: TypeScript/Node for v1.**

Reasoning:
- **Direct portability from prior art.** `overleaf-mcp` (§2.2) is TypeScript. Porting its connection handshake, Socket.IO 0.9 framing, and diff→op logic into your `connection/` and `diff/` modules is close to copy-adapt, not cross-language translation. That matters most in exactly the areas most likely to have subtle, hard-to-spot bugs if reimplemented from scratch.
- **`diff-match-patch`'s canonical, most battle-tested implementation is JS.** Other-language ports exist but are further from the reference.
- **Agent reliability.** Since you're vibecoding this, it matters which language your coding agent is most likely to produce *correct* async/event-driven state-machine code in on the first few passes. TypeScript/Node is generally the strongest fit for that combination (largest training exposure, mature async idioms, fast iterate-and-test loop).
- **Natural fit for the workload's shape.** The daemon is fundamentally an event multiplexer — filesystem events, socket events, debounce timers, all interleaved. Node's event loop is built for exactly this; `chokidar` (wrapping inotify) is mature and well-trodden for the watcher side.


Why not the alternatives for v1:

- **Rust / Go** would make a better long-term "install-and-forget" system daemon — static binary, low memory, no GC pauses, trivial systemd integration, and much easier to distribute to researchers who don't want to manage a Node install. But there's no existing reference client in either language to port from, so you'd be validating protocol correctness *and* translating languages at the same time — compounding risk in the phase (Phase 0–2, §16) where you can least afford it.
- **Python** has decent building blocks (`watchdog`, a `diff-match-patch` port, `websockets`) but is a weaker long-running-daemon citizen (GIL, per-machine venv/packaging friction for end users) without offsetting benefits over Node here.

**Practical path:** build and prove correctness in Node first. Once the protocol layer and OT state machine are locked and tested (post-Phase 2), consider a **hardening rewrite in Rust or Go purely for distribution** (see Roadmap Phase 5, §16) — at that point you're porting *known-correct* logic instead of inventing it, which is a much safer translation. Node 20+'s single-executable-application (SEA) support can also get you a reasonably distributable binary in the meantime without forcing that rewrite early.

---

## 4. Repository Strategy: Empty Repo, Not a Fork

**Start in a new, empty repository.** Do not fork `overleaf-mcp` or `overleaf-workshop`.


Why: both existing projects are shaped around a fundamentally different control flow than a daemon needs.
- `overleaf-mcp` is an MCP server — its architecture assumes "receive one discrete tool call, do a thing, return a result," often with connections spun up per call.
- `overleaf-workshop` is a VS Code extension — its architecture assumes VS Code's extension lifecycle and virtual filesystem provider API.

Neither assumes "maintain one long-lived socket connection and a persistent shadow-state machine reacting indefinitely to both filesystem events and server pushes," which is this project's actual shape. Forking either means stripping scaffolding that doesn't apply before you can start on the part that matters — and for a vibecoded project specifically, it means your coding agent spends its early effort understanding a stranger's unfamiliar architecture instead of reasoning about a small, purpose-built one it can hold in context.

**How to still get the benefit of prior art without forking:**
1. Clone `overleaf-mcp` locally as a **read-only reference**, not as a dependency or git remote of your project.
2. Give your coding agent narrow, file-scoped instructions — e.g. *"port the connection handshake and OT-op-encoding logic in `<specific files>` of this reference repo into our own `connection/` module, adapted to a persistent-connection daemon lifecycle"* — rather than *"build a Socket.IO 0.9 client from scratch."* This grounds the fiddly, easy-to-hallucinate part (protocol handshake, op encoding) in working code, without inheriting the reference project's overall shape.
3. Build the watcher, shadow store, and sync engine (§9–10) fresh — nothing existing does this part, so no reference structure to lean on there; this is where your original design effort (this document) should go.
4. Since you're porting real logic (not just protocol understanding, which isn't copyrightable) from AGPL code, carry over copyright/license headers on ported files and keep the whole project AGPL — consistent with §14.

**First concrete step in the new repo:** do the Phase 0 protocol spike (§16) before any daemon scaffolding — a minimal throwaway script that logs in, `joinProject`s, `joinDoc`s on one file, and prints its content + version, built by porting from the reference clone per the instruction above. This confirms §6 is still accurate against current Overleaf before you build anything on top of an assumption that might already be stale, and it can become the literal seed of your `connection/` module rather than being thrown away.

---


## 5. Legal / ToS Note (read once, decide, move on)

- Overleaf's Terms of Service govern automated access to the hosted service; a personal daemon authenticating as *you*, syncing *your own* projects, is a materially different situation from scraping or abusing the service, but it is still unofficial and could break without notice if Overleaf changes the protocol. Don't build in assumptions that this is officially sanctioned.
- Because your OT client logic will be derived from AGPL-licensed source (§2.1, §2.2), your project should be released under AGPL-3.0-or-later to stay compliant if you port any real code (not just protocol *understanding*, which isn't copyrightable, but actual logic/structure). See §14.
- Rate-limit yourself (§11.4). A daemon that reconnects aggressively or floods the server with per-keystroke updates is a bad citizen and the most likely way this class of tool gets blocked.

---

## 6. Wire Protocol Reference

*(Summarized from the public Socket.IO 0.9 spec plus the Overleaf-specific event names documented in §2.1/§2.2. Verify against current source before relying on exact byte formats — Overleaf can and does evolve this.)*


### 6.1 Transport

Socket.IO 0.9 predates Engine.IO. The handshake is a plain HTTP request, not part of the WebSocket upgrade itself:

```
GET /socket.io/1/?t=<timestamp>
Cookie: overleaf_session2=<session cookie>
```
Response body (plain text, colon-delimited):
```
<session-id>:<heartbeat-timeout>:<close-timeout>:<transports>

```
The client then opens a raw WebSocket to:
```
wss://www.overleaf.com/socket.io/1/websocket/<session-id>
```
with the same cookie attached to the upgrade request.

### 6.2 Frame format
Every message on the socket is a single line of the form:
```
<packet-type>:<message-id>:<endpoint>:<data>
```
Packet types relevant here: `1` connect, `2` heartbeat, `5` event (JSON `{name, args}`), `6` ack, `7` error. Example captured frames (from a real session, illustrating shape only):

```
5:::{"name":"connectionAccepted","args":[null,"P.6vLTpX18sx6gQxvDAAAS"]}
5:4+::{"name":"joinProject","args":[{"project_id":"<id>"}]}
```

The trailing `+` on a message id requests an ack callback.

### 6.3 Key events

| Direction | Event | Purpose |
|---|---|---|
| C→S | `joinProject` | Enter the project's collaboration "room"; `{project_id}` |
| C→S | `joinDoc` | Subscribe to a specific document (file); returns current text + version |

| C→S | `applyOtUpdate` | Submit a text OT op `{doc_id, op: [...], v: <base-version>}` |
| S→C | `otUpdateApplied` / `otUpdate` | An op (yours, acked, or a collaborator's) has been applied; carries new version |
| S→C | `connectionAccepted` | Handshake complete, gives you a client/connection id |
| C→S | `leaveDoc` | Unsubscribe |

### 6.4 The OT operation format
Ops are arrays of components against a versioned document, in the ShareJS text-OT tradition — each component is either a retain-count, an insert string, or a delete string/count, applied left-to-right against the document at a known base version `v`. The server rejects (or transforms) an op submitted against a stale `v`; your client must always track the last-confirmed version per document and never guess it.

**Do not hand-roll the diff→op algorithm.** Use `diff-match-patch` (Neil Fraser's library, BSD-licensed) to compute a minimal character diff between your last-synced shadow copy and the new local file content, then map that diff into insert/delete components. This is what every prior-art client above does, and matches what `DiffCodec.js` does server-side.

### 6.5 Project-structure events (needs verification — see §8.4)
Everything in §6.3–6.4 covers *content* changes to a document the client already knows about. Overleaf's real-time layer separately has to broadcast **project-structure** changes — a new file or folder created, a rename, a move, a delete — so every connected client's file tree (not just document contents) stays current. The exact event names for this weren't pinned down during this design pass. Before treating bidirectional sync as complete, confirm these directly against `WebsocketController.js` (§2.1) and cross-check against how `overleaf-workshop`'s file system provider stays current (§2.2) — it has to solve the identical problem to present a live file tree in VS Code. This has direct implications for the collaborator-workflow scenario in §8.4; don't assume the OT text channel alone gives you full bidirectional fidelity.

---

## 7. High-Level Architecture

```mermaid
flowchart TB
    subgraph Local["Local machine (e.g. your remote Linux box)"]
        FS["Filesystem\n(.tex, .bib files)"]
        Watcher["File Watcher\n(inotify)"]
        Shadow["Shadow Store\n(per-file: last-synced text + version)"]
        Diff["Diff Engine\n(diff-match-patch)"]
        SyncEngine["Sync Engine\n(OT state machine, §9)"]
        Conn["Connection Manager\n(Socket.IO 0.9 client, §6)"]
        CLI["CLI / Config\n(leafwright-sync start, status, init)"]
    end

    Overleaf["Overleaf real-time service\n(WebSocket, wss://.../socket.io/1/)"]


    FS -- "write event" --> Watcher
    Watcher --> Diff
    Shadow --> Diff
    Diff -- "OT op" --> SyncEngine
    SyncEngine <--> Conn
    Conn <-->|"WSS"| Overleaf
    SyncEngine -- "apply remote op" --> FS
    SyncEngine -- "update shadow" --> Shadow

    CLI --> SyncEngine
```


### Component summary

| Component | Responsibility |
|---|---|
| **File Watcher** | `inotify` (Linux) / equivalent; debounces rapid writes; ignores its own writes (see §10.1 loop-avoidance) |
| **Shadow Store** | Per-document: last text known to be in sync with the server, its OT version, and any in-flight (unacked) op — the classic "shadow copy" used in differential synchronization |
| **Diff Engine** | Local-buffer vs. shadow → minimal OT op, using `diff-match-patch` |
| **Sync Engine** | The OT client state machine (§9): owns the shadow, decides when to send, applies incoming remote ops, resolves the local file from the result |
| **Connection Manager** | Socket.IO 0.9 handshake, auth (cookie + CSRF), heartbeats, reconnect/backoff, event (de)serialization |
| **CLI/Config** | `leafwright-sync init` (link a local dir to a project + auth), `leafwright-sync start` (foreground/daemonized), `leafwright-sync status`, `leafwright-sync doctor` |

---

## 8. Data Flow


### 8.1 Local edit → Overleaf


```mermaid
sequenceDiagram

    participant Tool as opencode / editor / script
    participant FS as Filesystem
    participant W as Watcher
    participant SE as Sync Engine
    participant Conn as Connection Mgr
    participant OL as Overleaf server

    Tool->>FS: write main.tex
    FS-->>W: inotify IN_CLOSE_WRITE
    W->>W: debounce (e.g. 400ms)
    W->>SE: file changed: main.tex
    SE->>SE: diff(shadow, new content) -> op
    alt no op in flight for this doc
        SE->>Conn: applyOtUpdate(doc_id, op, v=shadow.version)
        Conn->>OL: send over WSS
        OL-->>Conn: otUpdateApplied (new version)
        Conn-->>SE: ack
        SE->>SE: shadow = new content, version = new version
    else op already in flight
        SE->>SE: buffer additional local diff, compose on ack
    end
```

### 8.2 Remote edit → local file

```mermaid
sequenceDiagram
    participant OL as Overleaf server

    participant Conn as Connection Mgr
    participant SE as Sync Engine
    participant FS as Filesystem

    OL-->>Conn: otUpdate(doc_id, op, from=<other client>)
    Conn-->>SE: remote op received

    SE->>SE: transform against any in-flight local op (OT)
    SE->>SE: apply op to shadow -> new shadow text
    SE->>FS: write file (mark as "self-write", see §10.1)
    FS-->>SE: (watcher ignores this write)
```


### 8.3 Concrete case: a collaborator edits directly in the browser
This is what G2 is actually for, so it's worth walking through explicitly rather than leaving it implicit in §8.2:

1. Your collaborator types in the Overleaf web editor.
2. Their browser's own OT client submits `applyOtUpdate` over *their* socket connection.
3. Overleaf's `document-updater` service applies/transforms it, bumps the document's version, and broadcasts `otUpdate` to every *other* client currently subscribed to that document/project room — which includes your daemon, provided it has done `joinProject` + `joinDoc` for that specific file.
4. Your Connection Manager receives the event and hands it to the Sync Engine, which transforms it against any outstanding local op you happen to have in flight at that moment (§9, transition 6) and applies it to the shadow.
5. The Sync Engine writes the resulting content to the local file (marked as a self-write per §10.1) — so the collaborator's edit shows up in your local `.tex` file on roughly the same latency as your own edits show up for them.


Two things this depends on, worth being explicit about:
- **The daemon has to be connected at the time.** If it's offline when the edit happens, it isn't lost — it's picked up by the §10.3 startup/reconnect reconciliation the next time the daemon connects — but it isn't "live" during the outage.
- **The daemon has to already be subscribed to that file.** `joinDoc` is per-document, so the daemon needs to subscribe to every file it's meant to mirror at startup, not just files you've personally edited locally.

If you and a collaborator edit the *same region* of the same file within the same round-trip window, that's not a special case to design around — it's exactly the scenario the OT transform step exists to resolve, the same mechanism that lets two humans co-edit in the browser today.

### 8.4 Gap: project-structure changes made by a collaborator
Everything in §8.3 covers *content* changes to files the daemon already knows about and has `joinDoc`'d. It does **not** cover a collaborator adding a new file, renaming one, or deleting one from the browser — that's a project-structure change, not a document-content OT op, and rides on the separate (currently unconfirmed) event family flagged in §6.5.

Practical v1 stance: don't silently ignore this. A daemon whose file *contents* stay perfectly synced but whose file *list* quietly goes stale the moment a collaborator adds a file is a confusing failure mode — worse than an honest limitation. Options, roughly in order of effort:
1. **v1 minimum:** poll the project's file list on a slow interval (e.g. every 30–60s) as a fallback, and log/surface when it detects a file present remotely but not locally (or vice versa), without trying to auto-resolve it.
2. **v1.x:** once §6.5 is confirmed, subscribe to the real structure-change events and handle new-file/rename/delete live, same as content changes.
This is also tracked as an open question in §18.

---

## 9. The Sync Engine: OT Client State Machine

This is the core correctness-critical component. Use the standard three-state model from client-side OT (the same model ShareJS/Overleaf's own web client uses), rather than inventing a new one:

- **`synchronized`** — shadow matches server exactly at version `v`. No op in flight.
- **`awaitingAck`** — one op has been sent to the server, not yet acknowledged.
- **`awaitingAckWithBuffer`** — an op is in flight *and* further local changes have accumulated since it was sent; the buffered changes are composed into a single pending op to send once the in-flight one is acked.

State transitions:
1. Local diff arrives while `synchronized` → send op, move to `awaitingAck`.
2. Local diff arrives while `awaitingAck` → compose into buffer, move to `awaitingAckWithBuffer`.

3. Local diff arrives while `awaitingAckWithBuffer` → compose into existing buffer, stay.

4. Ack arrives while `awaitingAck` → shadow updated, move to `synchronized`.
5. Ack arrives while `awaitingAckWithBuffer` → shadow updated, immediately send the buffered op, move to `awaitingAck`.

6. Remote op arrives at any point → **transform** it against whatever local op(s) are outstanding (if any) before applying to shadow, per standard OT transform rules; then re-diff the actual on-disk file against the new shadow in case the file changed on disk while this was happening, and re-enter the state machine at step 1–3 as needed.

Implement this per-document (per `.tex`/`.bib` file), not per-project — each file has its own version counter and its own shadow.

**Reference implementation to study line-by-line:** Neil Fraser's paper "Differential Synchronization" (Fraser, 2009) describes exactly this shadow + diff + patch model and is the correct academic grounding for §9 independent of Overleaf specifics — implement against that model, then adapt the wire format to Overleaf's specific op encoding (§6.4).

---

## 10. Correctness & Safety Details

### 10.1 Loop avoidance
Writing a remote update to disk will itself fire an inotify event. Before writing, record `(path, content_hash)` in a short-lived "self-write" set; when the watcher fires, check the set first and skip if it matches, then evict the entry. Do this with content hashing, not just a boolean flag+timer — timer-based suppression races under load.

### 10.2 Debouncing
Don't submit an op per keystroke-equivalent write. Coalesce writes to the same file within a short window (300–600ms is a reasonable default, configurable) before diffing. This also matters for tools like coding agents that may write a file multiple times in quick succession while iterating.

### 10.3 Startup reconciliation
On daemon start (and on reconnect after an outage), don't assume local and remote are in sync:
1. Fetch current server-side content + version for each watched doc (`joinDoc`).
2. Diff against the local on-disk file.
3. If identical: set shadow = that content, done.
4. If different: this is a **three-way merge** situation (local-only changes made while offline vs. remote-only changes made while offline) — do *not* silently pick a winner. Default behavior: write the remote version to a `.remote` sidecar (or use a proper 3-way merge if you have a common ancestor from local git history) and surface a clear conflict to the user/log rather than overwriting either side. Silent data loss is worse than requiring a manual resolve on the rare reconnect-after-divergence case.

### 10.4 Binary / non-OT files
Images, PDFs, and other binary assets aren't part of the OT text channel. Sync these via Overleaf's file upload/download REST endpoints on change, whole-file, with simple last-write-wins or a similar explicit policy — don't try to force them through the OT path.

### 10.5 What "no push/pull" actually still needs config

True zero-touch operation requires the daemon to already know: which local directory maps to which Overleaf project, and to have valid, refreshable credentials. That's a one-time `leafwright-sync init` (see §12), not an ongoing manual step — consistent with G1.

---


## 11. Connection Management

### 11.1 Authentication
Mirror the approach in §2.2: don't try to reimplement Overleaf's login form (SSO/2FA/captcha make this fragile). Use a one-time interactive login via a real, disposable browser profile (Chromium via CDP is what `overleaf-mcp` does) to capture the session cookie, store it locally (see §13 security), and re-trigger that flow automatically when the cookie expires (Overleaf cookies last on the order of days).


### 11.2 CSRF
Overleaf expects a CSRF token on state-changing requests, exposed via an `ol-csrfToken` meta tag on the logged-in `/project` page. Fetch and cache it alongside the session cookie.

### 11.3 Reconnection
On disconnect: exponential backoff (e.g. 1s, 2s, 4s... capped at ~60s, with jitter), and on successful reconnect always run the §10.3 reconciliation flow before resuming — never assume the shadow is still valid after a gap.

### 11.4 Rate limiting / good citizenship

- Debounce as in §10.2.
- Cap outbound ops to a sane ceiling (e.g. a handful per second per doc, well under anything that looks like abuse).
- Don't poll for anything you can subscribe to via the socket.
- Add a `User-Agent` / socket handshake identifier that's honest about what this is, so Overleaf's ops team (or future you, debugging) can identify this traffic if something goes wrong.

---

## 12. CLI / Project Shape

```
leafwright-sync/
├── src/

│   ├── connection/        # Socket.IO 0.9 client, auth, reconnect (§6, §11)
│   ├── sync_engine/        # OT state machine, shadow store (§9)
│   ├── diff/                # diff-match-patch <-> OT op mapping (§6.4)
│   ├── watcher/             # inotify wrapper, debounce, loop-avoidance (§10.1-10.2)
│   ├── reconciliation/      # startup/reconnect 3-way merge logic (§10.3)
│   ├── binary_sync/         # non-OT file upload/download (§10.4)
│   └── cli/                 # init, start, status, doctor
├── tests/
│   ├── unit/                # OT transform correctness, diff→op mapping

│   ├── integration/         # against a self-hosted Overleaf CE docker instance (see §15)
│   └── fuzz/                # concurrent local+remote edit interleavings
├── docs/
│   └── PROTOCOL.md           # your own running notes as you verify §6 against current Overleaf
└── LICENSE                   # AGPL-3.0-or-later
```


Minimal CLI surface for v1:
```
leafwright-sync init <local-dir>     # interactive: opens browser for login, pick a project, writes .leafwright-sync/config.json
leafwright-sync start                 # foreground; --daemonize for background
leafwright-sync status                 # per-file sync state, last-synced time, any pending conflicts
leafwright-sync doctor                 # connectivity + auth + protocol sanity checks

```

Config file (`.leafwright-sync/config.json`), analogous to `.overleaf/settings.json` used by Overleaf Workshop's local-replica mode:
```json
{
  "server": "https://www.overleaf.com",
  "project_id": "<id>",
  "watch_paths": ["**/*.tex", "**/*.bib"],
  "debounce_ms": 400,
  "cookie_path": "~/.config/leafwright-sync/cookie.json"
}
```

---

## 13. Security Considerations

- The session cookie is equivalent to a password for the account — store it with `0600` permissions, never log it, never send it anywhere but the Overleaf host it was captured for.
- Don't log full document contents at `info` level (they may be unpublished research). Log diffs/ops at `debug` only, and make it opt-in.
- Validate the server hostname before ever attaching the cookie (avoid accidentally leaking it to a misconfigured proxy).
- If you add a `--verbose`/debug capture-to-file mode for protocol debugging, redact cookie headers by default.

---

## 14. Licensing

Because the connection/auth/OT-op logic will be studied from, and likely partially ported from, AGPL-3.0 code (`overleaf/overleaf`, `overleaf-workshop`, `overleaf-mcp`), release this project under **AGPL-3.0-or-later**. Practical effect: anyone can use, study, modify, and self-host it; if someone runs a modified version as a network service others interact with, they must offer the modified source to those users. Running your own unmodified copy as a personal daemon isn't affected. Document this clearly in the README so downstream users understand the obligation before they build a hosted version of this on top.

---


## 15. Testing Strategy

- **Unit:** OT transform functions against known-good test vectors (port the test suite structure from `services/document-updater/test/unit/js/ShareJS/TextTransformTests.js` conceptually — same transform properties should hold).
- **Integration:** stand up a **self-hosted Overleaf Community Edition** instance via Docker (this is explicitly supported and documented) as your test target instead of hammering the real overleaf.com during development. Point `leafwright-sync` at it via `OL_BASE_URL`-equivalent config.
- **Concurrency fuzzing:** scripted scenario where a "fake collaborator" (a second lightweight client) and the daemon both mutate the same doc on overlapping windows; assert convergence (both ends reach identical text) after settling, not just "no crash."
- **Offline/reconnect scenarios:** kill the connection mid-edit, make local *and* simulate remote changes while disconnected, reconnect, assert the §10.3 reconciliation path triggers correctly rather than silently overwriting.

---


## 16. Phased Roadmap

**Phase 0 — Protocol spike (few days).** Get a minimal script to: log in, `joinProject`, `joinDoc` on one file, print its content + version. Confirms §6 is still accurate against current Overleaf before investing further. Build this by porting from the reference clone per §4, not from scratch.

**Phase 1 — One-way push MVP.** File watcher → diff → `applyOtUpdate`, no remote pull-down yet. Validates the core loop end-to-end (G1) against a real project. No conflict handling needed yet since remote isn't being applied locally.

**Phase 2 — Bidirectional sync.** Add `otUpdate` handling, shadow-based state machine (§9), loop avoidance (§10.1). This is the meaningful engineering core (G2) — includes the collaborator-edit path in §8.3.


**Phase 3 — Robustness.** Reconnection/backoff (§11.3), startup reconciliation (§10.3), binary asset sync (§10.4), CLI polish (§12).

**Phase 4 — Community-facing.** Docs, self-hosted CE test harness (§15), packaging (npm / Node SEA binary), project-structure sync per §8.4 once §6.5 is confirmed, optional: expose the same sync engine as MCP tools too (§17) so agents that prefer explicit calls over ambient file-watching can use the same core.


**Phase 5 — Optional hardening rewrite.** Once protocol handling and the OT state machine are proven correct in Node (§3), consider porting the core to Rust or Go purely for distribution characteristics (single static binary, lower resource use, easier install for researchers without a Node toolchain). At this point you're translating known-correct logic, not inventing it.

---


## 17. Optional Extension: Dual-mode with MCP

Since the connection/OT layer is the expensive part and is shared, consider structuring `sync_engine` + `connection` as an internal library package with two thin front-ends:
1. **Daemon** (this doc's primary target) — ambient, editor-agnostic, satisfies G1–G3.
2. **MCP server** — explicit tool calls (`read_file`, `edit_file`, `list_tracked_changes`, etc.), for agents that are already MCP-native and would rather call a tool than rely on a background process. This mirrors the shape of `overleaf-mcp`, but reusing your own OT client instead of depending on an external package.

This isn't required for v1, but designing the module boundary this way from the start avoids a rewrite if you want it later.

---

## 18. Open Questions to Resolve Early

1. **Track changes:** if the target project has track-changes enabled, should the daemon's edits land as direct writes or as pending suggestions (via the `meta.tc` mechanism referenced in §2.2)? This has real workflow implications for research collaborations and should be a config choice, not hardcoded.
2. **Multi-file atomicity:** LaTeX edits sometimes span multiple files (e.g. a rename touching `\input{}` references). OT here is per-document; there's no cross-document transaction. Decide whether v1 just accepts brief cross-file inconsistency windows or needs explicit ordering.
3. **Self-hosted CE protocol drift:** confirm whether Community Edition and the hosted cloud service have diverged at all in socket event shape — the CE codebase is your ground truth, but the hosted service could carry undisclosed hosted-only changes.
4. **Project-structure event names (§6.5, §8.4):** confirm the exact socket events Overleaf uses to broadcast a collaborator's new/renamed/deleted file before considering bidirectional sync feature-complete — this is the one part of collaborator-edit fidelity not yet grounded in the §2 research pass.

---

## 19. References

- Fraser, N. (2009). *Differential Synchronization.* — canonical shadow/diff/patch client sync model, directly applicable to §9.

- `overleaf/overleaf` (GitHub) — AGPL-3.0, primary protocol source of truth (§2.1).
- `overleaf-workshop/Overleaf-Workshop` (GitHub) — AGPL-3.0, VS Code client, original protocol documentation effort (§2.2), and the closest existing reference for the §8.4 project-structure-sync open question.
- `netique/overleaf-mcp` (GitHub, npm `@netique/overleaf-mcp`) — AGPL-3.0, minimal standalone Socket.IO 0.9 + OT client, closest existing prior art to this project's connection layer (§2.2, §6), and the recommended porting source per §4.
- `diff-match-patch` (Neil Fraser, BSD) — minimal diff library used for local-buffer-to-op computation (§6.4, §9).
- Overleaf official docs, "Collaborating in Overleaf" — confirms OT + WebSocket as the collaboration mechanism at a high level.
