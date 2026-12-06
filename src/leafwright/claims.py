"""notes/claims.yaml: each claim in the paper and its evidence."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import LeafwrightError
from .fsutil import atomic_write

_ID_RE = re.compile(r"^[A-Za-z0-9_.:/-]+$")


@dataclass
class Source:
    key: str
    page: int | str | None  # 7 for the paper, "S3" for its supplement; None for code
    quote: str
    file: str | None = None  # a file in the source's code (refs/code/<key>/), with line
    line: int | None = None

    @property
    def is_code(self) -> bool:
        return self.file is not None

    def where(self) -> str:
        return f"{self.key} {self.file}:{self.line}" if self.is_code else f"{self.key} p.{self.page}"


@dataclass
class Claim:
    id: str
    text: str = ""
    source: Source | None = None
    result: dict | None = None  # milestone 2: {run, metric}
    index: int = 0  # position in the file, for messages


def _parse_source(raw, where: str) -> Source:
    if not isinstance(raw, dict):
        raise LeafwrightError(f"{where}: `source` must be a mapping with key, page, quote")
    if "file" in raw:  # a claim about the source's code
        missing = [k for k in ("key", "file", "line", "quote") if raw.get(k) in (None, "")]
        if missing:
            raise LeafwrightError(f"{where}: a code source is missing {', '.join(missing)}")
        try:
            line = int(raw["line"])
        except (TypeError, ValueError):
            line = 0
        if line < 1:
            raise LeafwrightError(f"{where}: line must be a line number from 1, not {raw['line']!r}")
        return Source(key=str(raw["key"]), page=None, quote=str(raw["quote"]), file=str(raw["file"]), line=line)
    missing = [k for k in ("key", "page", "quote") if raw.get(k) in (None, "")]
    if missing:
        raise LeafwrightError(f"{where}: source is missing {', '.join(missing)}")
    from .pages import parse_page

    try:
        page = parse_page(raw["page"])
    except ValueError as e:
        raise LeafwrightError(f"{where}: {e}") from None
    return Source(key=str(raw["key"]), page=page, quote=str(raw["quote"]))


def load_claims(path: Path) -> list[Claim]:
    if not path.exists():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise LeafwrightError(f"{path}: invalid YAML: {e}") from e
    if data is None:
        return []
    if not isinstance(data, list):
        raise LeafwrightError(f"{path}: expected a list of claims")
    claims = []
    for i, item in enumerate(data, start=1):
        where = f"{path.name} entry {i}"
        if not isinstance(item, dict) or not item.get("id"):
            raise LeafwrightError(f"{where}: each claim needs an `id`")
        cid = str(item["id"])
        if not _ID_RE.match(cid):
            raise LeafwrightError(f"{where}: claim id {cid!r} may use only letters, digits and _ . : / -")
        source = _parse_source(item["source"], f"{where} ({cid})") if "source" in item else None
        claims.append(Claim(id=cid, text=str(item.get("text", "")), source=source,
                            result=item.get("result"), index=i))
    return claims


def append_claim(path: Path, claim: Claim) -> None:
    """Append one entry as text, so comments and formatting already there survive."""
    entry: dict = {"id": claim.id}
    if claim.text:
        entry["text"] = claim.text
    if claim.source and claim.source.is_code:
        entry["source"] = {"key": claim.source.key, "file": claim.source.file, "line": claim.source.line,
                           "quote": claim.source.quote}
    elif claim.source:
        entry["source"] = {"key": claim.source.key, "page": claim.source.page,
                           "quote": claim.source.quote}
    if claim.result:
        entry["result"] = dict(claim.result)
    block = yaml.safe_dump([entry], sort_keys=False, allow_unicode=True, width=100)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
    sep = "\n" if existing.strip() else ""
    atomic_write(path, existing + sep + block)
