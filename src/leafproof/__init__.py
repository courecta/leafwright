"""leafproof: a paper, its sources and its results in one project, checked against each other."""

__version__ = "0.1.0"


class LeafproofError(Exception):
    """A user-facing error: bad input, a missing file, a failed download."""
