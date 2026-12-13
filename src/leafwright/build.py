"""`leafwright build`: compile the paper and measure it against its page budget.

Output goes to .build/ at the project root, outside paper/, so build files never
sync to Overleaf.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import LeafwrightError
from .pages import extract_pages
from .project import Project

BUILD_DIR = ".build"
_REFS_HEADING = re.compile(r"^\s*(?:[A-Z]?\d*\.?\s*)?(references|bibliography)\s*$",
                           re.IGNORECASE | re.MULTILINE)
# Text above a References heading that still counts as main text.
_MIN_MAIN_CHARS = 200


@dataclass
class BuildResult:
    ok: bool
    pdf: Path | None
    pages: int = 0
    main_pages: int = 0
    page_limit: int = 0
    warnings: list[str] = field(default_factory=list)
    log_tail: str = ""

    @property
    def over_limit(self) -> bool:
        return bool(self.page_limit) and self.main_pages > self.page_limit


def build_dir(project: Project) -> Path:
    return project.root / BUILD_DIR


def output_pdf(project: Project) -> Path:
    return build_dir(project) / (project.require_main().stem + ".pdf")


def page_limit(project: Project) -> int:
    try:
        return int(project.config.get("paper", {}).get("page_limit", 0) or 0)
    except (TypeError, ValueError):
        raise LeafwrightError("leafwright.toml: paper.page_limit must be a whole number") from None


def main_text_pages(page_texts: list[str]) -> int:
    """Pages before the references. A References heading partway down a page means
    that page still holds main text."""
    for n, text in enumerate(page_texts, start=1):
        m = _REFS_HEADING.search(text)
        if m:
            return n if len(text[: m.start()].strip()) >= _MIN_MAIN_CHARS else n - 1
    return len(page_texts)


def measure(pdf: Path) -> tuple[int, int]:
    """(all pages, main-text pages)."""
    texts = extract_pages(pdf)
    return len(texts), main_text_pages(texts)


def compiler_command(project: Project) -> list[str]:
    out = f"-outdir={build_dir(project)}"
    if shutil.which("latexmk"):
        return ["latexmk", "-pdf", "-interaction=nonstopmode", "-halt-on-error",
                "-file-line-error", out, project.require_main().name]
    if shutil.which("tectonic"):
        return ["tectonic", "--keep-logs", "--outdir", str(build_dir(project)), project.require_main().name]
    raise LeafwrightError("no LaTeX compiler found: install latexmk (TeX Live) or tectonic, "
                         "or compile in Overleaf")


def _log_warnings(log_text: str) -> list[str]:
    warnings = []
    overfull = len(re.findall(r"^Overfull \\hbox", log_text, re.MULTILINE))
    if overfull:
        warnings.append(f"{overfull} overfull line(s): text or a table runs into the margin")
    for kind in ("Citation", "Reference"):
        missing = sorted(set(re.findall(rf"LaTeX Warning: {kind} `([^']+)'.*undefined", log_text)))
        if missing:
            warnings.append(f"undefined {kind.lower()}s: {', '.join(missing)}")
    return warnings


def build(project: Project, run=subprocess.run) -> BuildResult:
    main = project.require_main()
    build_dir(project).mkdir(exist_ok=True)
    cmd = compiler_command(project)
    # From the main file's folder, as Overleaf compiles: its \\input paths are relative to it.
    proc = run(cmd, cwd=main.parent, capture_output=True, text=True, errors="replace")
    pdf = output_pdf(project)
    log = build_dir(project) / (main.stem + ".log")
    log_text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-25:])
    result = BuildResult(ok=proc.returncode == 0 and pdf.exists(), pdf=pdf if pdf.exists() else None,
                         page_limit=page_limit(project), warnings=_log_warnings(log_text), log_tail=tail)
    if result.pdf:
        result.pages, result.main_pages = measure(result.pdf)
    return result


def stale_sources(project: Project, pdf: Path) -> list[Path]:
    """Paper files changed since pdf was built."""
    built = pdf.stat().st_mtime
    return [p for p in project.paper_dir.rglob("*")
            if p.is_file() and p.suffix in (".tex", ".bib", ".sty", ".cls") and p.stat().st_mtime > built]
