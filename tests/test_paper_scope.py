"""Which .tex files are the paper, and the generated bibliography staying local."""

import pytest

from leafwright import LeafwrightError
from leafwright.check import run_checks
from leafwright.latex import paper_tree
from leafwright.project import load_project
from leafwright.sync import keep_bib_local


def doc(body=""):
    return "\\documentclass{article}\n\\begin{document}\n" + body + "\n\\end{document}\n"


def set_main(project, name):
    project.config.setdefault("paper", {})["main"] = name


def test_new_projects_generate_agent_bib(project):
    assert project.bib_path.name == "agent.bib" and project.bib_path.exists()
    assert "\\bibliography{agent}" in project.main_tex.read_text()


def test_split_paper_is_followed_from_its_main_file(project):
    paper = project.paper_dir
    (paper / "AAAI27" / "sections").mkdir(parents=True)
    (paper / "AAAI27" / "paper.tex").write_text(doc("\\input{sections/intro}\n\\include{sections/method.tex}"))
    (paper / "AAAI27" / "sections" / "intro.tex").write_text("Intro.\n\\input{sections/detail}\n")
    (paper / "AAAI27" / "sections" / "method.tex").write_text("Method.\n% \\input{sections/old}\n")
    (paper / "AAAI27" / "sections" / "detail.tex").write_text("Detail.\n")
    (paper / "AAAI27" / "sections" / "old.tex").write_text("commented out\n")
    names = [p.relative_to(paper).as_posix() for p in paper_tree(paper / "AAAI27" / "paper.tex", paper)]
    assert names == ["AAAI27/paper.tex", "AAAI27/sections/detail.tex", "AAAI27/sections/intro.tex",
                     "AAAI27/sections/method.tex"]


def test_several_documents_ask_which_is_the_paper(project):
    # main.tex from init is the only document: it is the paper, no question.
    assert not [f for f in run_checks(project) if f.rule == "paper-main"]
    (project.paper_dir / "ICME26").mkdir()
    (project.paper_dir / "ICME26" / "main.tex").write_text(doc("We train for 300 epochs~\\cite{nobody2020x}."))
    (f,) = [f for f in run_checks(project) if f.rule == "paper-main"]
    assert f.level == "warning" and "2 documents" in f.message and "Ask the user" in f.message
    assert project.main_tex is None
    with pytest.raises(LeafwrightError, match="which file is the paper"):
        project.require_main()
    # Once the user says which, only that paper's files are checked.
    set_main(project, "main.tex")
    findings = run_checks(project)
    assert not [f for f in findings if f.rule == "paper-main" or "nobody2020x" in f.message]
    set_main(project, "ICME26/main.tex")
    assert any("nobody2020x" in f.message for f in run_checks(project))
    set_main(project, "gone.tex")
    (f,) = [f for f in run_checks(project) if f.rule == "paper-main"]
    assert f.level == "error" and "does not exist" in f.message


def test_old_projects_keep_their_bib_name(tmp_path):
    (tmp_path / "leafwright.toml").write_text('[paper]\nmain = "main.tex"\nbib = "refs.bib"\n')
    assert load_project(tmp_path).bib_path.name == "refs.bib"


def test_sync_setup_keeps_the_bib_out_of_overleaf(project):
    ignore = project.paper_dir / ".overleafignore"
    ignore.write_text("# template\n")
    assert keep_bib_local(project) is True
    assert ignore.read_text().splitlines()[-1] == "/agent.bib"
    assert keep_bib_local(project) is False  # once
