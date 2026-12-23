"""Instructions for agents working in a leafwright project.

AGENTS_MD is written into each project by `leafwright init` (as AGENTS.md, imported by
CLAUDE.md). The repo's skills/leafwright/SKILL.md carries the same text; a test keeps
the two identical.
"""

AGENTS_MD = r"""# Working in this leafwright project

This folder is a research paper with its evidence: `paper/` (LaTeX), `refs/` (the
sources, as PDFs), `code/` and `results/` (experiments), `notes/claims.yaml` (what the
paper claims and why). `leafwright check` ties them together. Use the `leafwright` MCP
tools when you have them; otherwise the same commands exist on the command line.

## Rules

1. **Cite only sources in `refs/`.** Find papers with `ref_search` and add them with
   `ref_add`: an arXiv id, a DOI, an OpenReview or proceedings URL (NeurIPS, ICML/PMLR,
   ACL, CVF, JMLR, IJCAI), or an exact title. Cite them by key: `\cite{vaswani2017attention}`.
   Supplementary material is fetched when the venue publishes it: its pages are `S1`,
   `S2`, ... (appendices, hyperparameters, extra results often live there). A paywalled
   paper with no open copy needs the PDF from the user: `ref add <ref> --pdf <file>`; one
   no index has (a workshop paper) also needs `--title`, `--authors 'A; B'`, `--year`,
   `--venue`. A withdrawn arXiv paper is refused; if you add an earlier version anyway, it
   is marked withdrawn and `check` warns wherever it is cited. A paper's own code:
   `ref_code <key>` clones it read-only into `refs/code/<key>/`, pinned to a commit (files
   over 1 MB, such as data and weights, are left out). Read it; never run it unasked.
   A fact about what the code does (a default, a window size, whether the evaluation
   applies point adjustment) is evidence like a page: `ref_find` with `code` gives file
   and line; `claim_add` with key, file, line and the line's text as the quote; cite it
   as `\cite{key}`. A paper and its code can disagree: say which one you mean.
2. **Never state a fact about a paper from memory.** Not a number, a setting, a
   result, a definition. Instead:
   1. `ref_find` words you expect on the page, to get the key and page. Search with
      words near a number, not just the number: tables and math come out flattened
      (`d_{model}` reads as `dmodel`, 60x10^4 as `60 × 104`, a table row as one cell
      per line). In the paper, write math normally (`$60\times10^4$`); `check` compares it
      the way the text layer flattens it.
   2. `ref_page` that page and read it. For figures, tables and equations look at the
      page image (MCP: returned with the page; CLI: `ref page <key> <n> --image` saves a
      PNG and prints its path). If a table's digits or a figure's labels are too small
      to read for sure, zoom in: `region` (CLI `--region`) renders part of the page at
      2-4x the resolution: `top`, `bottom-right`, ... or `x0,y0,x1,y1` as fractions of
      the page (0,0 the top left). Never guess a number you can't read.
   3. `claim_add` with a quote copied exactly from the page text. Quote enough to
      contain every number your sentence will state.
   4. Write the sentence citing that page, and end its line with the claim id:
      `... reaches 28.4 BLEU~\cite[p.~8]{vaswani2017attention}. % claim: t-bleu`
      A sentence backed by several claims: `% claim: t-bleu, t-data`. A supplement
      page is cited as `\cite[Supp.~p.~3]{key}` (claim page `S3`).
   If the page doesn't say what you remembered, the page wins: change the sentence.
3. **Every number about our own work comes from a run.** The script logs what the
   paper reports, `from leafwright import log_metric; log_metric("acc", acc)`, and runs
   through `run` (CLI: `leafwright run --name base -- python3 code/train.py`; any Python
   works, leafwright makes `log_metric` importable). In the paper write
   `\result{base}{acc}`, never the digits, and mark the sentence with a claim made by
   `claim_add` with `run` and `metric`. A number computed from a paper's value (say,
   our count minus the paper's 65M) is computed in the script: put the paper's value in
   the script, record its claim, and end that line with the id, `REPORTED = 65  # claim:
   t-params`. Write constants as the paper prints them: `60 * 10**4` for 60x10^4,
   `1.28e6` for 1.28 million. If you change code, rerun: results made with older code
   fail `check` (pin a run in leafwright.toml only to keep an old result on purpose).
4. **Don't edit generated files:** `paper/agent.bib`, `paper/results.tex`, and anything
   under `results/`. They are rebuilt from `refs/refs.txt` and the runs. `agent.bib`
   holds an entry for every paper in `refs/` and stays local (it isn't synced to
   Overleaf). The paper's own `.bib` belongs to the authors: when they ask, merge the
   entries the paper cites from `agent.bib` into it, keeping their keys and style.
5. **Know which file is the paper.** `paper/` may hold one paper or several (venues,
   rebuttals, a journal version), as one file or split into `\input` sections. leafwright
   follows `[paper] main` in `leafwright.toml` and the files it brings in. If `check` says
   `paper-main`, ask the user which file you're working on, and set `main` to it; when
   they move to another version later, change it.
   **A paper written before leafwright** cites the authors' own `.bib` and states facts
   with no claims. When the user asks to adopt it: `ref_import` brings their `.bib` into
   `refs/` under their keys (a key like `em:86` becomes an alias, listed by `ref_list`),
   fetching each paper it can; one it can't (a book, a paywalled paper) is `bib_only`:
   citable, but a claim about it needs its PDF from the user. The user then records what
   is already in the paper with `leafwright check --baseline`, in a terminal; `check`
   reports only new findings after that, plus a `baselined` count. Never run
   `--baseline` yourself. A line you edit is new: claim its facts like any you write.
6. **Done means `check` passes.** Run it after each writing session and fix every error;
   each finding names the file, line and fix. Fix warnings too, or say why not. If a
   LaTeX compiler is available, `build` the paper and look at the PDF.
7. **Co-authors review in Overleaf.** When `paper/` syncs with Overleaf (`sync_status`),
   your saved edits reach the shared project within seconds and theirs reach your files.
   If its `connection` is "reconnecting" or "signed_out", edits aren't crossing: tell the
   user. After "signed_out" they run `leafwright sync login` themselves, in a terminal;
   never ask for the cookie in chat.
   To address review, `review_comments` lists each open comment with its file, line,
   the commented text and the thread. Fix each one in the files under the rules above
   (a comment that questions a number means reading the page again), then say in your
   reply what you changed for each. Leave resolving threads to the people. A
   `sync-conflict` finding means an Overleaf edit overlapped yours: merge what's needed
   from `<file>.remote` into the file, then delete the `.remote` file.

## What `check` verifies, and what it doesn't

It verifies that every cited source is in `refs/`; that each claim's quote is on its
page (numbers exactly); that a claimed sentence cites the claim's source at that page
and states no number missing from its quotes; that a sentence citing a source and
stating a number has a claim; that constants marked `# claim:` in code match their
quotes; and that our numbers come from runs, made with the current code. A number that is ours or common knowledge (a year, a count we chose)
can be allowed by ending its line with `% leafwright: literal`; use it sparingly.

It does not verify that the quote *means* what the sentence says, that a number sits in
the table row you think it does, or that a cited sentence without numbers is right.
Claim those sentences anyway when they state a fact about a paper, and read the page.

## Reference

| Task | MCP tool | Command line |
| --- | --- | --- |
| Find papers | `ref_search` | `leafwright ref search "<query>" [--source arxiv]` |
| Add a paper | `ref_add` | `leafwright ref add <arxiv id, DOI, URL or title>` |
| Find words in sources | `ref_find` | `leafwright ref find "<words>" [--key K] [--code]` |
| Read a page | `ref_page` | `leafwright ref page <key> <n> [--image] [--region top-right]` |
| Get a paper's code | `ref_code` | `leafwright ref code <key> [--repo URL] [--candidates]` |
| Import the authors' .bib | `ref_import` | `leafwright ref import [file.bib ...] [--dry-run]` |
| Record a claim | `claim_add` | `leafwright claim add <id> --key K --page N --quote "..."`, `--key K --file F --line N --quote "..."` (code) or `--run R --metric M` |
| Run an experiment | `run` | `leafwright run --name <name> -- <command>` |
| Current results | `results` | `leafwright results` |
| Compile, count pages | `build` | `leafwright build` |
| Check everything | `check` | `leafwright check [--json] [--all]` (`--all` includes the baseline) |
| Overleaf sync state | `sync_status` | `leafwright sync status` (also `sync setup`, `start`, `stop`) |
| Review comments | `review_comments` | `leafwright sync comments [--resolved]` |

Pages are pages of the PDF in `refs/`, counted from 1; they may differ from the numbers
printed on them, and from the published version when the PDF is the arXiv preprint
(agent.bib still cites the published venue). Some PDFs carry line numbers, which show up
in the page text: leave them out of quotes.
Quotes may differ from the page in spacing, case and hyphenation, but numbers must match
exactly. Runs longer than ten minutes should be started from a shell, not the `run` tool.
"""

CLAUDE_MD = "@AGENTS.md\n"

def mcp_json() -> str:
    """.mcp.json for Claude Code. Uses `leafwright` when it's on PATH (a uv tool or pipx
    install); otherwise the Python running now, so a venv install works too."""
    import json
    import shutil
    import sys

    if shutil.which("leafwright"):
        command, args = "leafwright", ["mcp"]
    else:
        command, args = sys.executable, ["-m", "leafwright", "mcp"]
    return json.dumps({"mcpServers": {"leafwright": {"command": command, "args": args}}}, indent=2) + "\n"

SKILL_FRONTMATTER = """---
name: leafwright
description: Write or edit a research paper in a leafwright project (a folder with leafwright.toml) - citing papers, quoting them, reporting experiment results, and checking the paper against its evidence. Use whenever working on such a paper.
---

"""
