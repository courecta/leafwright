"""leafwright: a paper, its sources and its results in one project, checked against each other."""

__version__ = "0.1.0"


class LeafwrightError(Exception):
    """A user-facing error: bad input, a missing file, a failed download."""


def log_metric(name: str, value, fmt: str | None = None) -> None:
    """Record a number for the paper; see leafwright.metrics."""
    from .metrics import log_metric as _log

    _log(name, value, fmt)
