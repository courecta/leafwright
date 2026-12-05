"""BibTeX entries and citation keys from a source's metadata (refs/<key>.meta.json).

A paper with a known published version is cited there (@inproceedings / @article with
its venue); otherwise as an arXiv preprint (@misc with eprint). The eprint fields stay
either way, so readers can find the free copy.
"""

from __future__ import annotations

import re

_STOPWORDS = {
    "a", "an", "the", "on", "of", "for", "to", "in", "and", "with", "is", "are", "via",
    "from", "by", "at", "towards", "toward", "how", "what", "why", "when", "do", "does",
    "can", "we",
}
_PROCEEDINGS_KINDS = {"neurips", "pmlr", "acl", "cvf", "openreview"}


def safe_key(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9._-]+", "-", value.strip())
    value = re.sub(r"-+", "-", value)
    return value.strip("-") or "paper"


def make_key(title: str, authors: list[str], year) -> str:
    """BibTeX-style key: <first author surname><year><first title word>."""
    import unicodedata

    def ascii(s: str) -> str:  # "José Óptimal" -> "Jose Optimal"
        return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()

    first = ascii(authors[0]).strip() if authors else ""
    # "Brown, Tom" (as proceedings pages write it) or "Tom Brown".
    surname = first.split(",")[0] if "," in first else (first.split()[-1] if first.split() else "anon")
    words = re.findall(r"[A-Za-z0-9]+", ascii(title or ""))
    word = next((w for w in words if w.lower() not in _STOPWORDS), "paper")
    surname = re.sub(r"[^a-z]", "", surname.lower()) or "anon"
    return safe_key(f"{surname}{year or ''}{word.lower()}")


def entry_type(meta: dict) -> str:
    """inproceedings, article or misc, from what the sources said the paper is."""
    kind = meta.get("source")
    t = (meta.get("type") or "").lower()
    if not meta.get("venue"):
        return "misc"
    if kind in _PROCEEDINGS_KINDS or t in {"conference-paper", "proceedings-article"} or meta.get("venue_type") == "conference":
        return "inproceedings"
    if kind == "jmlr" or t in {"article", "journal-article"} or meta.get("venue_type") == "journal":
        return "article"
    return "misc"


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def bibtex(key: str, meta: dict) -> str:
    etype = entry_type(meta)
    fields: list[tuple[str, str]] = [
        ("title", "{" + _escape(meta.get("title") or "") + "}"),
        ("author", " and ".join(_escape(a) for a in meta.get("authors") or [])),
    ]
    venue = _escape(meta.get("venue") or "")
    if etype == "inproceedings":
        fields.append(("booktitle", venue))
    elif etype == "article":
        fields.append(("journal", venue))
    fields.append(("year", str(meta.get("venue_year") or meta.get("year") or "")))
    if meta.get("doi"):
        fields.append(("doi", meta["doi"]))
    if meta.get("arxiv_id"):
        fields += [("eprint", meta["arxiv_id"]), ("archivePrefix", "arXiv"),
                   ("primaryClass", meta.get("primary_category") or "")]
    fields.append(("url", meta.get("venue_url") or meta.get("url") or ""))
    if etype == "misc" and meta.get("source") == "local" and venue:
        fields.append(("howpublished", venue))
    if etype == "misc" and meta.get("journal_ref"):
        fields.append(("note", _escape(meta["journal_ref"])))
    body = ",\n".join(f"  {name} = {{{value}}}" for name, value in fields if value)
    return f"@{etype}{{{key},\n{body}\n}}\n"
