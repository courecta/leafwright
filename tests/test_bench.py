"""The detail-recall benchmark's grading (bench/recall.py): mechanical and strict."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
import recall  # noqa: E402
from recall import Question, answer_correct, numbers_in, page_correct, parse_page_label, parse_reply  # noqa: E402


def q(answer, kind="number", accept=(), page=7, also=()):
    return Question(id="x", paper="p", question="?", answer=answer, kind=kind, where="table", page=page,
                    quote="", accept=list(accept), also_pages=list(also))


@pytest.mark.parametrize("text,value", [
    ("4,096", 4096), ("4096", 4096), ("3e-4", 3e-4), ("3 × 10^-4", 3e-4), ("3x10^{-4}", 3e-4),
    ("$10^{-9}$", 1e-9), ("10⁻⁹", 1e-9), ("4k steps", 4000), ("175B parameters", 175e9), ("−0.5", 0.5),
    ("β2 = 0.98", 0.98), ("1.0", 1),
])
def test_numbers_are_read_as_written(text, value):
    assert recall._has(numbers_in(text), value)


def test_identifiers_are_not_numbers():
    assert numbers_in("v7 of ResNet-v2") == []  # parts of words


def test_number_answers_need_every_gold_number():
    assert answer_correct(q("4000"), "4,000 warmup steps")
    assert not answer_correct(q("4000"), "8000 warmup steps")
    assert answer_correct(q("0.9 and 0.98"), "β1 = 0.9, β2 = 0.98")
    assert not answer_correct(q("0.9 and 0.98"), "β1 = 0.9, β2 = 0.999")
    assert answer_correct(q("0.0003", accept=["3e-4"]), "3 × 10^-4")
    assert not answer_correct(q("4000"), None) and not answer_correct(q("4000"), "")
    # A scaled gold answer matches any way of writing it, and only the right scale.
    for reply in ("240k", "240,000 iterations", "240 K"):
        assert answer_correct(q("240k"), reply), reply
    assert answer_correct(q("375 million"), "375M tokens") and answer_correct(q("375 million"), "375,000,000")
    assert not answer_correct(q("375 million"), "375 thousand") and not answer_correct(q("0.66M"), "0.66")


def test_text_answers_match_whole_words():
    assert answer_correct(q("Adam", kind="text", accept=["AdamW"]), "They use AdamW.")
    assert not answer_correct(q("SGD", kind="text"), "They use SGDM")


def test_pages():
    assert [parse_page_label(v) for v in (7, "7", "p. 7", "page 7", "S3", "Supp. p. 3", None, "seven")] == \
        [7, 7, 7, 7, "S3", "S3", None, None]
    assert page_correct(q("1", page=7), "7") and page_correct(q("1", page=7, also=[12]), 12)
    assert not page_correct(q("1", page=7), 8) and not page_correct(q("1", page=7), None)


def test_reply_parsing_takes_the_last_json_line():
    reply = 'I think {"answer": "1"} at first.\nActually:\n{"answer": "4000", "page": 7}'
    assert parse_reply(reply) == ("4000", 7)
    assert parse_reply("no json here") == (None, None)
    assert parse_reply('{"answer": 0.98, "page": null}') == ("0.98", None)


def test_report_compares_only_questions_every_condition_answered(tmp_path):
    def rec(i, cond, correct, page):
        return {"id": i, "where": "table", "condition": cond, "model": "m", "correct": correct,
                "page_correct": page, "tokens": 100, "cost_usd": 0.01, "seconds": 5, "error": None}
    (tmp_path / "memory.jsonl").write_text("\n".join(json.dumps(rec(i, "memory", i == "a", False)) for i in "ab"))
    failed = {**rec("a", "leafwright", False, False), "error": "timed out"}
    (tmp_path / "leafwright.jsonl").write_text(json.dumps(failed) + "\n" + json.dumps(rec("a", "leafwright", True, True)))
    text = recall.report(tmp_path)
    assert "1 questions" in text and "| memory | 100% | 0% | 0% |" in text
    assert "| leafwright | 100% | 100% | 100% |" in text


def test_benchmark_files_parse():
    papers = recall.load_papers()
    assert len(papers) >= 30 and all(p.arxiv[-2:-1] == "v" or p.arxiv[-3:-2] == "v" for p in papers.values())
    if (recall.DATA / "questions.yaml").exists():
        questions = recall.load_questions()
        assert all(x.paper in papers for x in questions)
        assert len({x.id for x in questions}) == len(questions)


# -- the harness, end to end with a stand-in agent ----------------------------------------

QUESTIONS = """
- id: vaswani2017attention/warmup
  paper: vaswani2017attention
  question: How many warmup steps?
  answer: "4000"
  kind: number
  where: body
  evidence: {page: 7, quote: "We used warmup_steps = 4000."}
- id: vaswani2017attention/dropout
  paper: vaswani2017attention
  question: Which dropout rate?
  answer: "0.1"
  kind: number
  where: body
  evidence: {page: 8, quote: "For the base model, we use a rate of Pdrop = 0.1."}
"""


def test_run_and_report_with_a_command_agent(tmp_path, capsys):
    qfile = tmp_path / "q.yaml"
    qfile.write_text(QUESTIONS)
    # The stand-in knows one answer, cites the wrong page for it, and sees its condition.
    agent = tmp_path / "agent.py"
    agent.write_text("import os, sys\nprompt = sys.stdin.read()\n"
                     "cond = os.environ['LEAFWRIGHT_BENCH_CONDITION']\n"
                     "assert ('leafwright' in prompt) == (cond == 'leafwright')\n"
                     "assert (cond == 'leafwright') == bool(os.environ.get('LEAFWRIGHT_PROJECT'))\n"
                     "ans = '4000' if 'warmup' in prompt else '0.3'\n"
                     "print('thinking...')\nprint('{\"answer\": \"%s\", \"page\": 7}' % ans)\n")
    out = tmp_path / "results"
    for cond in ("memory", "leafwright"):
        assert recall.main(["--questions", str(qfile), "run", "--condition", cond, "--out", str(out),
                            "--agent-cmd", f"{sys.executable} {agent}", "--jobs", "2"]) == 0
    rows = [json.loads(x) for x in (out / "leafwright.jsonl").read_text().splitlines()]
    by_id = {r["id"].split("/")[1]: r for r in rows}
    assert by_id["warmup"]["correct"] and by_id["warmup"]["page_correct"]
    assert not by_id["dropout"]["correct"] and not by_id["dropout"]["page_correct"]
    # Rerunning skips what's done.
    recall.main(["--questions", str(qfile), "run", "--condition", "memory", "--out", str(out),
                 "--agent-cmd", "false"])
    assert "0 to answer" in capsys.readouterr().out
    assert "| leafwright | 50% | 50% | 50% |" in recall.report(out)


def test_mcp_config_starts_a_working_server(tmp_path):
    import asyncio

    from mcp import Client, StdioServerParameters

    from leafwright import api

    api.init(tmp_path / "p")
    cfg = json.loads(recall.leafwright_mcp_config(tmp_path / "p", tmp_path).read_text())["mcpServers"]["leafwright"]
    params = StdioServerParameters(command=cfg["command"], args=cfg["args"], env={**cfg["env"], "PATH": "/usr/bin:/bin"})

    async def go():
        async with Client(params) as c:
            return {t.name for t in (await c.list_tools()).tools}
    assert {"ref_add", "ref_find", "ref_page"} <= asyncio.run(go())
