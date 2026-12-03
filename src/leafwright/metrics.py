"""log_metric: the one line an experiment needs. Standard library only, so it is
cheap to import from training code.

    from leafwright import log_metric
    log_metric("bleu_en_de", 29.13, fmt="{:.1f}")

Under `leafwright run`, values land in results/<run>/metrics.json. Outside it,
log_metric does nothing, so the script still runs on its own.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
from pathlib import Path

RUN_DIR_ENV = "LEAFWRIGHT_RUN_DIR"
METRICS_FILE = "metrics.json"
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_warned = False


def format_value(value, fmt: str | None = None) -> str:
    """How a value appears in the paper."""
    if fmt:
        return fmt.format(value)
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def log_metric(name: str, value, fmt: str | None = None) -> None:
    """Record a number the paper may cite. Repeated names overwrite."""
    global _warned
    if not _NAME_RE.match(name):
        raise ValueError(f"metric name {name!r} may use only letters, digits and _ . -")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"metric {name!r} is {value}; only finite numbers can go in a paper")
    run_dir = os.environ.get(RUN_DIR_ENV)
    if not run_dir:
        if not _warned:
            print("leafwright: not under `leafwright run`; metrics are not recorded", file=sys.stderr)
            _warned = True
        return
    path = Path(run_dir) / METRICS_FILE
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data[name] = {"value": value, "display": format_value(value, fmt)}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
