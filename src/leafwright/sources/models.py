from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PaperIdentity:
    """What a reference points at: an arXiv id, a DOI, an OpenReview id, a URL..."""

    kind: str
    value: str
    fingerprint: str
    key: str
    normalized_url: str
    version: str | None = None
