import json

import pytest

from leafwright.arxiv import make_key, parse_arxiv_id, parse_entries
from leafwright.bib import bibtex
from leafwright.claims import load_claims
from leafwright.cli import main

from conftest import write_paper

ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/1706.03762v7</id>
    <published>2017-06-12T17:57:34Z</published>
    <title>Attention Is All
      You Need</title>
    <summary>The dominant sequence transduction models.</summary>
    <author><name>Ashish Vaswani</name></author>
    <author><name>Noam Shazeer</name></author>
    <arxiv:primary_category term="cs.CL"/>
  </entry>
</feed>"""


@pytest.mark.parametrize("ref,expected", [
    ("1706.03762", "1706.03762"),
    ("arXiv:1706.03762v7", "1706.03762v7"),
    ("https://arxiv.org/pdf/1706.03762v5", "1706.03762v5"),
    ("https://arxiv.org/abs/hep-th/9901001", "hep-th/9901001"),
    ("Attention is all you need", None),
])
def test_parse_arxiv_id(ref, expected):
    assert parse_arxiv_id(ref) == expected


def test_parse_entries_and_key():
    (meta,) = parse_entries(ATOM)
    assert meta.arxiv_id == "1706.03762"
    # The PDF and the URL in refs.txt are pinned to the version described.
    assert meta.version == "v7" and meta.pdf_url == "https://arxiv.org/pdf/1706.03762v7"
    assert meta.abs_url == "https://arxiv.org/abs/1706.03762v7"
    assert meta.title == "Attention Is All You Need"
    assert make_key(meta) == "vaswani2017attention"
    bib = bibtex("vaswani2017attention", meta.to_dict())
    assert bib.startswith("@misc{vaswani2017attention,") and "eprint = {1706.03762}" in bib




def test_init_is_idempotent(tmp_path, capsys):
    assert main(["init", str(tmp_path / "p")]) == 0
    assert "created leafwright.toml" in capsys.readouterr().out
    assert main(["init", str(tmp_path / "p")]) == 0
    assert "already a leafwright project" in capsys.readouterr().out


def test_claim_add_verifies_the_quote(project, store, capsys):
    p = ["--project", str(project.root)]
    bad = ["claim", "add", "bleu", "--key", "vaswani2017attention", "--page", "8",
           "--quote", "big model achieves a BLEU score of 41.8"]
    assert main(bad + p) == 2
    assert "a number in the quote is not" in capsys.readouterr().err
    assert load_claims(project.claims_path) == []

    good = ["claim", "add", "warmup", "--key", "vaswani2017attention", "--page", "7",
            "--quote", "warmup_steps = 4000", "--text", "4000 warmup steps"]
    assert main(good + p) == 0
    (c,) = load_claims(project.claims_path)
    assert (c.id, c.source.page) == ("warmup", 7)
    # The template's comments survive the append.
    assert project.claims_path.read_text().startswith("# Claims in the paper")

    assert main(good + p) == 2  # duplicate id


def test_claim_add_points_to_the_right_page(project, store, capsys):
    args = ["claim", "add", "w", "--key", "vaswani2017attention", "--page", "2",
            "--quote", "warmup_steps = 4000", "--project", str(project.root)]
    assert main(args) == 2
    assert "on page 7" in capsys.readouterr().err


def test_check_exit_codes_and_json(project, store, capsys):
    write_paper(project, "\\cite{missing2020}")
    assert main(["check", "--json", "--project", str(project.root)]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and out["findings"][0]["rule"] == "cite-resolves"

    write_paper(project, "\\cite{vaswani2017attention}")
    assert main(["check", "--project", str(project.root)]) == 0


def test_ref_find_and_page(project, store, capsys):
    assert main(["ref", "find", "warmup_steps = 4000", "--project", str(project.root)]) == 0
    assert "vaswani2017attention p.7" in capsys.readouterr().out
    assert main(["ref", "page", "vaswani2017attention", "7", "--project", str(project.root)]) == 0
    assert "5.3 Optimizer" in capsys.readouterr().out


def test_a_project_in_a_subfolder_is_pointed_to(tmp_path, monkeypatch):
    """Running from a repository whose leafwright project lives in literature/ says so,
    instead of suggesting an init that would scatter folders into the repository."""
    import pytest

    from leafwright import LeafwrightError
    from leafwright.project import find_project

    (tmp_path / "literature").mkdir()
    (tmp_path / "literature" / "leafwright.toml").write_text("")
    monkeypatch.delenv("LEAFWRIGHT_PROJECT", raising=False)
    with pytest.raises(LeafwrightError, match=r"there is a project in literature/: run from there \(`cd literature`\) or pass `--project literature`"):
        find_project(tmp_path)
    assert find_project(tmp_path / "literature").root == (tmp_path / "literature").resolve()
