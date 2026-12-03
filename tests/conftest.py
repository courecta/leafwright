import json

import pytest

from leafwright.arxiv import ArxivMeta
from leafwright.pages import format_pages
from leafwright.project import init_project
from leafwright.refs import RefStore

PAGE_1 = "Attention Is All You Need\nAshish Vaswani, Noam Shazeer\nAbstract\nThe dominant sequence transduction models..."
PAGE_7 = (
    "5.3 Optimizer\nWe used the Adam optimizer [20] with \u03b21 = 0.9, \u03b22 = 0.98 and \u03f5 = 10\u22129. "
    "We varied the learning\nrate over the course of training. This corresponds to increasing the "
    "learning rate linearly for the first warmup_steps training steps. We used\nwarmup_steps = 4000.\n"
    "5.4 Regularization\nWe employ three types of regu-\nlarization during training."
)
PAGE_8 = "On the WMT 2014 English-to-French translation task, our big model achieves a BLEU score of 41.0."

META = ArxivMeta(arxiv_id="1706.03762", title="Attention Is All You Need",
                 authors=["Ashish Vaswani", "Noam Shazeer"], year="2017", primary_category="cs.CL")


def add_fake_ref(store: RefStore, key: str = "vaswani2017attention", pages=None) -> None:
    """A source as `ref add` would leave it, without the network."""
    pages = pages or [PAGE_1, "p2", "p3", "p4", "p5", "p6", PAGE_7, PAGE_8]
    store.dir.mkdir(parents=True, exist_ok=True)
    with store.list_path.open("a", encoding="utf-8") as f:
        f.write(f"{key},https://arxiv.org/abs/1706.03762\n")
    store.pdf_path(key).write_bytes(b"%PDF-1.5 fake")
    store.meta_path(key).write_text(json.dumps(META.to_dict()), encoding="utf-8")
    store.pages_path(key).write_text(format_pages(pages), encoding="utf-8")
    store.write_bib()


@pytest.fixture
def project(tmp_path):
    proj, _ = init_project(tmp_path / "proj")
    return proj


@pytest.fixture
def store(project):
    s = RefStore(project)
    add_fake_ref(s)
    return s


def write_paper(project, body: str) -> None:
    project.main_tex.write_text(
        "\\documentclass{article}\n\\begin{document}\n" + body + "\n\\bibliography{refs}\n\\end{document}\n",
        encoding="utf-8",
    )


def write_claims(project, text: str) -> None:
    project.claims_path.write_text(text, encoding="utf-8")
