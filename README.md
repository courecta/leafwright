# leafwright

Keep an agent-written paper honest. leafwright holds the paper, its sources and its
results in one project folder, and `leafwright check` fails when a claim in the paper
can't be traced to a page of a source.

It targets the failure strong models still have: not inventing papers, but
misremembering a detail from an appendix or a table. The agent copies a quote from the
page while it writes, and leafwright verifies the quote is really there.

Status: milestones 1-6 of the [design doc](https://claude.ai/artifact/6dbHBZvGUfyvX7hRzgLscm). The
benchmark ([bench/](bench/README.md)) has only pilot results so far, and Overleaf sync has
not yet been tested against a live Overleaf project from leafwright.

## What's in this repo

| Path | What | Language | License |
| --- | --- | --- | --- |
| `src/leafwright/` | The `leafwright` CLI: sources, claims, runs, build, check | Python | MIT |
| `src/leafwright/sources/` | Finding papers beyond arXiv: DOI, OpenReview and proceedings resolvers (from paperfetch), OpenAlex search and venues, supplementary material | Python | MIT |
| `bench/` | The detail-recall benchmark: questions on 40 papers (famous ones, and recent ones no model has memorised), each checked against its page, and the harness that scores agents with and without leafwright. See [bench/README.md](bench/README.md) | Python, YAML | MIT |
| `skills/leafwright/` | Agent skill (SKILL.md) with the working rules; `init` writes the same text into each project as AGENTS.md | Markdown | MIT |
| `sync/` | `leafwright-sync`, the Overleaf live-sync daemon behind `leafwright sync`: it keeps `paper/` in sync with an Overleaf project. See [sync/README.md](sync/README.md) | TypeScript | AGPL-3.0 |

leafwright replaces two earlier tools: `fetch.py` (its arXiv fetching is now `leafwright ref`)
and [paperfetch](https://github.com/courecta/paperfetch) (its source resolvers live on in
`sources/`). The sync daemon in `sync/` began as a separate project whose history is merged
in, so `git log` covers it. Setups made with its earlier version are migrated automatically
(`.olsync/` becomes `.leafwright-sync/`; an old `.olsyncignore` is still read).

## Install

```bash
uv tool install leafwright        # or: pip install leafwright
pip install 'leafwright[fast]'    # optional: PyMuPDF for better page text and page images
```

## With an agent

`leafwright init` sets a project up for agents:

- `AGENTS.md`: the working rules (cite only what's in `refs/`, quote from the page,
  numbers only from runs, done means `check` passes), plus a command reference.
- `CLAUDE.md`: imports `AGENTS.md`, so Claude Code reads it.
- `.mcp.json`: offers the `leafwright` MCP server to Claude Code in that folder.

The MCP server (`leafwright mcp`, stdio) exposes the same operations as the CLI:
`ref_search`, `ref_add`, `ref_find`, `ref_page` (the page's text and an image of it, with
PyMuPDF), `claim_add`, `run`, `results`, `build`, `check`, and the list/remove/sync tools.
`claim_add` over MCP has no `force`: an agent can't record a quote leafwright couldn't
verify. To register it elsewhere:

```bash
claude mcp add leafwright -- leafwright mcp
```

For agents outside a project, copy `skills/leafwright/` into `~/.claude/skills/`.

## Quick start

```bash
leafwright init my-paper && cd my-paper
leafwright ref add 1706.03762                 # PDF, page text, metadata, agent.bib
leafwright ref find "warmup_steps"            # -> vaswani2017attention p.7: ...
leafwright claim add warmup-steps --key vaswani2017attention --page 7 \
    --quote "warmup_steps = 4000" --text "The base model uses 4000 warmup steps."
```

In `paper/main.tex`, mark the sentence with the claim id:

```latex
We follow the original schedule~\cite[p.~7]{vaswani2017attention}. % claim: warmup-steps
```

Run experiments through leafwright, and log the numbers the paper reports:

```python
# code/train.py
from leafwright import log_metric
log_metric("acc", 91.93, fmt="{:.1f}")      # no-op when not under `leafwright run`
```

```bash
leafwright run --name base -- python code/train.py --seed 1
```

The paper never types those numbers; it uses the generated macro:

```latex
Our model reaches \result{base}{acc}\% accuracy. % claim: our-acc
```

Then:

```bash
leafwright build            # compile (latexmk or tectonic) and count pages
leafwright check            # human-readable; exit code 1 on errors
leafwright check --json     # for agents
```

## Sources

`ref add` takes an arXiv id or URL, a DOI, an OpenReview or proceedings URL (NeurIPS,
ICML/PMLR, ACL Anthology, CVF, JMLR), a bioRxiv/PMC link, or an exact title (matched
through OpenAlex; anything less than an exact match lists candidates instead of guessing).

- **The PDF** comes from the best open copy. For a DOI that is often the arXiv preprint,
  because publisher sites block downloads. Page numbers refer to the PDF in `refs/`.
  arXiv papers are pinned to a version (`refs.txt` records `.../abs/1706.03762v7`), so
  `ref sync` on another machine fetches the same PDF and claims keep their pages. Add
  `1706.03762v5` to choose a version.
- **The venue**: for arXiv papers, OpenAlex finds the published version (NeurIPS, ICML...)
  and `agent.bib` cites it as `@inproceedings` with the proceedings' own name, keeping the
  eprint fields. Papers whose published version OpenAlex keeps as a separate record stay
  `@misc`; add them by DOI to cite the venue.
- **Supplementary material** is fetched when the venue publishes it (NeurIPS, PMLR, CVF,
  ACL, OpenReview), as `refs/<key>.supp.pdf`; from a zip, its largest PDF. Its pages are
  `S1`, `S2`, ... everywhere: `ref find`, `ref page <key> S3`, claims (`page: S3`), and
  citations (`\cite[Supp.~p.~3]{key}`).
- **Paywalled papers**: `ref add <doi> --pdf <file>` uses a PDF you have. A paper no index
  has (a workshop paper, a thesis) is added the same way with its details:
  `ref add "<title>" --pdf <file> --authors "A. Lowe; B. Fung" --year 2026 --venue "..."`.
  Such a source is never looked up again; its refs.txt entry is `local:<key>`.
- **Withdrawn papers**: an arXiv paper whose latest version withdraws it is refused, with
  the reason. An earlier version added explicitly (`<id>v1`) is marked withdrawn in
  `ref list`, and `check` warns where it is cited (`source-withdrawn`).
- **Code**: `ref code <key>` clones the paper's own repository into `refs/code/<key>/`,
  read-only and pinned: `refs/code.txt` records the commit, the clones stay out of git, and
  `ref sync` restores them at that commit. The repository is the paper's link that says the
  code is there (or is named after the method, or owned by an author), or its Hugging Face
  Papers entry; when that is unclear it lists the candidates (`--candidates`) and you pick
  one with `--repo`. Files over 1 MB (data, weights) are left out; `--update` moves the pin
  to the latest commit. Nothing in a clone is run.
- **Claims about code**: `ref find "<words>" --code` searches the clones (key, file, line).
  A claim can cite a line instead of a page: `claim add <id> --key K --file src/models.py
  --line 498 --quote "self.n_window = 10"`. It prints a permalink to that line at the
  pinned commit; `check` verifies the quote is on that line (`code-quote-on-line`; a few
  lines off is `code-quote-nearby`), so moving the pin with `--update` shows which claims
  the new code no longer supports. The sentence cites `\cite{K}` with no page.
- **Search**: `ref search` uses OpenAlex (all venues, citation counts); `--source arxiv`
  and `--source semanticscholar` (set `LEAFWRIGHT_S2_API_KEY`) also work. An arXiv id or
  DOI as the query looks that paper up directly.

Upgrading a project from an earlier leafwright: `leafwright ref sync --refresh` looks every
paper up again for venues and supplements, keeps the PDFs (so claims keep their pages),
and regenerates `agent.bib`.

## Layout

```
leafwright.toml
paper/        the LaTeX ([paper] main names the main file; one file or split into \input files),
              agent.bib and results.tex (both generated: don't edit)
refs/         refs.txt (key,url: the source of truth), <key>.pdf, <key>.pages.txt, <key>.meta.json,
              <key>.supp.pdf and <key>.supp.pages.txt when there is supplementary material
notes/        claims.yaml
code/         experiments
results/      <run-id>/run.json (command, code fingerprint, git, exit code), metrics.json, log.txt
.build/       compiled PDF (not synced, not committed)
```

Each run has a name. `\result{base}{acc}` prints the metric from the *current* run named
`base`: the latest one that exited 0 and logged metrics. To cite an older run, pin it in
`leafwright.toml` under `[results.pins]`.

`<key>.pages.txt` is the PDF's text with a `=== page N ===` line before each page. It is an
index for grep and quote checking; read the PDF itself for figures and tables. Page numbers
are PDF pages counted from 1, not the numbers printed on the page.

## Overleaf

`paper/` can stay in live sync with an Overleaf project, so co-authors read and comment
in the browser while the agent edits files. leafwright drives
its sync daemon ([sync/](sync/README.md), `leafwright-sync`), which needs Node 20+:

```bash
cd sync && npm ci && npm run build && npm link       # once: puts `leafwright-sync` on PATH
leafwright sync setup --overleaf <project id>       # once per project: signs in, links paper/
leafwright sync start                                # background daemon; `sync stop` ends it
leafwright sync status                               # daemon, per-file state, conflicts, log
leafwright sync comments                             # open review comments: file, line, thread
```

The project id is the last part of the project's Overleaf URL. Signing in opens a
browser window; on a machine without one (a headless server), it asks instead for your
`overleaf_session2` cookie at a hidden prompt: sign in to Overleaf in a browser anywhere
and copy that cookie's value from the developer tools (Application > Cookies). When the
session expires, `leafwright sync status` says so and files show as `offline`;
`leafwright sync login` signs in again and a running daemon resumes by itself. `agent.bib` (every paper in
`refs/`) stays local: setup lists it in `paper/.overleafignore`. The paper's own `.bib`
is the authors'; ask the agent to merge what the paper cites from `agent.bib` into it.
`results.tex` reaches Overleaf like any edit.
Over MCP, agents get `sync_status` and `review_comments` (read-only): they address each
comment in the files and leave resolving threads to people. When an Overleaf edit and a
local one overlap, the daemon keeps the local file and saves Overleaf's as `<file>.remote`;
`check` fails until it is merged and deleted. Overleaf is optional: without it, `paper/`
is a normal LaTeX folder.

## Adopting an existing paper

A paper written before leafwright cites the authors' own `.bib` and states facts nobody
recorded claims for, so `check` would report hundreds of errors. Two steps adopt it
without rewriting it:

```bash
leafwright ref import --dry-run    # what would happen: entries found, already there, bib only
leafwright ref import              # the .bib files the main paper uses, or name them
leafwright check --baseline        # in a terminal: record what's already in the paper
```

`ref import` looks each entry up (DOI, arXiv id, URL, then title, which must match the
entry's) and fetches it like `ref add`, keeping the authors' key: one that isn't a safe
file name (`em:86`), or names a paper already in `refs/`, becomes an alias in
`refs/aliases.txt`. An entry it can't fetch (a book, a website, a paywalled paper) is kept
*bib only*: citing it passes `check`, a claim about it is refused until its PDF is added
(`ref add <key> --pdf <file>`). Running it again retries the bib-only entries.

`check --baseline` records the current findings in the paper's LaTeX in
`notes/baseline.yaml`, by rule, file and line text. After that `check` reports only new
findings and a count of the recorded ones; `check --all` lists them all. Editing a line
makes its findings new, so whoever changes a sentence answers for it. Only a person can
write the baseline: it needs a terminal and a typed `yes`, and there is no MCP tool for it.

## Check rules

| Rule | Level | Fails when |
| --- | --- | --- |
| cite-resolves | error | a `\cite` key isn't in `refs.txt`, or its PDF is missing |
| quote-on-page | error | a claim's quote isn't on its stated page (or is under 12 characters) |
| quote-nearby | warning | the quote is found, but on a different page; the right page is suggested |
| bib-generated | error | `paper/agent.bib` differs from what `refs.txt` produces |
| paper-main | error / warning | `[paper] main` names a missing file (error); it's unset and `paper/` holds several documents, so the agent should ask which is the paper (warning) |
| supp-fetched | warning | a cited paper's supplementary material exists but isn't on disk |
| claim-marked | error / warning | a `% claim:` id has no entry or ids repeat (error); an entry is never marked (warning) |
| sentence-matches-claim | error | a claimed sentence states a number that none of its claims' quotes contain |
| cite-matches-claim | error | a claimed sentence doesn't cite the claim's source, or cites it at a different page |
| fact-unmarked | error | a line cites a source and states a number, but carries no `% claim:` |
| code-matches-claim | error | a line in `code/` marked `# claim: <id>` has a number that isn't in the claim's quote |
| results-generated | error | `paper/results.tex` differs from what `results/` produces |
| result-exists | error | `\result{run}{metric}`, or a result claim, names a run or metric that doesn't exist |
| number-from-macro | error | a decimal or percentage is typed into a table that uses `\result`, a result claim's line doesn't use its macro, or a run's value is copied into the text |
| results-fresh | error | a cited run was made with different code than `code/` holds now (pin it to keep it on purpose) |
| page-budget | error / warning | main text exceeds `paper.page_limit` (error); not built, or the build is stale (warning) |
| sync-conflict | error | the sync daemon saved Overleaf's version of an overlapping edit as `<file>.remote`, or kept local edits to a file deleted on Overleaf as `<file>.unsynced` |

A sentence is the text a `% claim:` marker vouches for: its line plus the lines of the same
sentence above it, back to a blank line, a heading or another marker. Numbers in table and
figure references (`Table~3`), labels, citation pages and model names (`GPT-2`) are not
counted as facts. A number that is ours or common knowledge can be allowed by ending its
line with `% leafwright: literal`. In a results table, a row with another paper's numbers
needs a `% claim:` like any sentence.

`check` verifies that evidence exists and that sentences agree with their quotes on
numbers. It does not verify that a quote *means* what the sentence says; that stays with
the author and the reviewer.

Quote matching ignores case, whitespace, ligatures, dash and quote styles and hyphenated
line breaks, and tolerates small text-layer noise (90% similarity). **Numbers must match
exactly**: "a BLEU score of 41.8" fails against a page that says 41.0.

## Commands

```
leafwright init [dir] [--overleaf ID]
leafwright ref add <arxiv id|doi|url|title>... [--key KEY] [--pdf FILE [--title T --authors 'A; B' --year Y --venue V]]
leafwright ref list | remove <key> | sync [--force] [--refresh]
leafwright ref code <key> [--repo URL] [--candidates] [--update] [--max-mb N]
leafwright ref import [file.bib ...] [--dry-run] [--no-retry] [--json]
leafwright ref search <query> [--source openalex|arxiv|semanticscholar]
leafwright ref find <text> [--key KEY] [--code] | page <key> <n|Sn> [--image] [--region R]
leafwright claim add <id> --key K --page N|SN --quote Q [--text T] [--force]
leafwright claim add <id> --key K --file F --line N --quote Q [--text T] [--force]
leafwright claim add <id> --run R --metric M [--text T]
leafwright claim list
leafwright run [--name NAME] [-q] [--timeout S] -- <command>
leafwright results [--all] [--json]
leafwright build [--json]
leafwright check [--json] [--all] | --baseline
leafwright sync setup [--overleaf ID] | login | start | stop | status [--json]
leafwright sync comments [--resolved] [--json]
leafwright mcp                     # MCP server on stdio
```

All commands take `--project DIR` (default: `$LEAFWRIGHT_PROJECT`, else the nearest folder
up from the current one containing `leafwright.toml`).

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest                 # offline tests
.venv/bin/pytest -m network      # (none yet) tests that hit the network

cd sync && npm ci && npm run typecheck && npm test        # the sync daemon (Node 20+)
```

Optional settings for the source resolvers (polite API use): `LEAFWRIGHT_MAILTO`,
`LEAFWRIGHT_S2_API_KEY`, `LEAFWRIGHT_RPS`; see `src/leafwright/sources/config.py`.
