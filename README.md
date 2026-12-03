# leafwright

Keep an agent-written paper honest. leafwright holds the paper, its sources and its
results in one project folder, and `leafwright check` fails when a claim in the paper
can't be traced to a page of a source.

It targets the failure strong models still have: not inventing papers, but
misremembering a detail from an appendix or a table. The agent copies a quote from the
page while it writes, and leafwright verifies the quote is really there.

Status: milestones 1-3 of the [design doc](https://claude.ai/artifact/6dbHBZvGUfyvX7hRzgLscm).
Sources are arXiv-only for now; more sources and Overleaf sync come next.

## What's in this repo

| Path | What | Language | License |
| --- | --- | --- | --- |
| `src/leafwright/` | The `leafwright` CLI: sources, claims, runs, build, check | Python | MIT |
| `src/leafwright/sources/` | Resolvers for DOIs, OpenReview, PubMed Central, proceedings pages; Semantic Scholar search and citations. From paperfetch; not yet wired into `ref add` (milestone 4) | Python | MIT |
| `skills/leafwright/` | Agent skill (SKILL.md) with the working rules; `init` writes the same text into each project as AGENTS.md | Markdown | MIT |
| `wireleaf/` | `olsyncd`, the Overleaf live-sync daemon that keeps `paper/` in sync with an Overleaf project. See [wireleaf/README.md](wireleaf/README.md) | TypeScript | AGPL-3.0 |

leafwright replaces two earlier tools: `fetch.py` (its arXiv fetching is now `leafwright ref`)
and [paperfetch](https://github.com/courecta/paperfetch) (its source resolvers live on in
`sources/`). wireleaf's history is merged in, so `git log` covers it.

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
leafwright ref add 1706.03762                 # PDF, page text, metadata, refs.bib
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

## Layout

```
leafwright.toml
paper/        main.tex, refs.bib and results.tex (both generated: don't edit)
refs/         refs.txt (key,url: the source of truth), <key>.pdf, <key>.pages.txt, <key>.meta.json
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

## Check rules

| Rule | Level | Fails when |
| --- | --- | --- |
| cite-resolves | error | a `\cite` key isn't in `refs.txt`, or its PDF is missing |
| quote-on-page | error | a claim's quote isn't on its stated page (or is under 12 characters) |
| quote-nearby | warning | the quote is found, but on a different page; the right page is suggested |
| bib-generated | error | `paper/refs.bib` differs from what `refs.txt` produces |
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
leafwright ref add <arxiv id|url>... [--key KEY]
leafwright ref list | remove <key> | sync [--force]
leafwright ref search <query> | find <text> [--key KEY] | page <key> <n>
leafwright claim add <id> --key K --page N --quote Q [--text T] [--force]
leafwright claim add <id> --run R --metric M [--text T]
leafwright claim list
leafwright run [--name NAME] [-q] [--timeout S] -- <command>
leafwright results [--all] [--json]
leafwright build [--json]
leafwright check [--json]
leafwright mcp                     # MCP server on stdio
```

All commands take `--project DIR` (default: `$LEAFWRIGHT_PROJECT`, else the nearest folder
up from the current one containing `leafwright.toml`).

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest                 # offline tests
.venv/bin/pytest -m network      # (none yet) tests that hit the network

cd wireleaf && npm ci && npm run typecheck && npm test    # the sync daemon (Node 20+)
```

Optional settings for the source resolvers (polite API use): `LEAFWRIGHT_MAILTO`,
`LEAFWRIGHT_S2_API_KEY`, `LEAFWRIGHT_RPS`; see `src/leafwright/sources/config.py`.
