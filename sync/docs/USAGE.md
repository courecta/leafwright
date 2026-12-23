# leafwright-sync — In-Depth Usage Guide

This guide covers everything you need to actually use `leafwright-sync` day-to-day: installation, login, the sync model, per-file behavior, troubleshooting, and the internals you'll want to know when things go wrong.

## 1. Installation

### Requirements

- **Node.js ≥ 20** (tested on Node 22/24; requires `fetch`, `FormData`, `Blob`, and `ws` — all present by default).
- **A Chromium-based browser** (Chrome, Edge, or a Chromium build) reachable from the shell. Used **once** at `init` to capture your Overleaf session cookie. If Chrome is installed in a non-default location, point `OL_BROWSER` at the binary.

### Install from source

```bash
git clone <repo> leafwright-sync
cd leafwright-sync
npm install
npm run build
npm link            # puts `leafwright-sync` on your PATH (optional; or use `node dist/cli/index.js`)
```

Verify the install:

```bash
leafwright-sync doctor --help     # not a real flag; instead:
node dist/cli/index.js    # prints the help text
```

> **From anywhere:** once a directory has been `init`'d it is registered globally
> (`~/.config/leafwright-sync/projects.json`). After that `leafwright-sync start`, `leafwright-sync stop`,
> `leafwright-sync status` and `leafwright-sync log` with **no directory argument** mean
> "all registered projects" — so a single `leafwright-sync start` / `leafwright-sync stop` from
> any shell controls every project. Pass an explicit `<dir>` or `--all` to be
> specific.

## 2. Your first sync

### 2.1 Initialize a directory

```bash
mkdir ~/cv && cd ~/cv
leafwright-sync init .
```

What happens:

1. If you have no stored session for `www.overleaf.com`, a **Chrome window opens** at the Overleaf login page. Log in (or continue an existing session). The window closes itself automatically once you reach the project dashboard.
2. `leafwright-sync` lists your projects and prompts you to pick one (or paste an ID).
3. It writes `.leafwright-sync/config.json` in `~/cv`.

If you already know the project ID, skip the picker:

```bash
leafwright-sync init . <project_id>
```

The session cookie is stored once, globally, at `~/.config/leafwright-sync/cookie.json`. Future `init` runs against the same host will **not** re-open the browser.

### 2.2 Start the daemon

```bash
# foreground (good for first runs / watching logs live)
leafwright-sync start .

# background (normal usage)
leafwright-sync start . --daemonize
```

On start the daemon:

1. Reconnects to Overleaf and joins the project room.
2. Reads the project's file tree and **reconciles** every local file against the server (§4).
3. Starts watching the directory.

### 2.3 Verify it works

```bash
leafwright-sync status .
```

You'll see the daemon PID and, per file, its sync state (`synchronized`, `awaitingAck`, …) and server version. Edit a `.tex` file; within ~1 second it appears on Overleaf. Have a collaborator type in the browser; within a second it lands in your file.

### 2.4 Stop the daemon

```bash
leafwright-sync stop .
```

`stop` sends SIGTERM and waits for a graceful shutdown (up to 5 s), then SIGKILL if needed. Running `start` again reuses the same directory/config.

## 3. The sync model

`leafwright-sync` is a **push daemon**, not a sync tool like `rsync` or a plugin:

- It watches a **directory** (not a specific editor).
- On every save it diffs your file against its last-known server state (the **shadow**) and sends only the **change** as an OT op.
- It receives a live stream of ops from other collaborators in the room and applies them to your local files.
- It never does full-file overwrites during normal operation — only small OT ops. This is what keeps concurrent edits from clobbering each other (see [Concurrency & correctness](#6-concurrency--correctness)).

Because it speaks Overleaf's real-time protocol directly, it behaves exactly like another browser tab in the same project — including showing up in the collaborator list.

### 3.1 What syncs

| Kind | Examples | How |
|---|---|---|
| Text documents | `.tex`, `.bib` (anything matching `watch_paths`) | OT ops, character-precise |
| Binary assets | `.png`, `.jpg`, `.pdf`, `.svg`, `.cls`, … | Whole-file upload/download on change |
| Local-only new file | a `.tex` you create, e.g. `sections/intro.tex` | Created in Overleaf at the same path; missing folders are created first. Skipped if `.overleafignore` matches it |
| Remote new file | a collaborator adds one | Downloaded/written to your local dir |
| Deletes | file removed locally | Removed from Overleaf (after a 1.5 s grace to avoid truncate-rewrite false positives) |
| Renames/moves (remote) | collaborator renames | Mirrored to the local filesystem |

### 3.2 Latency & debounce

Saves are debounced by `debounce_ms` (default 400 ms) so rapid saves coalesce into one network op. After the op is acknowledged by the server you're back in sync. End-to-end latency is typically < 1 s.

## 4. Startup reconciliation (§10.3)

When the daemon starts (or reconnects), it cannot assume your local files match the server. For each text document it compares local vs. server and applies one of these outcomes:

| Local | Server | Result |
|---|---|---|
| identical | identical | in sync, no action |
| missing | has content | server content written to disk |
| has content | identical | nothing to do (already synced) |
| diverged + git repo | — | **3-way merge** using `git HEAD` as the common ancestor; disjoint edits both survive, overlapping edits become a `.remote` conflict sidecar |
| diverged, no git | — | server copy saved as `<file>.remote`, local file untouched |

**Guarantee:** local-only changes are never silently overwritten. If the daemon cannot prove the merge is safe, it preserves your file and surfaces the server copy as a `.remote` sidecar, then logs a `CONFLICT` line.

> Tip: keep your watch directory inside a git repo to get automatic 3-way merges on conflicts instead of sidecar files.

## 5. Configuration reference

### 5.1 `.leafwright-sync/config.json`

```json
{
  "server": "https://www.overleaf.com",
  "project_id": "abc123...",
  "watch_paths": ["**/*.tex", "**/*.bib"],
  "debounce_ms": 400,
  "cookie_path": ""
}
```

- **`watch_paths`** controls which files are treated as **OT text documents**. Any file *not* matching these globs is treated as a binary asset and synced whole-file — so an image is uploaded even if `watch_paths` only lists `.tex`.
- Binary extensions are fixed: `.png .jpg .jpeg .gif .svg .pdf .eps .bmp .tiff .ico .woff .woff2` (see `src/binary_sync/assets.ts`). Other non-text extensions (e.g. `.csv`) are **not** watched unless added to `watch_paths`.
- **`cookie_path`** is reserved; cookies are stored globally per-host (see below).

### 5.1a `.overleafignore`

A `.overleafignore` file in the watch directory lists local files that must **never be created in Overleaf**. `leafwright-sync init` writes a commented template. It uses `.gitignore` syntax: `name` matches at any depth, `dir/` matches directories only, a leading or inner `/` anchors to the root, `*`/`?` stay within one path segment, `**` crosses directories, `!pattern` re-includes, and the last matching rule wins. A file inside an ignored directory can't be re-included.

```gitignore
papers/                 # downloaded reference PDFs
build/
!figures/diagram.pdf    # re-include a standalone TikZ figure
```

Built-in rules apply when none of yours match (so `!pattern` overrides them): `node_modules/`, `__pycache__/`, `venv/`, `.venv/`, `_minted*/`, `*.synctex.gz`, `*.remote` conflict sidecars, and **`X.pdf` when `X.tex` sits beside it**, which is what a local `latexmk`/`pdflatex` build produces.

Notes:
- The ignore list only stops *new* local files. A file that already exists in the Overleaf project keeps syncing in both directions even if a rule matches it.
- Edits to `.overleafignore` apply to new files right away. Ignored directories aren't watched at all (which keeps polling cheap), so after *un-ignoring* a directory, restart the daemon to pick up the files already inside it.

### 5.2 Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `OL_BASE_URL` | `https://www.overleaf.com` | Override for self-hosted CE. `init` and `start` both respect it. |
| `OL_BROWSER` | auto-detected | Path to the Chrome/Chromium binary used for the login window. |
| `OL_CHROME_PROFILE` | `~/.config/leafwright-sync/chrome-profile` | Chrome user-data dir. If login is flaky, point this at a fresh path. |
| `OL_INSECURE` | unset | `1` disables certificate checks (self-signed CE). |
| `OL_CSRF` | auto-discovered | Override the CSRF token. |
| `OL_LOG_LEVEL` | `info` | `debug` enables per-op logging (very chatty but invaluable for diagnosing sync issues). |
| `OL_PROBE_INTERVAL_MS` | `1800000` | Liveness probe interval. Set `0` to disable the probe. |

### 5.3 Stored session

- Global (shared across projects): `~/.config/leafwright-sync/cookie.json` (or `$XDG_CONFIG_HOME/leafwright-sync/`), mode `0600`.
- Per-project runtime state lives **inside** the watch directory: `.leafwright-sync/daemon.pid`, `.leafwright-sync/daemon.log`, `.leafwright-sync/status.json`.

If your session expires, the daemon pauses, and `status` says since when and shows files as `offline`. Run `leafwright-sync login`: the daemon notices the new session within seconds, reconnects and reconciles every file.

## 6. Concurrency & correctness

Two writers editing the same document at the same time is the normal case — you and a collaborator. `leafwright-sync` handles it with a proper OT state machine:

- Every document has a **shadow**: what the daemon believes the server content and version are.
- Local edits are diffed against the shadow and sent as OT ops (`applyOtUpdate`).
- Remote ops are OT-transformed against any in-flight local op before being applied, and the result is written to disk.
- The transform matches the server's tiebreak for same-position inserts exactly (verified live). This is the difference between a working sync and silent corruption: **if the daemon guessed the ordering wrong, the server rejects the op and the connection drops.**

What you should expect during concurrent editing:

- **Both edits land.** The daemon never drops a collaborator's edit to "win" the race; it merges and, when needed, resyncs to the authoritative server state.
- **Order may differ from what either side typed.** Same-position concurrent inserts resolve in server order. This is normal OT behavior; nothing is lost.
- **Version gaps trigger a resync**, not a blind overwrite. The daemon re-fetches the document, reconciles the local file (3-way merge if possible), and continues.

The strongest guarantees are verified by the test suite (§9): the convergence test asserts that **every** local and remote marker survives (content completeness), and the fuzzer asserts **zero** server-side op rejections or forced disconnects under randomized concurrent editing.

## 6.5 The terminal UI (`leafwright-sync tui`)

`leafwright-sync tui [dir]` opens a full-screen tmux workspace in the spirit of Overleaf's three-column layout: your project tree on the left, your editor in the center, and an agentic coder on the right.

### Prerequisites

- **tmux** (any recent version). The TUI builds its layout with tmux panes, so it requires tmux; if it's missing the command fails with a clear message.
- Optional: an agentic coder on your PATH — `opencode`, `claude-code`, `claude`, `codex`, or `cody` are auto-detected in that order. If none are found, the right pane collapses to a thin 4-column bar so the layout stays balanced.

### Layout & keys

```
┌──────────────────┬──────────────────────────┬──────────────┐
│ ✓ main.tex       │   $EDITOR (vi/nano/…)    │  opencode    │
│ ↻ refs.bib       │   opens the selected     │  (agent TUI) │
│ ▸ figures/       │   file; saves sync to    │              │
│ · pic.png        │   Overleaf automatically │              │
└──────────────────┴──────────────────────────┴──────────────┘
```

| Key | Action |
|---|---|
| `j` / `k` or ↑/↓ | Move up/down the tree |
| `Enter` / `o` | Open the selected file in the editor pane; toggle folders |
| `l` / `→` | Expand a folder |
| `h` / `←` | Collapse a folder |
| `q` or `Ctrl-C` | Detach — session keeps running (daemon, editor, agent) |
| `Q` | Kill the whole session |

The left pane shows each document with a sync-state icon: **✓** synchronized, **↻** awaiting acknowledgement, **✗** conflicted (a `.remote` sidecar exists). The bottom of the pane is a live tail of `daemon.log`, so you watch pushes and pulls happen in real time.

### How the editor pane works

Selecting a file and pressing Enter respawns the editor pane with `$EDITOR <file>` (falling back to `VISUAL`, then `vi`). Because the pane runs a real terminal editor, everything your editor supports (undo, search, plugins) just works — and when you save, the daemon syncs the file to Overleaf and the tree icon flips back to ✓. Editing is delegated to your editor, not reimplemented.

### Agent pane

If an agentic coder is installed, the right pane runs it with the watch directory as its working directory, so you can ask it to edit files, and its changes flow through the same filesystem → daemon → Overleaf pipeline. `OL_TUI_AGENT` overrides detection (set to a binary name, or `0` to disable the pane).

### Session lifecycle

- The tmux session is named `leafwright-sync-<sha1(dir)[:8]>` and **persists across detaches**.
- `q` / `Ctrl-C` detaches your client; the daemon, editor, and agent keep running. Re-run `leafwright-sync tui` to re-attach.
- `Q` kills the session (editor + agent panes). The background daemon itself is unaffected; stop it with `leafwright-sync stop`.
- If no daemon is running when you launch `tui`, one is started automatically.

### Troubleshooting

- **"no config at …"** — run `leafwright-sync init` for the directory first.
- **"Command failed: tmux …"** — tmux isn't installed, or the session name collided. Check with `tmux ls`.
- **No right pane content** — no agent detected; either install one or set `OL_TUI_AGENT`. The pane becomes a thin bar.
- **Editor doesn't open the file** — `$EDITOR`/`$VISUAL` unset and `vi` unavailable. Set `EDITOR` to an installed editor.

## 7. Operation & troubleshooting

### 7.1 Where to look when something seems wrong

1. `leafwright-sync status .` — is the daemon running? Are files `synchronized`? How stale is the status snapshot?
2. `leafwright-sync log . --lines=50` — the daemon log tail.
3. Set `OL_LOG_LEVEL=debug` and restart the daemon for per-op detail:
   ```bash
   OL_LOG_LEVEL=debug leafwright-sync start .
   ```
4. `leafwright-sync doctor .` — independent checks of config, auth, socket, and joinDoc.

### 7.2 Common symptoms → causes

| Symptom | Likely cause | Fix |
|---|---|---|
| `init` browser never closes / times out | Chrome already running on the host (WSL), profile locked | Close host Chrome, or set `OL_CHROME_PROFILE` to a new path |
| `Auth: FAIL` in `doctor` | Session expired | Re-run `init` |
| `No daemon running (stale PID)` in status | Previous daemon was killed ungracefully | Just `start` again; stale PID files are cleaned automatically |
| Files not appearing on Overleaf | Watch glob doesn't include the extension | Add it to `watch_paths`, or it may be a binary extension (fixed list) |
| `.remote` sidecar appears on start | Startup conflict: local and server diverged with no safe merge | Review both, delete the sidecar, re-run |
| `CONFLICT` in the log during normal operation | A genuine overlapping concurrent edit | Resolve manually; the `.remote` file holds the server version |
| Sync stops silently after hours | Socket went half-open (zombie) | The liveness probe handles this automatically; verify with `OL_PROBE_INTERVAL_MS` a short interval if you want to watch it |

### 7.3 Logging levels

- `debug` — every op, every transform, every watcher event. Use when diagnosing a specific file.
- `info` — lifecycle events: connect, sync per file, remote edits, resyncs.
- `warn` — hash mismatches, conflicts, failed retries, zombie detection.
- `error` — op failures, resync failures, fatal connection exhaustion.

## 8. Working with self-hosted Overleaf (CE)

The connection layer is `OL_BASE_URL`-driven, so pointing at a Community Edition instance is mostly configuration:

```bash
export OL_BASE_URL=http://localhost:8080
leafwright-sync init ./my-dir        # browser opens at your local CE login
leafwright-sync start ./my-dir
```

A Docker Compose file for a throwaway CE instance is included at `tests/integration/ce/docker-compose.yml` (needs Docker; first boot takes a few minutes). Note: CE protocol drift from the hosted service is not yet verified — see `DOC.md` §18.3.

## 9. Tests

```bash
npm test                  # unit tests — no network
npm run test:convergence  # live, needs a stored session + a real project named "CV"
npm run test:fuzz [n] [seed]   # live fuzzing, n iterations (default 40)
```

- **Unit tests** cover the OT transform, state machine, reconciliation, diff→op mapping, and socket framing. They run offline.
- **Convergence** creates a throwaway document, then interleaves local-file edits with fake-collaborator (server-side) edits and asserts **all** markers survive on both ends.
- **Fuzz** does the same with randomized operations (append/insert/delete/replace) and also fails if the daemon's ops are ever rejected by the server.

The tests use the credentials already stored by `init` (they hit the account whose cookie is in `~/.config/leafwright-sync/`). They never touch your real files — everything runs in temporary directories and throwaway docs that are deleted afterwards.

## 10. Uninstalling

```bash
leafwright-sync stop .
rm -rf ~/.config/leafwright-sync        # session + chrome profile
rm -rf <watch-dir>/.leafwright-sync       # per-project runtime state
```
