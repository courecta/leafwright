"""Page-tagged text: extraction from PDFs, and finding a quote on a page.

The text is an index, not something to read: it lets `check` confirm a quote is on
its page, and lets an agent grep every source before opening the right PDF page.
Pages are PDF pages counted from 1, not the numbers printed on them.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

from .fsutil import atomic_write

PAGE_MARK = "=== page {n} ==="
_MARK_RE = re.compile(r"^=== page (\d+) ===$", re.MULTILINE)

# A quote must match its page at least this well (0..1) to count as found.
QUOTE_THRESHOLD = 0.9
# Quotes shorter than this (ignoring whitespace) match too much to prove anything.
MIN_QUOTE_CHARS = 12


# -- extraction ----------------------------------------------------------------


def _pymupdf():
    """The PyMuPDF module if installed (new name first; `fitz` is deprecated)."""
    try:
        import pymupdf

        return pymupdf
    except ImportError:
        pass
    try:
        import fitz

        return fitz
    except ImportError:
        return None


def extract_pages(pdf: Path) -> list[str]:
    """Text of each page. Uses PyMuPDF when installed, else pypdf."""
    mu = _pymupdf()
    if mu is not None:
        with mu.open(pdf) as doc:
            return [page.get_text() for page in doc]

    import pypdf

    logging.getLogger("pypdf").setLevel(logging.ERROR)  # noisy about harmless quirks
    reader = pypdf.PdfReader(pdf)
    return [(page.extract_text() or "") for page in reader.pages]


# Named parts of a page, as (x0, y0, x1, y1) fractions with (0, 0) the top left. Halves
# and quarters overlap by a tenth, so a table on the boundary appears whole in one of them.
REGIONS = {
    "top": (0, 0, 1, 0.55), "bottom": (0, 0.45, 1, 1), "middle": (0, 0.25, 1, 0.75),
    "left": (0, 0, 0.55, 1), "right": (0.45, 0, 1, 1),
    "top-left": (0, 0, 0.55, 0.55), "top-right": (0.45, 0, 1, 0.55),
    "bottom-left": (0, 0.45, 0.55, 1), "bottom-right": (0.45, 0.45, 1, 1),
}
ZOOM_PIXELS = 1400  # long side of a zoomed image: about as many tokens as a whole page
MAX_DPI = 400


def parse_region(spec: str) -> tuple[float, float, float, float]:
    """A region of a page: a name from REGIONS, or "x0,y0,x1,y1" as fractions of the
    page with (0, 0) the top left ("0.5,0.2,1,0.6" is the right half, 20-60% down)."""
    spec = (spec or "").strip().lower()
    if spec in REGIONS:
        return REGIONS[spec]
    try:
        box = tuple(float(v) for v in spec.replace(" ", "").split(","))
    except ValueError:
        box = ()
    if len(box) != 4 or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1):
        raise ValueError(f"region {spec!r}: use {', '.join(REGIONS)}, or x0,y0,x1,y1 as fractions "
                         "of the page with 0,0 the top left (e.g. 0.5,0.2,1,0.6)")
    return box  # type: ignore[return-value]


def render_page(pdf: Path, page: int, dpi: int = 110, region: str | None = None) -> bytes | None:
    """PNG of one page (1-based), or None when no renderer is available.

    Figures and tables only survive as pictures; text layers mangle both. With a region,
    only that part is rendered, at a resolution that makes its long side ZOOM_PIXELS
    (up to MAX_DPI): dense tables and small labels become legible.
    """
    box = parse_region(region) if region else None
    mu = _pymupdf()
    if mu is not None:
        try:
            with mu.open(pdf) as doc:
                if not 1 <= page <= doc.page_count:
                    return None
                pg = doc[page - 1]
                if box is None:
                    return pg.get_pixmap(dpi=dpi).tobytes("png")
                r = pg.rect
                clip = mu.Rect(r.x0 + box[0] * r.width, r.y0 + box[1] * r.height,
                               r.x0 + box[2] * r.width, r.y0 + box[3] * r.height)
                zdpi = min(MAX_DPI, int(ZOOM_PIXELS * 72 / max(clip.width, clip.height)))
                return pg.get_pixmap(dpi=zdpi, clip=clip).tobytes("png")
        except Exception:  # a damaged PDF still has its text; just no picture
            return None
    import shutil
    import subprocess
    import tempfile

    if not shutil.which("pdftoppm"):
        return None
    crop: list[str] = []
    if box is not None:  # pdftoppm crops in pixels: find the page size, then the box
        info = subprocess.run(["pdfinfo", "-f", str(page), "-l", str(page), str(pdf)], capture_output=True,
                              text=True, timeout=60) if shutil.which("pdfinfo") else None
        import re

        m = re.search(r"Page\s+\d+\s+size:\s+([\d.]+) x ([\d.]+)", info.stdout if info else "")
        w, h = (float(m.group(1)), float(m.group(2))) if m else (612.0, 792.0)
        dpi = min(MAX_DPI, int(ZOOM_PIXELS * 72 / max((box[2] - box[0]) * w, (box[3] - box[1]) * h)))
        k = dpi / 72
        crop = ["-x", str(int(box[0] * w * k)), "-y", str(int(box[1] * h * k)),
                "-W", str(int((box[2] - box[0]) * w * k)), "-H", str(int((box[3] - box[1]) * h * k))]
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "page"
        proc = subprocess.run(["pdftoppm", "-png", "-r", str(dpi), *crop, "-f", str(page), "-l", str(page),
                               "-singlefile", str(pdf), str(out)], capture_output=True, timeout=60)
        png = out.with_suffix(".png")
        return png.read_bytes() if proc.returncode == 0 and png.exists() else None


def format_pages(pages: list[str]) -> str:
    parts = []
    for n, text in enumerate(pages, start=1):
        # A line that looks like our marker would split the page; defuse it.
        text = _MARK_RE.sub(lambda m: " " + m.group(0), text)
        parts.append(PAGE_MARK.format(n=n) + "\n" + text.rstrip() + "\n")
    return "\n".join(parts)


def write_pages(pdf: Path, out: Path) -> int:
    pages = extract_pages(pdf)
    atomic_write(out, format_pages(pages))
    return len(pages)


def read_pages(path: Path) -> dict[int, str]:
    text = path.read_text(encoding="utf-8")
    marks = list(_MARK_RE.finditer(text))
    pages: dict[int, str] = {}
    for m, nxt in zip(marks, marks[1:] + [None]):
        end = nxt.start() if nxt else len(text)
        pages[int(m.group(1))] = text[m.end() + 1 : end].rstrip("\n")
    return pages


# -- matching ------------------------------------------------------------------

_CHAR_MAP = str.maketrans({
    "−": "-", "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "`": "'",
    "“": '"', "”": '"', "„": '"',
    "­": None,  # soft hyphen
})
_WS_RE = re.compile(r"\s+")
_HYPHEN_BREAK_RE = re.compile(r"-[ \t]*\n\s*")
_NUM_GAP_RE = re.compile(r"(?<=[\d.,])\s+(?=\d)")


def normalize(text: str, dehyphenate: bool = False) -> str:
    """Compare text the way a reader would: ligatures, dashes, quotes, case and
    whitespace don't matter. PDF text layers are inconsistent about all of them."""
    text = unicodedata.normalize("NFKC", text).translate(_CHAR_MAP)
    if dehyphenate:
        text = _HYPHEN_BREAK_RE.sub("", text)  # "compu-\nting" -> "computing"
    # Drop whitespace, except between numbers: "4000.\n5.4" must not become "4000.5.4".
    text = _NUM_GAP_RE.sub("\x00", text)
    return _WS_RE.sub("", text).replace("\x00", " ").lower()


_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
# A window whose numbers differ from the quote's scores at most this, whatever its
# text similarity: "41.8" vs "41.0" is one character, but it is the whole point.
NUMBER_MISMATCH_CAP = 0.75


def _numbers_match(needle: str, window: str) -> bool:
    """Every number in needle appears, whole, in window."""
    for num in _NUMBER_RE.findall(needle):
        if not re.search(rf"(?<![\d.,]){re.escape(num)}(?![\d]|[.,]\d)", window):
            return False
    return True


def _partial_ratio(needle: str, hay: str, check_numbers: bool = True) -> float:
    """Best similarity between needle and any same-length window of hay.
    Numbers in needle must appear exactly in the window, or it is capped."""
    if not needle:
        return 0.0
    if needle in hay:
        return 1.0
    slack = 4  # look a little past the window for numbers cut at its edge

    def score(start: int, end: int) -> float:
        window = hay[start:end]
        r = SequenceMatcher(None, needle, window, autojunk=False).ratio()
        if check_numbers and not _numbers_match(needle, hay[max(0, start - slack) : end + slack]):
            r = min(r, NUMBER_MISMATCH_CAP)
        return r

    if len(hay) <= len(needle):
        return score(0, len(hay))
    best = 0.0
    seen: set[int] = set()
    for i, j, n in SequenceMatcher(None, hay, needle, autojunk=False).get_matching_blocks():
        if n < 3:
            continue
        start = max(0, min(i - j, len(hay) - len(needle)))
        if start in seen:
            continue
        seen.add(start)
        best = max(best, score(start, start + len(needle)))
        if best == 1.0:
            break
    return best


def quote_score(quote: str, page_text: str, check_numbers: bool = True) -> float:
    """How well quote appears in page_text, 0..1. Text may differ slightly (PDF text
    layers are noisy); numbers may not, unless check_numbers is False."""
    q = normalize(quote)
    return max(
        _partial_ratio(q, normalize(page_text), check_numbers),
        _partial_ratio(q, normalize(page_text, dehyphenate=True), check_numbers),
    )


def quote_length(quote: str) -> int:
    return len(normalize(quote))


# -- page labels ---------------------------------------------------------------------
# Pages of the paper are numbers (7); pages of its supplementary material are "S3".

Page = int | str
_SUPP_PAGE_RE = re.compile(r"^(?:s|supp\w*\.?[\s~]*(?:pp?\.?[\s~]*)?)(\d+)$", re.IGNORECASE)


def parse_page(value) -> Page:
    """7, "7" -> 7; "S3", "s3", "supp. p. 3" -> "S3"."""
    if isinstance(value, bool):
        raise ValueError(f"not a page: {value!r}")
    if isinstance(value, int):
        if value < 1:
            raise ValueError(f"pages count from 1, not {value}")
        return value
    text = str(value).strip()
    if text.isdigit():
        return parse_page(int(text))
    m = _SUPP_PAGE_RE.match(text)
    if m and int(m.group(1)) >= 1:
        return f"S{int(m.group(1))}"
    raise ValueError(f"not a page: {value!r} (use 7 for the paper, S3 for its supplement)")


def is_supp(page: Page) -> bool:
    return isinstance(page, str)


def page_number(page: Page) -> int:
    """The page within its own PDF: 7 -> 7, "S3" -> 3."""
    return page if isinstance(page, int) else int(page[1:])


def page_order(page: Page) -> tuple[int, int]:
    return (1 if is_supp(page) else 0, page_number(page))


def describe_pages(pages: dict) -> str:
    main = [p for p in pages if not is_supp(p)]
    supp = [p for p in pages if is_supp(p)]
    out = f"pages 1-{max(main)}" if main else "no pages"
    if supp:
        out += f" and supplement S1-S{max(page_number(p) for p in supp)}"
    return out


def locate(quote: str, pages: dict) -> list[tuple[Page, float]]:
    """Every page with its score for quote, best first."""
    scored = [(n, quote_score(quote, text)) for n, text in pages.items()]
    return sorted(scored, key=lambda x: (-x[1], page_order(x[0])))


# PDF text layers drop LaTeX notation: d_{model} comes out as "dmodel", $h=8$ as "h = 8".
_NOTATION_RE = re.compile(r"[_^{}$\\]")


def _flatten(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(_CHAR_MAP)
    return _WS_RE.sub(" ", _NOTATION_RE.sub("", text))


def search(text: str, pages: dict, context: int = 80) -> list[tuple[Page, str]]:
    """Occurrences of text: (page, snippet) pairs. Case, spacing, dash styles and LaTeX
    notation (_ ^ { } $ \\) are ignored, so "d_model=512" finds "dmodel = 512"."""
    needle = re.sub(r"\s+", "", _flatten(text)).lower()
    if not needle:
        return []
    hits = []
    for n, page in pages.items():
        # Snippets show the page as it is (spacing collapsed); matching skips spaces and
        # notation, remembering where each kept character sat.
        flat = _WS_RE.sub(" ", unicodedata.normalize("NFKC", page).translate(_CHAR_MAP))
        index = [i for i, ch in enumerate(flat) if not ch.isspace() and not _NOTATION_RE.match(ch)]
        squeezed = "".join(flat[i] for i in index).lower()
        start = 0
        while (k := squeezed.find(needle, start)) != -1:
            i, j = index[k], index[k + len(needle) - 1] + 1
            a, b = max(0, i - context), min(len(flat), j + context)
            hits.append((n, ("…" if a else "") + flat[a:b] + ("…" if b < len(flat) else "")))
            start = k + len(needle)
    return hits


def quote_has_number(number: str, quote: str) -> bool:
    """Does number appear, whole, in quote? "28.4" is in "a BLEU of 28.4."; "4" is not
    in "40" or "4.5"; thousands separators must match."""
    return re.search(rf"(?<![\d.,]){re.escape(number)}(?![\d]|[.,]\d)", normalize(quote)) is not None
