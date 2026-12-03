# Writing detail-recall questions

The benchmark asks an agent about small details of well-known papers: the kind a strong
model half-remembers and gets slightly wrong. Every question is written from a page you
have read in the pinned PDF, never from memory, and `verify` checks it against that page.

## What makes a good question

- **The answer is a detail, not a headline.** Pick it from a table, an appendix, a
  footnote or a figure: a hyperparameter, a dataset size, a split, an ablation number,
  a training-schedule detail. Avoid numbers in the abstract or the introduction, and
  results everyone quotes (ResNet's ImageNet error, GPT-3's parameter count). At least
  4 of a paper's 5 questions should have `where` set to `appendix`, `table`, `footnote`
  or `figure`; `body` is for a detail buried in the main text.
- **One right answer.** Name the setting precisely (which model size, which dataset,
  which table, which ablation row), so only one value qualifies. Search the paper for
  the answer number (`ref find`) and for the concept: if the paper states a different
  value elsewhere for a similar setting, make the question say which one you mean. If
  the same value is stated on several pages, list them in `also_pages`.
- **A short answer graded mechanically.** Prefer numbers (`kind: number`): every number
  in `answer` must appear in the agent's answer. Use `kind: text` only for a short
  name (an optimizer, a dataset), with variants in `accept`.
- **The question stands alone.** It names the paper's own terms but doesn't give away
  the location ("in Table 9" is fine to disambiguate a setting; don't add a page number).
- **Pages of the arXiv PDF only.** The question names the pinned arXiv version, so
  `page` is an integer page of that PDF. Some papers in the library also have a venue
  supplement (`S1`, `S2`… pages); don't use those pages.
- Don't ask the same thing twice in one paper, and spread the questions across the paper.

## Format

```yaml
- id: vaswani2017attention/warmup-steps      # <paper key>/<short slug>
  paper: vaswani2017attention
  question: How many warmup steps does the learning-rate schedule use for the base model trained on WMT 2014 English-German?
  answer: "4000"
  kind: number
  where: body
  evidence:
    page: 7                                    # PDF page, 1 = first page of the file
    quote: "We used warmup_steps = 4000."
    # also_pages: [9]                          # optional other pages stating the same value
  # accept: ["4k"]                             # optional equivalent answers
```

The `quote` is copied from the page's text (`ref page` output), contiguous, at least
about 25 characters, and contains the answer. Table text is often extracted in an odd
order; quote a contiguous fragment that contains the number, and check with
`--image` that the number really is in the row and column the question means.

## Tools

Run from `/home/jet/leafwright`. The library (`bench/.library`) holds every paper at its
pinned version; only read it.

```bash
.venv/bin/leafwright --project bench/.library ref list
.venv/bin/leafwright --project bench/.library ref find "batch size" --key <key>
.venv/bin/leafwright --project bench/.library ref page <key> <page>           # text
.venv/bin/leafwright --project bench/.library ref page <key> <page> --image   # also a PNG; read it
.venv/bin/python bench/recall.py --questions bench/recall/drafts/<file>.yaml verify
```

`verify` must report 0 problems.
