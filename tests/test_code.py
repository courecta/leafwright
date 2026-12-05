"""ref code: finding a paper's own repository and cloning it pinned."""

import pytest

from leafwright import LeafwrightError, api
from leafwright import code as codemod
from leafwright.code import CodeStore, choose, find_candidates, load_code, normalize_repo

pymupdf = pytest.importorskip("pymupdf")


def test_normalize_repo():
    assert normalize_repo("https://github.com/imperial-qore/TranAD/tree/main/src") == \
        "https://github.com/imperial-qore/TranAD"
    assert normalize_repo("github.com/khundman/telemanom.git).") == "https://github.com/khundman/telemanom"
    assert normalize_repo("https://github.com/features/actions") is None
    assert normalize_repo("https://example.com/a/b") is None


def make_pdf(path, pages):
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_textbox(pymupdf.Rect(50, 50, 550, 800), text, fontsize=9)
    doc.save(path)
    return path


META = {"title": "TranAD: Deep Transformer Networks for Anomaly Detection", "authors": ["Shreshth Tuli", "G Casale"]}


def test_the_papers_own_repo_wins(tmp_path):
    pdf = make_pdf(tmp_path / "p.pdf", [
        "TranAD: Deep Transformer Networks for Anomaly Detection\nAbstract ... Our code is available at\n"
        "https://github.com/imperial-qore/TranAD.",
        "Baselines\n1https://github.com/NetManAIOps/OmniAnomaly\n2https://github.com/khundman/telemanom",
        "References\n[1] K. Hundman et al. Detecting spacecraft anomalies. In Proceedings of KDD, 2018. "
        "URL https://github.com/khundman/telemanom",
    ])
    cands = find_candidates(pdf, META)
    best = choose(cands)
    assert best.url == "https://github.com/imperial-qore/TranAD"
    assert "says the code is there" in best.reasons and "repo named like the paper's method" in best.reasons
    by_url = {c.url: c for c in cands}
    # Footnote lists of baselines and bibliography entries don't count as "our code".
    omni = by_url["https://github.com/NetManAIOps/OmniAnomaly"]
    assert omni.reasons == ["on page 2"] and omni.score == 1
    assert "cited in the references" in by_url["https://github.com/khundman/telemanom"].reasons


def test_ambiguous_or_missing_repo_asks_for_one(tmp_path):
    pdf = make_pdf(tmp_path / "p.pdf", ["A paper.\nhttps://github.com/a/one https://github.com/b/two"])
    assert choose(find_candidates(pdf, {"title": "Something"})) is None
    assert choose(find_candidates(None, {"title": "Something"}, hf_repo="https://github.com/x/y")).url == \
        "https://github.com/x/y"


@pytest.fixture
def fake_clone(monkeypatch):
    calls = []

    def clone(url, dest, commit=None):
        calls.append((url, commit))
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "README.md").write_text(url)
        return commit or f"{len(calls):040d}"

    monkeypatch.setattr(codemod, "clone", clone)
    monkeypatch.setattr(codemod, "repo_size_mb", lambda client, url: 3.0)
    monkeypatch.setattr(codemod, "hf_repo", lambda client, arxiv_id: None)
    return calls


def test_fetch_pins_and_restores(project, store, fake_clone):
    cs = CodeStore(project, client=object())
    with pytest.raises(LeafwrightError, match="no repository.*--repo"):
        cs.fetch("vaswani2017attention")  # the fake PDF links to nothing
    r = cs.fetch("vaswani2017attention", repo="https://github.com/tensorflow/tensor2tensor/tree/master")
    assert r["status"] == "added" and r["repo"] == "https://github.com/tensorflow/tensor2tensor"
    assert load_code(cs.list_path)[0].commit == r["commit"]
    assert (cs.dir / ".gitignore").read_text() == "*\n"  # clones stay out of the project's git
    assert cs.fetch("vaswani2017attention")["status"] == "exists"
    assert api.ref_list(project)[0]["code"] == "refs/code/vaswani2017attention"

    # A fresh checkout has code.txt but no clone: sync brings back the same commit.
    import shutil

    shutil.rmtree(cs.path("vaswani2017attention"))
    rows = api.ref_sync(project)
    assert {"key": "vaswani2017attention (code)", "status": "restored", "commit": r["commit"]} in rows
    assert fake_clone[-1] == (r["repo"], r["commit"])

    up = cs.fetch("vaswani2017attention", update=True)
    assert up["status"] == "updated" and fake_clone[-1][1] is None

    api.ref_remove(project, "vaswani2017attention")
    assert load_code(cs.list_path) == [] and not cs.path("vaswani2017attention").exists()


def test_fetch_refuses_huge_repos_and_unknown_keys(project, store, fake_clone, monkeypatch):
    cs = CodeStore(project, client=object())
    with pytest.raises(LeafwrightError, match="not in refs"):
        cs.fetch("nobody2020nothing", repo="https://github.com/a/b")
    monkeypatch.setattr(codemod, "repo_size_mb", lambda client, url: 4000.0)
    with pytest.raises(LeafwrightError, match="4000 MB.*--max-mb"):
        cs.fetch("vaswani2017attention", repo="https://github.com/a/b")
    assert cs.fetch("vaswani2017attention", repo="https://github.com/a/b", max_mb=5000)["status"] == "added"


def test_clone_only_fetches_https(tmp_path):
    for url in ("file:///etc", "ssh://git@github.com/a/b", "/home/me/repo"):
        with pytest.raises(LeafwrightError, match="only https"):
            codemod.clone(url, tmp_path / "x")
