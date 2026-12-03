from __future__ import annotations

import hashlib
import re


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def safe_slug(value: str, max_length: int = 80) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", value.strip().lower())
    cleaned = re.sub(r"-+", "-", cleaned)
    cleaned = cleaned.strip("-") or "paper"
    if max_length and len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip("-.")
    return cleaned or "paper"
