import json
import os
import sys
from pathlib import Path

import pytest

from leafwright import build as build_mod
from leafwright import check as check_mod
from leafwright.check import run_checks
from leafwright.cli import main
from leafwright.metrics import log_metric
from leafwright.runs import current_runs, execute, render_results_tex, write_results_tex

from conftest import write_claims, write_paper

SRC = str(Path(__file__).resolve().parents[1] / "src")

TRAIN = """\
import sys
from leafwright import log_metric
print("training...")
log_metric("bleu", {bleu}, fmt={fmt!r})
log_metric("acc", 0.913)
sys.exit({exit})
"""


@pytest.fixture(autouse=True)
def child_can_import_leafwright(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", SRC + os.pathsep + os.environ.get("PYTHONPATH", ""))


def train(project, name="base", bleu=29.134, fmt="{:.1f}", exit=0):
    (project.root / "code" / "train.py").write_text(TRAIN.format(bleu=bleu, fmt=fmt, exit=exit))
    return execute(project, [sys.executable, "code/train.py"], name=name, echo=False)


def rules(findings, level=None):
    return sorted(f.rule for f in findings if level is None or f.level == level)


# -- runs ---------------------------------------------------------------------------


def test_run_is_recorded_and_feeds_results_tex(project):
    run = train(project)
    assert run.ok and run.name == "base"
    assert run.display("bleu") == "29.1" and run.display("acc") == "0.913"
    record = json.loads((run.dir / "run.json").read_text())
    assert record["exit_code"] == 0 and record["code_fingerprint"]
    assert "training..." in (run.dir / "log.txt").read_text()
    tex = render_results_tex(project)
    assert r"\@namedef{lwres@base@bleu}{29.1}" in tex
    assert r"\providecommand{\result}[2]" in tex


def test_failed_run_does_not_replace_the_current_one(project):
    good = train(project, bleu=29.0)
    bad = train(project, bleu=99.9, exit=3)
    assert bad.exit_code == 3 and not bad.ok
    assert current_runs(project)["base"].id == good.id


def test_latest_successful_run_wins_unless_pinned(project):
    first = train(project, bleu=1.5)
    second = train(project, bleu=2.5)
    assert current_runs(project)["base"].id == second.id
    project.config.setdefault("results", {})["pins"] = {"base": first.id}
    assert current_runs(project)["base"].id == first.id


def test_unknown_command_is_recorded_as_failed(project):
    run = execute(project, ["no-such-command-xyz"], name="x", echo=False)
    assert run.exit_code == 127


def test_log_metric_outside_a_run_is_a_noop(monkeypatch, tmp_path):
    monkeypatch.delenv("LEAFWRIGHT_RUN_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    log_metric("x", 1.0)
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(ValueError):
        log_metric("bad name", 1)
    with pytest.raises(ValueError):
        log_metric("x", float("nan"))


# -- check rules ----------------------------------------------------------------------


def test_paper_using_the_macro_passes(project):
    train(project)
    write_results_tex(project)
    write_paper(project, r"We reach \result{base}{bleu} BLEU.")
    assert run_checks(project) == []


def test_unknown_run_or_metric_is_an_error(project):
    train(project)
    write_results_tex(project)
    write_paper(project, "\\result{base}{f1} and \\result{large}{bleu}")
    f = run_checks(project)
    assert rules(f, "error") == ["result-exists", "result-exists"]
    assert "has no metric `f1`" in f[0].message or "has no metric `f1`" in f[1].message


def test_stale_results_tex_is_an_error(project):
    train(project)  # run without regenerating paper/results.tex
    f = run_checks(project)
    assert rules(f, "error") == ["results-generated"]


def test_hand_typed_number_in_results_table(project):
    train(project)
    write_results_tex(project)
    write_paper(project, "\n".join([
        r"\begin{tabular}{lc}",
        r"Ours & \result{base}{bleu} \\",
        r"Ours (no warmup) & 27.4 \\",
        r"Transformer~\cite{vaswani2017attention} & 28.4 \\",
        r"Baseline & 25.0 \\ % leafwright: literal",
        r"\end{tabular}",
    ]))
    f = [x for x in run_checks(project) if x.rule == "number-from-macro"]
    assert [(x.level, x.line) for x in f] == [("error", 5)]
    assert "27.4" in f[0].message


def test_tables_without_the_macro_are_left_alone(project):
    write_paper(project, "\\begin{tabular}{lc}\nLR & 0.001 \\\\\n\\end{tabular}")
    assert run_checks(project) == []


def test_number_copied_from_a_run_is_an_error(project):
    train(project, fmt=None)  # display "29.134"
    write_results_tex(project)
    write_paper(project, r"We reach 29.134 BLEU, i.e. \result{base}{bleu}.")
    f = run_checks(project)
    assert rules(f) == ["number-from-macro"]
    assert f[0].level == "error" and "\\result{base}{bleu}" in f[0].fix


def test_result_claim_must_use_the_macro_on_its_line(project):
    train(project)
    write_results_tex(project)
    write_claims(project, "- id: our-bleu\n  result: {run: base, metric: bleu}\n")
    write_paper(project, "We reach 29.1 BLEU. % claim: our-bleu")
    assert "number-from-macro" in rules(run_checks(project), "error")
    write_paper(project, r"We reach \result{base}{bleu} BLEU. % claim: our-bleu")
    assert run_checks(project) == []


def test_result_claim_with_unknown_metric(project):
    train(project)
    write_results_tex(project)
    write_claims(project, "- id: c\n  result: {run: base, metric: rouge}\n")
    write_paper(project, r"\result{base}{bleu} % claim: c")
    assert "result-exists" in rules(run_checks(project), "error")


def test_results_made_with_old_code_are_flagged(project):
    train(project)
    write_results_tex(project)
    write_paper(project, r"\result{base}{bleu}")
    with (project.root / "code" / "train.py").open("a") as f:
        f.write("# changed\n")
    f = run_checks(project)
    assert rules(f) == ["results-fresh"] and f[0].level == "error"
    # Pinning says the old run is intended.
    project.config.setdefault("results", {})["pins"] = {"base": current_runs(project)["base"].id}
    write_results_tex(project)
    assert run_checks(project) == []


# -- pages --------------------------------------------------------------------------


@pytest.mark.parametrize("pages,expected", [
    (["intro " * 100, "method " * 100, "References\n[1] A. Author"], 2),
    (["intro " * 100, "more " * 100 + "\nReferences\n[1] ..."], 2),  # starts mid-page
    (["intro " * 100, "6 References\n[1] ..."], 1),
    (["intro", "no heading anywhere"], 2),
])
def test_main_text_pages(pages, expected):
    assert build_mod.main_text_pages(pages) == expected


def _fake_pdf(project):
    pdf = build_mod.output_pdf(project)
    pdf.parent.mkdir(exist_ok=True)
    pdf.write_bytes(b"%PDF fake")
    os.utime(pdf, (2e9, 2e9))  # newer than the sources
    return pdf


def test_page_budget(project, monkeypatch):
    project.config["paper"]["page_limit"] = 9
    assert rules(run_checks(project)) == ["page-budget"]  # not built yet: warning
    _fake_pdf(project)
    monkeypatch.setattr(check_mod, "measure", lambda pdf: (14, 10))
    f = run_checks(project)
    assert rules(f, "error") == ["page-budget"] and "10 pages; the limit is 9" in f[0].message
    monkeypatch.setattr(check_mod, "measure", lambda pdf: (14, 9))
    assert run_checks(project) == []


def test_stale_build_is_a_warning(project, monkeypatch):
    project.config["paper"]["page_limit"] = 9
    pdf = _fake_pdf(project)
    os.utime(pdf, (1e9, 1e9))  # older than main.tex
    monkeypatch.setattr(check_mod, "measure", lambda pdf: (5, 5))
    f = run_checks(project)
    assert rules(f) == ["page-budget"] and "older than" in f[0].message


def test_build_reports_pages_and_log_warnings(project, monkeypatch):
    project.config["paper"]["page_limit"] = 8
    monkeypatch.setattr(build_mod, "compiler_command", lambda p: ["fake-latex"])
    monkeypatch.setattr(build_mod, "measure", lambda pdf: (11, 9))

    def fake_run(cmd, cwd, **kw):
        out = build_mod.build_dir(project)
        (out / "main.pdf").write_bytes(b"%PDF")
        (out / "main.log").write_text(
            "Overfull \\hbox (12.0pt too wide) in paragraph\n"
            "LaTeX Warning: Citation `smith2020' on page 2 undefined on input line 4.\n")
        class P:
            returncode, stdout, stderr = 0, "", ""
        return P()

    r = build_mod.build(project, run=fake_run)
    assert r.ok and (r.pages, r.main_pages) == (11, 9) and r.over_limit
    assert any("overfull" in w for w in r.warnings)
    assert any("smith2020" in w for w in r.warnings)


# -- CLI ------------------------------------------------------------------------------


def test_cli_run_and_results(project, capsys):
    (project.root / "code" / "train.py").write_text(TRAIN.format(bleu=29.134, fmt="{:.1f}", exit=0))
    root = ["--project", str(project.root)]
    assert main(["run", "--name", "base", "-q", *root, "--", sys.executable, "code/train.py"]) == 0
    err = capsys.readouterr().err
    assert "\\result{base}{bleu} = 29.1" in err
    assert main(["results", "--json", *root]) == 0
    rows = json.loads(capsys.readouterr().out.split("\n(")[0])
    assert rows[0]["name"] == "base" and rows[0]["metrics"]["bleu"] == "29.1"
    assert main(["check", *root]) == 0


def test_cli_run_passes_the_exit_code_through(project):
    (project.root / "code" / "train.py").write_text(TRAIN.format(bleu=1.0, fmt=None, exit=4))
    assert main(["run", "-q", "--project", str(project.root), "--", sys.executable, "code/train.py"]) == 4


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="needs a Python without leafwright installed")
def test_log_metric_works_under_any_python(project, monkeypatch):
    """`run -- python3 train.py` must work even when that Python never installed leafwright."""
    monkeypatch.delenv("PYTHONPATH", raising=False)
    (project.root / "code" / "train.py").write_text(TRAIN.format(bleu=1.5, fmt=None, exit=0))
    run = execute(project, ["/usr/bin/python3", "-s", "code/train.py"], name="sys", echo=False)
    assert run.exit_code == 0 and run.display("bleu") == "1.5", (run.dir / "log.txt").read_text()
