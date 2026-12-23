# leafwright-sync — Headless Real-Time Sync Daemon for Overleaf

Part of [leafwright](../README.md): `leafwright sync` drives this daemon, so in a leafwright
project you rarely run it directly. It can also be used on its own. Setups made with its
earlier version (an `.olsync/` folder, `.olsyncignore`) are migrated on first use.

A background process that watches a local directory of `.tex`/`.bib`/asset files and mirrors every save to the corresponding Overleaf project **within ~1 second, with no manual push/pull**. It speaks Overleaf's own real-time protocol (Socket.IO 0.9 + Operational Transformation) directly — no Git bridge, no browser extension. It also pulls remote edits (from collaborators in the web editor) back down to disk, so the local folder and the Overleaf project stay convergent in both directions.

**Status:** v0.1 — core sync functional and live-tested against overleaf.com. See [Roadmap & Status](#roadmap--status).

## Roadmap & Status

| Milestone | Status | Notes |
|---|---|---|
| Phase 0 — protocol spike | ✅ done | Handshake, auth, joinDoc |
| Phase 1 — one-way push | ✅ done | Local save → Overleaf |
| Phase 2 — bidirectional sync | ✅ done | OT state machine, remote→local pull |
| Phase 3 — robustness | ✅ done | Reconnect/backoff, reconciliation, binary sync, CLI |
| Phase 4 — community-facing | 🔶 partial | Project-structure sync + docs done; packaging + CE verification pending |
| Phase 5 — hardening rewrite (Rust/Go) | ⏸ deferred | Optional; only after the Node core is battle-tested |

## Known limitations

- **Local rename** of a file is treated as delete+create (the new remote file starts empty); remote→local rename is clean.
- **One daemon instance per project** (multi-project orchestration is a thin future wrapper).
- **Track-changes** (`meta.tc`) not implemented; Overleaf's server rejects `meta` on `applyOtUpdate`.
- Tested against **overleaf.com**; Community Edition protocol drift (§18.3 of `DOC.md`) not yet verified (harness provided, needs Docker).

## Robustness & verification

- **Concurrency correctness:** the daemon never silently drops an edit. Its OT transform matches the server's same-position tiebreak exactly (verified against overleaf.com: the *incoming* op keeps the position, `transform(incoming, existing, 'left')`), so the optimistic shadow never diverges and the server never rejects our ops. When a version gap is detected it **resyncs** to the authoritative state instead of dropping. Verified by `npm run test:convergence` (asserts **all** local+remote markers survive — content completeness, not just equality) and `npm run test:fuzz` (randomized interleaved local + collaborator edits; asserts convergence AND zero server-side op rejections / forced disconnects).
- **Stale answers are not trusted:** overleaf.com now and then answers a document request with "version 0, empty" for a document that has content. The daemon asks again, and never overwrites a file with a version older than one it has already seen.
- **Long-idle zombie mitigation:** a periodic liveness probe (`OL_PROBE_INTERVAL_MS`, default 30 min) re-joins every doc — refreshing the room subscription and verifying the socket is responsive. If a probe `joinDoc` times out, the daemon forces a reconnect.

## Goals

- **Automatic:** file save → visible on the Overleaf web editor with no invoked command, in low-single-digit seconds
- **Bidirectional:** remote edits flow back down to local files
- **Editor-agnostic:** watches the filesystem, not a specific editor's API
- **Free-tier compatible:** no dependency on Overleaf's paid Git Sync feature
- **Self-hosted compatible:** works against Overleaf Community Edition / Server Pro as well as overleaf.com

## Requirements

- **Node.js ≥ 20**
- **A Chromium-based browser** (used once, at `init`, to sign in and capture your session cookie). Without one (a headless server, or `OL_LOGIN=paste`), `init` and `login` ask for the `overleaf_session2` cookie at a hidden prompt instead: copy its value from a browser where you're signed in to Overleaf (developer tools > Application > Cookies)
- An Overleaf account with a project you want to sync

## Quick Start

```bash
npm install
npm run build

# 1. Link the CLI (so `leafwright-sync` is on your PATH), or use `node dist/cli/index.js`:
npm link

# 2. Initialize a directory for syncing. This signs you in via a browser window
#    (once) and writes .leafwright-sync/config.json:
leafwright-sync init ./my-cv

# 3. Start the daemon in the background:
leafwright-sync start --daemonize
```

Edit any `.tex`/`.bib` file in `./my-cv` — the change reaches your Overleaf project within a second. Edits made by collaborators in the browser land back in your local files.

Check it's working:

```bash
leafwright-sync status    # per-file sync state + recent log
leafwright-sync log       # tail the daemon log
```

Stop it with `leafwright-sync stop`. Full command reference in [CLI](#cli); a deeper walkthrough is in [docs/USAGE.md](docs/USAGE.md).

## CLI

```
leafwright-sync init [<local-dir>] [<project-id>]   # write .leafwright-sync/config.json (browser login on first run)
leafwright-sync login                               # sign in again, e.g. after the session expired
leafwright-sync start [--daemonize]                 # run in foreground, or as a background daemon
leafwright-sync stop                                # stop a background daemon (SIGTERM, graceful)
leafwright-sync status                              # daemon PID + per-file sync state + recent log
leafwright-sync log [--lines=N]                     # tail the daemon log
leafwright-sync doctor                              # connectivity + auth + protocol sanity checks
leafwright-sync comments [--json] [--resolved]      # review comments: file, line, commented text, thread
leafwright-sync tui                                 # tmux workspace: file tree + editor + agent
```

All commands take an optional directory argument (default `.`).

### `init`

1. Ensures a valid session. If no session is stored, a Chrome window opens at your Overleaf login; once you reach the dashboard the cookie is captured automatically.
2. Resolves the project: an explicit `<project-id>` argument, or an interactive picker listing your projects.
3. Writes `.leafwright-sync/config.json`.

### `start`

Runs the daemon in the foreground (Ctrl-C stops it gracefully). With `--daemonize`, it forks a detached background process and records its PID in `.leafwright-sync/daemon.pid`, logging to `.leafwright-sync/daemon.log`. `daemonize` waits until the daemon reports it is running.

### `comments`

Lists the project's open review comments: for each, the file and line, the text it is
anchored to, and the thread's messages (`--resolved` includes resolved threads, `--json`
prints JSON). It reads the comment ranges from `joinDoc` and the threads from
`GET /project/:id/threads`, on its own connection, so it works while the daemon runs.
leafwright's `sync comments` and its `review_comments` MCP tool are built on it.

### `doctor`

Checks config, stored auth, socket connectivity, and `joinDoc` against the first document in the project. Useful for diagnosing login/connectivity problems before starting the daemon.

## TUI (`leafwright-sync tui`)

`leafwright-sync tui` opens a **tmux workspace** that mirrors Overleaf's layout: a live file tree with sync state on the left, your **system editor** in the center, and an **agentic coder** (opencode, Claude Code, Codex, …) on the right.

```
┌──────────────────┬──────────────────────────┬──────────────┐
│ ✓ main.tex       │   $EDITOR (vi/nano/…)    │  opencode    │
│ ↻ refs.bib       │   opens the selected     │  (or a thin  │
│ ▸ figures/       │   file; saves sync to    │   bar if no  │
│ · pic.png        │   Overleaf automatically │   agent)     │
└──────────────────┴──────────────────────────┴──────────────┘
```

- Requires **tmux**; if you have no agentic coder installed, the right pane collapses to a 4-column bar.
- **Enter** on a file opens it in the center editor pane (the daemon syncs your saves).
- **j/k** (or arrows) navigate, **l/h** (or arrows) expand/collapse folders.
- **q** detaches (the session — daemon, editor, agent — keeps running); **Q** kills the session. Re-run `leafwright-sync tui` to re-attach.
- **Ctrl-C** detaches, like `q`.

If a daemon isn't running, `tui` starts one first. The agent command is auto-detected; set `OL_TUI_AGENT` to a specific binary, or `0` to disable the agent pane.

## Configuration

Per-project settings live in `.leafwright-sync/config.json` inside your watch directory (written by `init`):

```json
{
  "server": "https://www.overleaf.com",
  "project_id": "<project id>",
  "watch_paths": ["**/*.tex", "**/*.bib"],
  "debounce_ms": 400,
  "cookie_path": ""
}
```

| Field | Purpose |
|---|---|
| `server` | Base URL of the Overleaf instance |
| `project_id` | The project to mirror |
| `watch_paths` | Globs of file extensions to sync as text documents (OT). Binary assets (images, `.pdf`, `.cls`, …) are always uploaded by name. |
| `debounce_ms` | Coalescing window for rapid consecutive saves |
| `cookie_path` | Reserved; session cookies are stored globally (below), not per project |

**Keeping files out of Overleaf:** list them in `.overleafignore` (gitignore syntax; `init` writes a template). By default `node_modules/`, venvs, `_minted*/`, `*.remote` sidecars and the compiled `X.pdf` next to `X.tex` are never uploaded. Files already in the Overleaf project always sync. See [docs/USAGE.md §5.1a](docs/USAGE.md#51a-overleafignore).

Your **session cookie** (and CSRF token) live in `~/.config/leafwright-sync/cookie.json` (or `$XDG_CONFIG_HOME/leafwright-sync/`), shared across projects for the same host. `leafwright-sync init` will not ask you to log in again for that host.

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `OL_BASE_URL` | `https://www.overleaf.com` | Override for self-hosted CE |
| `OL_LOGIN` | auto | `paste` to sign in by pasting the session cookie, `browser` to always open a browser; by default a browser when one can open, else paste |
| `OL_BROWSER` | auto-detected | Path to the Chromium binary used for login |
| `OL_CHROME_PROFILE` | `~/.config/leafwright-sync/chrome-profile` | Chrome user-data dir for the login window |
| `OL_INSECURE` | — | Set to `1` to ignore certificate errors (self-signed CE) |
| `OL_CSRF` | auto-discovered | Override CSRF token discovery |
| `OL_LOG_LEVEL` | `info` | `debug`, `info`, `warn`, `error` |
| `OL_PROBE_INTERVAL_MS` | `1800000` | Liveness probe interval (0 disables the probe) |
| `OL_POLL` | auto | `1` polls files every second instead of using the OS's change notifications (for network or container filesystems where those are unreliable); `0` forces native. Auto polls only for a Windows drive under WSL (`/mnt/c/...`) |
| `OL_TUI_AGENT` | auto-detected | Agentic-coder binary for the TUI's right pane; `0` disables it |
| `OL_TUI_REFRESH_MS` | `1000` | TUI tree/status/log refresh interval |

## Architecture

```
src/
├── connection/        # Socket.IO 0.9 client, auth, browser login, reconnect
├── sync_engine/       # OT state machine, shadow store, per-doc engine, mutex
├── daemon/            # orchestrator (project_sync), process manager, facade
├── diff/              # diff-match-patch <-> OT op mapping
├── ot/                # OT transform, applyOp, compose
├── watcher/           # file watching, debounce, loop-avoidance
├── reconciliation/    # startup/reconnect 3-way merge logic (git-aware)
├── binary_sync/       # non-OT file upload/download
├── dev/               # test collaborators and structure discovery tools
└── cli/               # init, start, stop, status, log, doctor
```

### Startup reconciliation (§10.3 of `DOC.md`)

On start and after reconnect, the daemon compares each local file against the server:

- **Identical** → synced
- **Local only** → server content written locally
- **Divergent + git repo** → deterministic 3-way merge (git HEAD as the common ancestor); if edits are disjoint both survive, if overlapping a `.remote` sidecar is written and a conflict is surfaced
- **Divergent + no git** → server content saved to `<file>.remote`, local preserved

Never silently overwrites local-only changes (G6). The same holds while running:

- **A send that fails or times out** is reconciled against the last text the server confirmed, so the edit is merged and sent again if it never arrived, and not duplicated if it did.
- **A file deleted on Overleaf** that still had unsynced local edits is kept as `<file>.unsynced` (ignored by sync); untracked files in a deleted folder are left alone.
- **A remote rename or move of a folder** carries every file under it to its new path.

## Development tooling

Drive the daemon without a browser:

```bash
# simulate a collaborator edit in the browser
npx tsx src/dev/fake-collaborator.ts <project_id> <doc_id> append "some text"
npx tsx src/dev/fake-collaborator.ts <project_id> <doc_id> replace "old" "new"
npx tsx src/dev/fake-collaborator.ts <project_id> <doc_id> insertat <offset> "text"
npx tsx src/dev/fake-collaborator.ts <project_id> <doc_id> set "full new content"
```

Other development helpers:

```bash
npm run dev:setup <project_id> [output_dir]      # pull project doc contents into a local test dir
npm run dev:cleanup <project_id>                 # remove leftover leafwright-sync-test-* docs from the project
```

### Tests

```bash
npm test                  # unit tests (OT transform, state machine, reconciliation, socket frames)
npm run test:convergence  # live: interleaved local+collaborator edits, asserts full content survives
npm run test:fuzz         # live: randomized local+collaborator edits, asserts convergence + no rejections
```

`test:convergence` and `test:fuzz` hit a real Overleaf project (the account whose cookie is stored); they create and delete throwaway documents.

## Protocol

This project speaks Overleaf's **Socket.IO 0.9** wire protocol directly (handshake via `fetch`, WebSocket upgrade via `ws@8`), because Overleaf's bundled `socket.io-client` fork drops the `Cookie` header on both transports and cannot authenticate from server-side code. See `docs/PROTOCOL.md` for the verified wire reference and `DOC.md` §6 for the full protocol design.

The connection/auth/OT-op logic is ported from [`overleaf-mcp`](https://github.com/netique/overleaf-mcp) (AGPL-3.0), which implements this protocol successfully against `overleaf.com`. The novel contribution of this project is the **filesystem-watching daemon and convergence engine** — nothing existing watches a real local directory and auto-syncs on save.

## Prior Art & Differentiation

The connection/auth/OT-op layer is the "already-solved" protocol surface — every Overleaf client must speak it. We built ours from (and credit):

- **`overleaf/overleaf`** (AGPL) — the server source of truth (`WebsocketController.js`, `ShareJsUpdateManager.js`, `DiffCodec.js`)
- **`overleaf-mcp`** (AGPL) — the connection handshake / OT client we ported from
- **`overleaf-workshop`** (AGPL) — tree events, REST endpoints, long-running-client behavior
- **`claudeleaf`** (MIT) — reconnect/robustness patterns studied (not ported)

What is **novel** here is the **push-model, filesystem-driven bidirectional sync daemon**:

| | claudeleaf / overleaf-mcp / overleaf-workshop | leafwright-sync |
|---|---|---|
| Model | **Pull** — explicit tool calls (`edit_file`, `cat`, …) | **Push** — ambient file watching |
| Trigger | Agent/human invokes a call | Save a `.tex` in any editor/script |
| Local dir | None — operate purely on Overleaf | Yes — watches a real directory |
| Remote→local | **No** — never write to disk | **Yes** — collaborator edits pull down |
| Shadow/convergence | Per-op only | Full 3-state OT state machine + shadow store |
| Startup/reconnect | No reconciliation | Git 3-way merge or `.remote` sidecar |

None of the existing clients watch a local directory and auto-sync both ways. That is the gap this project fills.

## License

**AGPL-3.0-or-later** — see [LICENSE](./LICENSE). Derived from AGPL-licensed prior art (`overleaf-mcp`, `overleaf-workshop`, `overleaf/overleaf`).
