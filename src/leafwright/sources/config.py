"""Settings for talking to scholarly APIs politely. All optional, from the environment.

LEAFWRIGHT_MAILTO      contact address for Crossref/OpenAlex "polite pools" (or OPENALEX_MAILTO)
LEAFWRIGHT_S2_API_KEY  Semantic Scholar API key (or S2_API_KEY)
LEAFWRIGHT_RPS         default requests per second per host (2)
LEAFWRIGHT_USER_AGENT  override the User-Agent
LEAFWRIGHT_ALLOW_PRIVATE_URLS  allow fetching from private/loopback addresses (off)
"""

from __future__ import annotations

import os

from .. import __version__

DEFAULT_RPS = 2.0
HOST_RPS: dict[str, float] = {
    "export.arxiv.org": 1.0 / 3.0,
    "arxiv.org": 1.0,
    "api.semanticscholar.org": 1.0,
    "api.openalex.org": 5.0,
    "api.unpaywall.org": 5.0,
    "www.ncbi.nlm.nih.gov": 2.0,
    "eutils.ncbi.nlm.nih.gov": 2.0,
}


def _env(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


def get_mailto() -> str | None:
    return _env("LEAFWRIGHT_MAILTO", "OPENALEX_MAILTO")


def get_s2_api_key() -> str | None:
    return _env("LEAFWRIGHT_S2_API_KEY", "S2_API_KEY")


def get_user_agent() -> str:
    explicit = _env("LEAFWRIGHT_USER_AGENT")
    if explicit:
        return explicit
    parts = [f"leafwright/{__version__}", "(+https://github.com/courecta/leafwright)"]
    mailto = get_mailto()
    parts.append(f"mailto:{mailto}" if mailto else "mailto:unconfigured (set LEAFWRIGHT_MAILTO)")
    return " ".join(parts)


def get_default_rps() -> float:
    raw = _env("LEAFWRIGHT_RPS")
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return DEFAULT_RPS


def get_host_rps(host: str) -> float:
    base = get_default_rps()
    for suffix, rate in HOST_RPS.items():
        if host == suffix or host.endswith("." + suffix):
            # `if base` would treat a deliberate 0 rps as unset.
            return min(base, rate) if base is not None else rate
    return base


def allow_private_urls() -> bool:
    return (_env("LEAFWRIGHT_ALLOW_PRIVATE_URLS") or "").lower() in {"1", "true", "yes", "on"}
