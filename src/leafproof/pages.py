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


def extract_pages(pdf: Path) -> list[str]:
    """Text of each page. Uses PyMuPDF when installed, else pypdf."""
    try:
        import fitz  # PyMuPDF

        with fitz.open(pdf) as doc:
            return [page.get_text() for page in doc]
    except ImportError:
        pass

    import pypdf

    logging.getLogger("pypdf").setLevel(logging.ERROR)  # noisy about harmless quirks
    reader = pypdf.PdfReader(pdf)
    return [(page.extract_text() or "") for page in reader.pages]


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


def locate(quote: str, pages: dict[int, str]) -> list[tuple[int, float]]:
    """Every page with its score for quote, best first."""
    scored = [(n, quote_score(quote, text)) for n, text in pages.items()]
    return sorted(scored, key=lambda x: (-x[1], x[0]))


def search(text: str, pages: dict[int, str], context: int = 80) -> list[tuple[int, str]]:
    """Exact (normalized) occurrences of text: (page, snippet) pairs."""
    needle = _WS_RE.sub(" ", unicodedata.normalize("NFKC", text).translate(_CHAR_MAP)).strip().lower()
    if not needle:
        return []
    hits = []
    for n, page in pages.items():
        flat = _WS_RE.sub(" ", unicodedata.normalize("NFKC", page).translate(_CHAR_MAP))
        low = flat.lower()
        start = 0
        while (i := low.find(needle, start)) != -1:
            a, b = max(0, i - context), min(len(flat), i + len(needle) + context)
            hits.append((n, ("…" if a else "") + flat[a:b] + ("…" if b < len(flat) else "")))
            start = i + len(needle)
    return hits
