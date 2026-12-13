"""Adopting a paper written before leafwright: importing the authors' .bib (ref import)
and setting aside the findings already in it (check --baseline)."""

import pytest

from leafwright import LeafwrightError, api
from leafwright.bibimport import identifiers, parse_bib, same_title
from leafwright.check import run_checks
from leafwright.cli import main
from leafwright.sources.lookup import Found

from conftest import write_claims, write_paper

BIB = r"""
@string{neurips = "Advances in Neural Information Processing Systems"}
% a comment line, ignored
@comment{ anything {here} }
@inproceedings{em:86,
  title = {Attention is All you Need},
  author = {Vaswani, Ashish and Shazeer, Noam and others},
  booktitle = neurips # " 30",
  year = 2017,
  eprint = {1706.03762}, archivePrefix = {arXiv}
}
@article{c:21,
  title = "{TranAD}: Deep Transformer Networks for Anomaly Detection in Multivariate Time Series Data",
  author = {Tuli, Shreshth and Casale, Giuliano},
  journal = {Proc. VLDB Endow.}, doi = {https://doi.org/10.14778/3514061.3514067}, year = {2022}
}
@book{book1, title = {Outlier Analysis}, author = {Charu C. Aggarwal}, publisher = {Springer}, year = 2017}
@misc{wrong, title = {A Completely Different Paper About Something Else}, doi = {10.1/x}}
"""


def test_parse_bib():
    entries = {e.key: e for e in parse_bib(BIB)}
    assert list(entries) == ["em:86", "c:21", "book1", "wrong"]
    assert entries["em:86"].get("booktitle") == "Advances in Neural Information Processing Systems 30"
    assert entries["em:86"].get("year") == "2017"
    assert entries["c:21"].get("title").startswith("{TranAD}: Deep")
    assert identifiers(entries["em:86"])[0] == ("arXiv", "1706.03762")
    assert identifiers(entries["c:21"])[0] == ("DOI", "10.14778/3514061.3514067")
    assert identifiers(entries["book1"]) == [("title", "Outlier Analysis")] or \
        identifiers(entries["book1"]) == []  # too short a title to search reliably
    assert same_title("{TranAD}: Deep Transformer Networks for Anomaly Detection",
                      "TranAD: deep transformer networks for anomaly detection")
    assert not same_title("Attention is all you need", "Attention is not all you need at all, really")


TRANAD = "TranAD: Deep Transformer Networks for Anomaly Detection in Multivariate Time Series Data"


@pytest.fixture
def fake_index(store, monkeypatch):
    """Lookups without the network: the TranAD DOI resolves (with a PDF); the stray DOI
    finds some other paper; everything else is unknown."""
    calls = []

    def lookup(ref):
        calls.append(ref)
        if ref == "10.14778/3514061.3514067":
            return Found(url="https://doi.org/10.14778/3514061.3514067",
                         meta={"title": TRANAD, "authors": ["Shreshth Tuli"], "year": "2022", "doi": ref},
                         pdf_urls=["https://example.org/tranad.pdf"])
        if ref == "10.1/x":
            return Found(url="https://doi.org/10.1/x", meta={"title": "Unrelated"}, pdf_urls=["u"])
        raise LeafwrightError("no index has it")

    def download(urls, out):
        out.write_bytes(b"%PDF-1.5 fake")
        return urls[0]

    monkeypatch.setattr(store, "lookup", lookup)
    monkeypatch.setattr(store, "_download_pdf", download)
    monkeypatch.setattr(store, "_index", lambda pdf, out, force, result: out.write_text("") or 1)
    monkeypatch.setattr(api, "RefStore", lambda project: store)
    return calls


def test_import_keeps_the_authors_keys(project, store, fake_index, tmp_path):
    bib = tmp_path / "authors.bib"
    bib.write_text(BIB)
    before = store.list_path.read_text()
    dry = api.ref_import(project, [str(bib)], dry_run=True)
    assert dry["counts"] == {"exists": 1, "would-add": 1, "bib-only": 2}
    assert store.list_path.read_text() == before and not (store.dir / "aliases.txt").exists()

    r = api.ref_import(project, [str(bib)])
    rows = {e["key"]: e for e in r["entries"]}
    # Already in refs/ by its arXiv id: the authors' key now names it too, no lookup.
    assert rows["em:86"]["status"] == "exists" and rows["em:86"]["stored_as"] == "vaswani2017attention"
    # Fetched under a file-safe key, with the authors' key as an alias.
    assert rows["c:21"]["status"] == "added" and rows["c:21"]["stored_as"] == "c-21"
    # A book no index has, and a DOI that leads to another paper: bib only.
    assert rows["book1"]["status"] == "bib-only"
    assert rows["wrong"]["status"] == "bib-only" and "different paper" in rows["wrong"]["notes"][0]
    assert store.aliases() == {"em:86": "vaswani2017attention", "c:21": "c-21"}
    listed = {x["key"]: x for x in api.ref_list(project)}
    assert listed["book1"]["bib_only"] and listed["vaswani2017attention"]["aliases"] == ["em:86"]
    assert "@book{book1" in project.bib_path.read_text() or "book1," in project.bib_path.read_text()

    # The authors' citations now resolve, bib-only ones included.
    write_paper(project, r"Transformers~\cite{em:86} and TranAD~\cite{c:21}; see~\cite{book1}.")
    assert [f for f in run_checks(project, store) if f.rule == "cite-resolves"] == []
    # A claim about a bib-only source is refused until its PDF is there.
    with pytest.raises(LeafwrightError, match="without a PDF"):
        api.claim_add(project, "x", key="book1", page=3, quote="outliers are rare points")
    # A claim on the stored key, cited by the authors' alias, matches.
    write_claims(project, """
- id: warmup
  source: {key: vaswani2017attention, page: 7, quote: "warmup_steps = 4000"}
""")
    write_paper(project, r"We use 4000 warmup steps~\cite[p.~7]{em:86}. % claim: warmup")
    assert [f for f in run_checks(project, store) if f.level == "error"] == []

    # Running it again retries the bib-only entries; the rest are left alone.
    fake_index.clear()
    again = api.ref_import(project, [str(bib)], retry=True)
    assert again["counts"] == {"exists": 2, "bib-only": 2}
    assert "10.14778/3514061.3514067" not in fake_index and "10.1/x" in fake_index

    api.ref_remove(project, "c:21")
    assert store.aliases() == {"em:86": "vaswani2017attention"}


def test_import_defaults_to_the_main_papers_bibliography(project, store, fake_index):
    (project.paper_dir / "ours.bib").write_text(BIB)
    write_paper(project, "Text.")  # \bibliography{refs}: refs.bib doesn't exist
    project.main_tex.write_text(project.main_tex.read_text().replace(r"\bibliography{refs}",
                                                                     r"\bibliography{ours,gone}"))
    r = api.ref_import(project, dry_run=True)
    assert r["files"] == ["paper/ours.bib"] and r["notes"] == ["not found, skipped: gone"]


# -- baseline ----------------------------------------------------------------------------

OLD = r"""The model was trained on 16 TPUs~\cite{vaswani2017attention}.
It reaches 41.0 BLEU~\cite{vaswani2017attention}."""


def test_baseline_reports_only_new_findings(project, store):
    write_paper(project, OLD)
    assert api.check(project)["errors"] == 2
    assert api.check_baseline(project)["recorded"] == 2
    r = api.check(project)
    assert r["ok"] and r["baselined"] == 2 and r["findings"] == []
    assert api.check(project, all=True)["errors"] == 2
    # Lines moving doesn't matter; a new unmarked fact, or an edited old line, is reported.
    write_paper(project, "A new opening line.\n" + OLD.replace("16 TPUs", "8 TPUs")
                + "\nIt uses 6 layers~\\cite{vaswani2017attention}.")
    r = api.check(project)
    assert r["baselined"] == 1 and r["errors"] == 2
    assert sorted(f["message"].split("states ")[1].split(",")[0] for f in r["findings"]) == ["6", "8"]


def test_only_a_person_can_write_the_baseline(project, store, capsys):
    write_paper(project, OLD)
    assert main(["check", "--baseline", "--project", str(project.root)]) == 2  # pytest's stdin isn't a TTY
    assert "must be run by a person" in capsys.readouterr().err
    assert not (project.notes_dir / "baseline.yaml").exists()
