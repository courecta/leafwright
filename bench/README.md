# Detail-recall benchmark

Does an agent get small details from papers right? Strong models rarely invent whole
papers now; they misremember a warmup schedule from an appendix or a number from a
table. This benchmark measures that, and whether leafwright fixes it.

## The questions

[`recall/questions.yaml`](recall/questions.yaml) asks 178 questions on 40 ML papers
([`recall/papers.yaml`](recall/papers.yaml)), in two tiers:

- **famous** (30 papers, 148 questions): the Transformer, BERT, GPT-3, CLIP, Chinchilla
  and the like. Answers are hyperparameters, dataset sizes, splits and ablation numbers
  from tables, appendices, footnotes and figures, not from abstracts. Frontier models
  have memorised many of these, so for them the tier mostly measures page citations.
- **recent** (10 papers, 30 questions): papers first posted after June 2026, past the
  training cutoff of the models tested so far (Gemma 4, Kimi K3, DeepSeek-V4.1-Flash,
  ...). No model can answer them from memory; the agent has to read the paper. When
  newer models arrive, add a newer tier: the harness reports results per tier.

Each paper is pinned to an arXiv version, and each question carries its evidence: the
page of that PDF and a quote from it. `verify` checks every gold answer mechanically. It
confirms that the quote is on that page of the PDF and that the quote contains the
answer. So the benchmark can't contain a misremembered detail either. The questions
were written by agents reading the pages through leafwright, following
[`recall/AUTHORING.md`](recall/AUTHORING.md), and checked by `verify`.

## The conditions

The same agent answers every question three ways:

| Condition | What the agent has |
| --- | --- |
| `memory` | No tools; it answers from what it knows |
| `web` | Web search and fetch |
| `leafwright` | The leafwright MCP tools in an empty project: `ref_add`, `ref_find`, `ref_page` |

Every prompt names the paper and its arXiv version, and asks for the answer plus the
page of that PDF that states it.

Each answer is scored on three things:
- **Correct**: every number in the gold answer appears in the agent's answer. `4,096`,
  `3e-4`, `3 × 10^-4` and `4k` are read as people write them. Text answers must
  contain an accepted name as whole words.
- **Right page**: the cited page is the one in the gold evidence.
- **Cost**: tokens, dollars and seconds per question.

No model judges a model.

## Running it

```bash
python bench/recall.py library        # fetch the 30 papers into bench/.library (~15 min)
python bench/recall.py verify         # every gold answer is on its page
python bench/recall.py run --condition memory     --out bench/results/<name>
python bench/recall.py run --condition web        --out bench/results/<name>
python bench/recall.py run --condition leafwright --out bench/results/<name>
python bench/recall.py report bench/results/<name> --write
```

**Runners.** By default `run` drives Claude Code headless, as `claude -p` with JSON
output. It must be logged in, or have `ANTHROPIC_API_KEY` set. `--model` picks the model.

**Tools per condition.** Built-in tools are limited per condition: none for `memory`,
`WebSearch,WebFetch` for `web`, and only the leafwright MCP server for `leafwright`. The
user's settings and MCP servers are not loaded.

**Other agents.** `--agent-cmd '<shell command>'` sends the prompt on stdin and reads the
reply from stdout. The command sees `$LEAFWRIGHT_BENCH_CONDITION`; for `leafwright` it
also sees the project in `$LEAFWRIGHT_PROJECT` and an MCP config in
`$LEAFWRIGHT_BENCH_MCP`. It must restrict its own tools to match the condition.

**Resuming.** Runs append to `<condition>.jsonl` and pick up where they stopped.
`--jobs` sets how many questions run at once; `--ids` and `--limit` choose a subset.

## Caveats

- **Who wrote the questions.** Agents wrote them, Claude among them, by reading the
  pages. A Claude model answering from memory has no access to that, but the choice of
  details reflects what such an agent finds notable.
- **Pages.** They are pages of the pinned arXiv PDF. An agent that reads the published
  version, or arXiv's HTML, can give the right answer with the wrong page. That is part
  of what is measured: a citation has to point somewhere checkable.
- **Hedged answers.** An answer listing several candidates counts as correct if it
  contains the gold numbers. The prompt asks for one short answer; check `reply` in the
  results for hedging.

## Results

Only pilots so far, too small to conclude anything; full runs are published here
whichever way they come out.

[`results/pilot-haiku`](results/pilot-haiku/report.md): Claude Haiku 5.5, 4 questions
(2 famous, 2 recent).

| Condition | Correct | Right page | Cost / question | Seconds / question |
| --- | --- | --- | --- | --- |
| memory | 1 of 4 | 0 of 4 | $0.001 | 7 |
| web | 4 of 4 | 0 of 4 | $0.034 | 29 |
| leafwright | 4 of 4 | 4 of 4 | $0.003 | 10 |

[`results/pilot`](results/pilot/report.md): Claude Opus 5.5 from memory only, 10 famous
questions: 10 of 10 answers right, 5 of 10 pages right. It said itself the pages were
guesses. This is why the recent tier exists.
