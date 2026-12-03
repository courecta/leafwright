# leafproof

Keep an agent-written paper honest. leafproof holds the paper, its sources and its
results in one project folder, and `leafproof check` fails when a claim in the paper
can't be traced to a page of a source.

It targets the failure strong models still have: not inventing papers, but
misremembering a detail from an appendix or a table. The agent copies a quote from the
page while it writes, and leafproof verifies the quote is really there.

Status: milestones 1-2 of the [design doc](https://claude.ai/artifact/6dbHBZvGUfyvX7hRzgLscm).
Sources are arXiv-only for now; MCP and Overleaf sync come next.

## Install

```bash
uv tool install leafproof        # or: pip install leafproof
pip install 'leafproof[fast]'    # optional: PyMuPDF for better page text
```

## Quick start

```bash
leafproof init my-paper && cd my-paper
leafproof ref add 1706.03762                 # PDF, page text, metadata, refs.bib
leafproof ref find "warmup_steps"            # -> vaswani2017attention p.7: ...
leafproof claim add warmup-steps --key vaswani2017attention --page 7 \
    --quote "warmup_steps = 4000" --text "The base model uses 4000 warmup steps."
```

In `paper/main.tex`, mark the sentence with the claim id:

```latex
We follow the original schedule~\cite[p.~7]{vaswani2017attention}. % claim: warmup-steps
```

Run experiments through leafproof, and log the numbers the paper reports:

```python
# code/train.py
from leafproof import log_metric
log_metric("acc", 91.93, fmt="{:.1f}")      # no-op when not under `leafproof run`
```

```bash
leafproof run --name base -- python code/train.py --seed 1
```

The paper never types those numbers; it uses the generated macro:

```latex
Our model reaches \result{base}{acc}\% accuracy. % claim: our-acc
```

Then:

```bash
leafproof build            # compile (latexmk or tectonic) and count pages
leafproof check            # human-readable; exit code 1 on errors
leafproof check --json     # for agents
```

## Layout

```
leafproof.toml
paper/        main.tex, refs.bib and results.tex (both generated: don't edit)
refs/         refs.txt (key,url: the source of truth), <key>.pdf, <key>.pages.txt, <key>.meta.json
notes/        claims.yaml
code/         experiments
results/      <run-id>/run.json (command, code fingerprint, git, exit code), metrics.json, log.txt
.build/       compiled PDF (not synced, not committed)
```

Each run has a name. `\result{base}{acc}` prints the metric from the *current* run named
`base`: the latest one that exited 0 and logged metrics. To cite an older run, pin it in
`leafproof.toml` under `[results.pins]`.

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
| claim-marked | warning / error | a `% claim:` id has no entry, an entry is never marked, or ids repeat (error) |
| results-generated | error | `paper/results.tex` differs from what `results/` produces |
| result-exists | error | `\result{run}{metric}`, or a result claim, names a run or metric that doesn't exist |
| number-from-macro | error / warning | a decimal or percentage is typed into a table that uses `\result` (error), a result claim's line doesn't use its macro (error), or a run's value is copied into the text (warning) |
| results-fresh | warning | a cited run was made with different code than `code/` holds now |
| page-budget | error / warning | main text exceeds `paper.page_limit` (error); not built, or the build is stale (warning) |

In a results table, a row may keep literal numbers that come from other papers: cite the source
on the row, mark it `% claim:`, or end it with `% leafproof: literal`.

Quote matching ignores case, whitespace, ligatures, dash and quote styles and hyphenated
line breaks, and tolerates small text-layer noise (90% similarity). **Numbers must match
exactly**: "a BLEU score of 41.8" fails against a page that says 41.0.

## Commands

```
leafproof init [dir] [--overleaf ID]
leafproof ref add <arxiv id|url>... [--key KEY]
leafproof ref list | remove <key> | sync [--force]
leafproof ref search <query> | find <text> [--key KEY] | page <key> <n>
leafproof claim add <id> --key K --page N --quote Q [--text T] [--force]
leafproof claim list
leafproof run [--name NAME] [-q] -- <command>
leafproof results [--all] [--json]
leafproof build [--json]
leafproof check [--json]
```

All commands take `--project DIR` (default: `$LEAFPROOF_PROJECT`, else the nearest folder
up from the current one containing `leafproof.toml`).

## Development

```bash
pip install -e '.[dev]'
pytest                 # offline tests
pytest -m network      # (none yet) tests that hit arXiv
```
