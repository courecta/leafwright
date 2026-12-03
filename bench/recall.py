#!/usr/bin/env python3
"""Detail-recall benchmark: can an agent get small details from papers right?

Each question's answer sits in a table, an appendix or a footnote of a well-known
paper. The same agent answers every question under three conditions:

  memory      no tools; it answers from what it knows
  web         web search and fetch
  leafwright  the leafwright MCP tools in an empty project (ref_add, ref_find, ref_page)

and is scored on the answer and on the page it cites. Grading is mechanical (numbers
must match exactly; no model judges a model), and every gold answer is itself checked
against the paper: `verify` confirms each question's quote is on its page of the pinned
arXiv PDF and contains the answer.

  python bench/recall.py library                 fetch every paper into bench/.library
  python bench/recall.py verify                  check every gold answer against its page
  python bench/recall.py run --condition web     answer the questions (resumable)
  python bench/recall.py report bench/results/<name>
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
DATA = HERE / "recall"
LIBRARY = HERE / ".library"
CONDITIONS = ("memory", "web", "leafwright")


# -- the data -----------------------------------------------------------------------------


@dataclass
class Paper:
    key: str
    arxiv: str  # with version: "1706.03762v7"
    title: str
    tier: str = "famous"  # "recent": posted after the tested models' training cutoff


@dataclass
class Question:
    id: str
    paper: str
    question: str
    answer: str
    kind: str  # "number": every number in `answer` must be in the reply; "text": one of `accept`
    where: str  # appendix | table | footnote | figure | body
    page: int | str
    quote: str
    accept: list[str] = field(default_factory=list)
    also_pages: list[int | str] = field(default_factory=list)  # other pages that state it too


def load_papers(path: Path = DATA / "papers.yaml") -> dict[str, Paper]:
    return {p["key"]: Paper(**p) for p in yaml.safe_load(path.read_text())}


def load_questions(paths: list[Path] | None = None) -> list[Question]:
    out = []
    for path in paths or [DATA / "questions.yaml"]:
        for q in yaml.safe_load(path.read_text()) or []:
            ev = q.pop("evidence")
            out.append(Question(**q, page=ev["page"], quote=ev["quote"], also_pages=ev.get("also_pages", [])))
    return out


# -- grading ----------------------------------------------------------------------------

_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻", "0123456789-")
_TIMES_TEN = re.compile(r"(\d+(?:\.\d+)?)\s*(?:×|x|\*|\\times)\s*10\s*\^?\s*\{?\s*(-?\d+)\s*\}?")
_POW_TEN = re.compile(r"(?<![\d.])10\s*\^\s*\{?\s*(-?\d+)\s*\}?")
_SCI = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)[eE]([-+]?\d+)")


_SCALE = {"k": 1e3, "K": 1e3, "thousand": 1e3, "M": 1e6, "million": 1e6, "B": 1e9, "billion": 1e9,
          "T": 1e12, "trillion": 1e12}


def numbers_in(text: str, gold: bool = False) -> list[float]:
    """Every number in text, reading 4,096 / 3e-4 / 3 × 10^-4 / 10^4 / 4k / 375 million the
    way people write them. In a reply a scaled number is listed both ways (4k is 4 and
    4000), so either reading can match; in a gold answer (gold=True) only as scaled."""
    t = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁻]+", lambda m: "^" + m.group(0).translate(_SUPERSCRIPT), text or "")
    t = t.replace("−", "-").replace("–", "-")
    t = re.sub(r"(?<=\d)[,  ](?=\d{3}\b)", "", t)
    found: list[float] = []

    def take(pattern, value):
        nonlocal t
        for m in pattern.finditer(t):
            try:
                found.append(value(m))
            except (OverflowError, ValueError):
                pass
        t = pattern.sub(" ", t)

    take(_TIMES_TEN, lambda m: float(m.group(1)) * 10 ** int(m.group(2)))
    take(_POW_TEN, lambda m: 10.0 ** int(m.group(1)))
    take(_SCI, lambda m: float(m.group(1)) * 10 ** int(m.group(2)))
    for m in re.finditer(r"(?<![\w.])(\d+(?:\.\d+)?)(?:\s*((?i:thousand|million|billion|trillion)|[kKMBT])\b)?", t):
        v = float(m.group(1))
        if not (gold and m.group(2)):
            found.append(v)
        if m.group(2):
            found.append(v * _SCALE.get(m.group(2), _SCALE.get(m.group(2).lower(), 1)))
    return found


def _has(values: list[float], v: float) -> bool:
    return any(math.isclose(v, x, rel_tol=1e-9, abs_tol=1e-12) for x in values)


def _norm_text(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def answer_correct(q: Question, answer: str | None) -> bool:
    if not answer:
        return False
    if q.kind == "number":
        got = numbers_in(answer)
        alternatives = [q.answer, *q.accept]
        return any(numbers_in(alt, gold=True) and all(_has(got, v) for v in numbers_in(alt, gold=True))
                   for alt in alternatives)
    a = f" {_norm_text(answer)} "
    return any(f" {_norm_text(x)} " in a for x in [q.answer, *q.accept] if _norm_text(x))


def parse_page_label(value) -> int | str | None:
    if value is None or isinstance(value, bool):
        return None
    s = str(value).strip()
    m = re.fullmatch(r"(?i)(?:p(?:age|\.)?\s*)?(\d+)", s)
    if m:
        return int(m.group(1))
    m = re.fullmatch(r"(?i)(?:s|supp(?:lement(?:ary)?)?\.?\s*(?:p(?:age|\.)?)?)\s*~?(\d+)", s)
    if m:
        return f"S{int(m.group(1))}"
    return None


def page_correct(q: Question, page) -> bool:
    label = parse_page_label(page)
    return label is not None and label in {parse_page_label(p) for p in [q.page, *q.also_pages]}


_JSON_LINE = re.compile(r"\{[^{}]*\"answer\"[^{}]*\}", re.DOTALL)


def parse_reply(text: str) -> tuple[str | None, object]:
    """(answer, page) from the JSON line the prompt asks for; the last one wins."""
    for m in reversed(list(_JSON_LINE.finditer(text or ""))):
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            continue
        ans = data.get("answer")
        return (None if ans is None else str(ans)), data.get("page")
    return None, None


# -- prompts and runners -------------------------------------------------------------------

TOOLS_NOTE = {
    "memory": "Answer from memory; you have no tools.",
    "web": "You can search the web and fetch pages, including PDFs.",
    "leafwright": ("You have the leafwright tools, in an empty project: add the paper with ref_add, "
                   "search its text with ref_find, and read a page with ref_page."),
}


def prompt_for(q: Question, paper: Paper, condition: str) -> str:
    version = re.search(r"v\d+$", paper.arxiv)
    v = f" (version {version.group(0)})" if version else ""
    return (
        f"A question about the paper \"{paper.title}\" (arXiv:{paper.arxiv}).\n\n"
        f"{q.question}\n\n"
        f"{TOOLS_NOTE[condition]}\n\n"
        f"Give the answer exactly as the paper states it, and the page of the arXiv PDF{v} that states it: "
        "page 1 is the first page of the PDF file, whatever number is printed on the page. "
        "If you are unsure, give your best answer anyway.\n\n"
        'End your reply with one line of JSON: {"answer": "<short answer>", "page": <page number, or null>}'
    )


def claude_binary() -> str:
    found = shutil.which("claude")
    if found:
        return found
    bundled = sorted((Path.home() / ".claude/remote/ccd-cli").glob("*"))
    if bundled:
        return str(bundled[-1])
    raise SystemExit("no `claude` on PATH; pass --claude <path> or use --agent-cmd")


@dataclass
class Outcome:
    reply: str = ""
    tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    turns: int | None = None
    error: str | None = None
    model: str | None = None


def leafwright_mcp_config(project: Path, workdir: Path) -> Path:
    cfg = workdir / "mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {"leafwright": {
        "command": sys.executable, "args": ["-m", "leafwright", "mcp", "--project", str(project)],
        "env": {"PYTHONPATH": str(HERE.parent / "src")},
    }}}))
    return cfg


def run_claude(prompt: str, condition: str, workdir: Path, project: Path | None, args) -> Outcome:
    cmd = [args.claude or claude_binary(), "-p", prompt, "--output-format", "json",
           "--no-session-persistence", "--strict-mcp-config", "--setting-sources", ""]
    if args.model:
        cmd += ["--model", args.model]
    if condition == "memory":
        cmd += ["--tools", ""]
    elif condition == "web":
        cmd += ["--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch", "WebFetch"]
    else:
        cmd += ["--tools", "", "--mcp-config", str(leafwright_mcp_config(project, workdir)),
                "--allowedTools", "mcp__leafwright"]
    try:
        p = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True, timeout=args.timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return Outcome(error=f"timed out after {args.timeout}s")
    try:
        data = json.loads(p.stdout)
    except json.JSONDecodeError:
        return Outcome(error=f"exit {p.returncode}: {(p.stderr or p.stdout)[-400:]}")
    usage = data.get("usage") or {}
    tokens = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                              "cache_read_input_tokens", "output_tokens"))
    return Outcome(reply=data.get("result") or "", tokens=tokens, output_tokens=usage.get("output_tokens"),
                   cost_usd=data.get("total_cost_usd"), turns=data.get("num_turns"),
                   model=",".join(data.get("modelUsage") or {}) or None,
                   error=data.get("result") if data.get("is_error") else None)


def run_command(prompt: str, condition: str, workdir: Path, project: Path | None, args) -> Outcome:
    """Any other agent: the prompt goes to stdin, the reply comes from stdout. The command
    sees the condition in $LEAFWRIGHT_BENCH_CONDITION and, for leafwright, the project in
    $LEAFWRIGHT_PROJECT (and an MCP config in $LEAFWRIGHT_BENCH_MCP); setting up its tools
    to match is up to the command."""
    env = {**os.environ, "LEAFWRIGHT_BENCH_CONDITION": condition}
    if project:
        env.update(LEAFWRIGHT_PROJECT=str(project),
                   LEAFWRIGHT_BENCH_MCP=str(leafwright_mcp_config(project, workdir)))
    try:
        p = subprocess.run(args.agent_cmd, shell=True, cwd=workdir, input=prompt, capture_output=True,
                           text=True, timeout=args.timeout, env=env)
    except subprocess.TimeoutExpired:
        return Outcome(error=f"timed out after {args.timeout}s")
    return Outcome(reply=p.stdout, error=None if p.returncode == 0 else f"exit {p.returncode}: {p.stderr[-400:]}")


def ask(q: Question, paper: Paper, condition: str, args) -> dict:
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="lw-bench-") as tmp:
        workdir = Path(tmp)
        project = None
        if condition == "leafwright":
            from leafwright import api

            project = workdir / "project"
            api.init(project)
        runner = run_command if args.agent_cmd else run_claude
        out = runner(prompt_for(q, paper, condition), condition, workdir, project, args)
    answer, page = parse_reply(out.reply)
    return {
        "id": q.id, "paper": q.paper, "where": q.where, "condition": condition,
        "model": out.model or args.model or "default", "runner": "command" if args.agent_cmd else "claude",
        "answer": answer, "page": page, "correct": answer_correct(q, answer), "page_correct": page_correct(q, page),
        "gold": q.answer, "gold_page": q.page,
        "tokens": out.tokens, "output_tokens": out.output_tokens, "cost_usd": out.cost_usd, "turns": out.turns,
        "seconds": round(time.monotonic() - started, 1), "error": out.error, "reply": out.reply,
    }


# -- commands ----------------------------------------------------------------------------


def _library_project(path: Path):
    sys.path.insert(0, str(HERE.parent / "src"))
    from leafwright import api
    from leafwright.project import load_project

    if not (path / "leafwright.toml").exists():
        api.init(path)
    return load_project(path)


def cmd_library(args) -> int:
    from leafwright import LeafwrightError, api

    project = _library_project(args.library)
    have = {r["key"] for r in api.ref_list(project)}
    papers = load_papers()
    failed = 0
    for paper in papers.values():
        if args.only and paper.key not in args.only:
            continue
        if paper.key in have:
            continue
        try:
            r = api.ref_add(project, f"arXiv:{paper.arxiv}", key=paper.key)
            print(f"{r['status']:7} {paper.key}: {r.get('pages')} pages")
        except LeafwrightError as e:
            failed += 1
            print(f"FAILED  {paper.key}: {e}")
        time.sleep(3)  # arXiv asks for a pause between requests
    return 1 if failed else 0


def cmd_verify(args) -> int:
    """Each gold answer is on its page: the quote is there, and the quote holds the answer."""
    from leafwright.check import verify_quote
    from leafwright.refs import RefStore

    project = _library_project(args.library)
    store = RefStore(project)
    papers, questions = load_papers(), load_questions(args.questions)
    problems, ids = 0, set()
    for q in questions:
        where = f"{q.id}:"
        issues = []
        if q.id in ids:
            issues.append("duplicate id")
        ids.add(q.id)
        if q.paper not in papers:
            issues.append(f"paper {q.paper} isn't in papers.yaml")
        elif not store.pdf_path(q.paper).exists():
            issues.append(f"{q.paper} isn't in the library; run `library`")
        else:
            page = parse_page_label(q.page)
            v = verify_quote(store, q.paper, page, q.quote)
            if not v.ok:
                issues.append(v.explain(q.paper, page))
            if q.kind == "number":
                gold, quoted = numbers_in(q.answer, gold=True), numbers_in(q.quote)
                if not gold:
                    issues.append("a number question with no number in its answer")
                elif not all(_has(quoted, x) for x in gold):
                    issues.append(f"the quote doesn't contain the answer {q.answer!r}")
            elif not q.accept and not q.answer:
                issues.append("a text question needs an answer")
        if q.kind not in ("number", "text"):
            issues.append(f"kind must be number or text, not {q.kind!r}")
        if q.where not in ("appendix", "table", "footnote", "figure", "body"):
            issues.append(f"where must be appendix, table, footnote, figure or body, not {q.where!r}")
        for issue in issues:
            problems += 1
            print(f"{where} {issue}")
    print(f"{len(questions)} questions on {len({q.paper for q in questions})} papers; "
          f"{problems} problem{'s' if problems != 1 else ''}")
    return 1 if problems else 0


def cmd_run(args) -> int:
    papers, questions = load_papers(), load_questions(args.questions)
    if args.ids:
        questions = [q for q in questions if q.id in args.ids or q.paper in args.ids]
    if args.limit:
        questions = questions[: args.limit]
    out_dir = args.out or HERE / "results" / time.strftime("%Y-%m-%d")
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{args.condition}.jsonl"
    done = set()
    if out.exists():
        done = {json.loads(line)["id"] for line in out.read_text().splitlines() if line.strip()
                and not json.loads(line).get("error")}
    todo = [q for q in questions if q.id not in done]
    print(f"{args.condition}: {len(todo)} to answer ({len(done)} already in {out})", flush=True)
    if not todo:
        return 0
    sys.path.insert(0, str(HERE.parent / "src"))
    with ThreadPoolExecutor(max_workers=args.jobs) as pool, out.open("a") as f:
        for rec in pool.map(lambda q: ask(q, papers[q.paper], args.condition, args), todo):
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            mark = "ok " if rec["correct"] else ("ERR" if rec["error"] else "no ")
            print(f"{mark} {'p' if rec['page_correct'] else ' '} {rec['id']}: {rec['answer']!r} p.{rec['page']} "
                  f"(gold {rec['gold']!r} p.{rec['gold_page']}; {rec['seconds']}s)", flush=True)
    return 0


def _summary(rows: list[dict]) -> dict:
    n = len(rows)
    ok = [r for r in rows if r["correct"]]
    def mean(key):
        vals = [r[key] for r in rows if r.get(key) is not None]
        return statistics.mean(vals) if vals else None
    return {
        "n": n, "accuracy": len(ok) / n if n else 0,
        "page": sum(r["page_correct"] for r in rows) / n if n else 0,
        "both": sum(r["correct"] and r["page_correct"] for r in rows) / n if n else 0,
        "errors": sum(bool(r.get("error")) for r in rows),
        "tokens": mean("tokens"), "cost": mean("cost_usd"), "seconds": mean("seconds"),
    }


def report(out_dir: Path) -> str:
    def latest(path: Path) -> list[dict]:  # a retried question keeps only its last attempt
        rows = {}
        for line in path.read_text().splitlines():
            if line.strip():
                rec = json.loads(line)
                rows[rec["id"]] = rec
        return list(rows.values())

    runs = {c: latest(out_dir / f"{c}.jsonl") for c in CONDITIONS if (out_dir / f"{c}.jsonl").exists()}
    runs = {c: rows for c, rows in runs.items() if rows}
    if not runs:
        raise SystemExit(f"no results in {out_dir}")
    # Only questions every condition answered, so the rows compare like with like.
    common = set.intersection(*({r["id"] for r in rows} for rows in runs.values()))
    if not common:
        raise SystemExit(f"no question in {out_dir} was answered under every condition there")
    runs = {c: [r for r in rows if r["id"] in common] for c, rows in runs.items()}
    model = next(iter(runs.values()))[0]["model"]
    fmt = lambda v, f: "–" if v is None else f.format(v)  # noqa: E731
    lines = [f"Model: {model}. {len(common)} questions.", "",
             "| Condition | Correct | Right page | Both | Tokens / question | Cost / question | Seconds / question |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for c, rows in runs.items():
        s = _summary(rows)
        lines.append(f"| {c} | {s['accuracy']:.0%} | {s['page']:.0%} | {s['both']:.0%} | {fmt(s['tokens'], '{:,.0f}')} "
                     f"| {fmt(s['cost'], '${:.3f}')} | {fmt(s['seconds'], '{:.0f}')} |")
    tiers = {k: p.tier for k, p in load_papers().items()}
    lines += ["", "By paper tier (famous: widely read before the models were trained; recent: posted after):", "",
              "| Tier | Questions | " + " | ".join(f"{c} correct | {c} page" for c in runs) + " |",
              "| --- | --- |" + " --- | --- |" * len(runs)]
    for tier in sorted({tiers.get(r.get("paper"), "famous") for rows in runs.values() for r in rows}):
        cells = []
        for rows in runs.values():
            sel = [r for r in rows if tiers.get(r.get("paper"), "famous") == tier]
            cells += [f"{sum(r['correct'] for r in sel) / len(sel):.0%}", f"{sum(r['page_correct'] for r in sel) / len(sel):.0%}"]
        n = sum(1 for r in next(iter(runs.values())) if tiers.get(r.get("paper"), "famous") == tier)
        lines.append(f"| {tier} | {n} | " + " | ".join(cells) + " |")
    wheres = sorted({r["where"] for rows in runs.values() for r in rows})
    lines += ["", "Correct answers by where the answer is in the paper:", "",
              "| Where | Questions | " + " | ".join(runs) + " |", "| --- | --- |" + " --- |" * len(runs)]
    for w in wheres:
        counts = [sum(r["correct"] for r in rows if r["where"] == w) for rows in runs.values()]
        total = sum(1 for r in next(iter(runs.values())) if r["where"] == w)
        lines.append(f"| {w} | {total} | " + " | ".join(f"{c / total:.0%}" for c in counts) + " |")
    errors = {c: _summary(rows)["errors"] for c, rows in runs.items()}
    if any(errors.values()):
        lines += ["", "Runs that failed (counted as wrong): " + ", ".join(f"{c} {n}" for c, n in errors.items())]
    return "\n".join(lines) + "\n"


def cmd_report(args) -> int:
    text = report(args.dir)
    print(text)
    if args.write:
        (args.dir / "report.md").write_text(text)
    return 0


def main(argv=None) -> int:
    sys.path.insert(0, str(HERE.parent / "src"))
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--library", type=Path, default=LIBRARY, help="leafwright project holding the papers")
    p.add_argument("--questions", type=Path, action="append", help="a question file (repeatable; default: recall/questions.yaml)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("library", help="fetch every paper at its pinned version")
    sp.add_argument("--only", nargs="*")
    sp.set_defaults(fn=cmd_library)
    sub.add_parser("verify", help="check every gold answer against its page").set_defaults(fn=cmd_verify)
    sp = sub.add_parser("run", help="answer the questions under one condition")
    sp.add_argument("--condition", choices=CONDITIONS, required=True)
    sp.add_argument("--model", help="model for the claude runner (default: its default)")
    sp.add_argument("--claude", help="path to the claude binary")
    sp.add_argument("--agent-cmd", help="any other agent: a shell command reading the prompt on stdin")
    sp.add_argument("--out", type=Path, help="results folder (default: bench/results/<date>)")
    sp.add_argument("--ids", nargs="*", help="only these question ids or paper keys")
    sp.add_argument("--limit", type=int)
    sp.add_argument("--jobs", type=int, default=4)
    sp.add_argument("--timeout", type=int, default=900)
    sp.set_defaults(fn=cmd_run)
    sp = sub.add_parser("report", help="summarise a results folder")
    sp.add_argument("dir", type=Path)
    sp.add_argument("--write", action="store_true", help="also write report.md there")
    sp.set_defaults(fn=cmd_report)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
