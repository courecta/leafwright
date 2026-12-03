# leafproof

Keep an agent-written paper honest. leafproof holds the paper, its sources and its
results in one project folder, and `leafproof check` fails when a claim in the paper
can't be traced to a page of a source.

It targets the failure strong models still have: not inventing papers, but
misremembering a detail from an appendix or a table. The agent copies a quote from the
page while it writes, and leafproof verifies the quote is really there.

Status: milestone 1 of the [design doc](https://claude.ai/artifact/6dbHBZvGUfyvX7hRzgLscm).
Sources are arXiv-only for now; results checking, MCP and Overleaf sync come next.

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

Then:

```bash
leafproof check            # human-readable; exit code 1 on errors
leafproof check --json     # for agents
```

## Layout

```
leafproof.toml
paper/        main.tex, refs.bib (generated: don't edit)
refs/         refs.txt (key,url: the source of truth), <key>.pdf, <key>.pages.txt, <key>.meta.json
notes/        claims.yaml
code/  results/
```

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
