"""`leafwright sync`: keeping paper/ in sync with Overleaf through wireleaf (olsyncd).

leafwright only drives the daemon; wireleaf does the syncing. Its state lives in
paper/.olsync/ (config.json, daemon.pid, daemon.log, status.json), which this module
reads directly, so `status` works without Node. Starting, stopping and fetching review
comments run the `olsyncd` command.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from . import LeafwrightError
from .project import Project

STATE_DIR = ".olsync"
CONFLICT_SUFFIX = ".remote"  # wireleaf's sidecar when local and Overleaf edits overlap
UNSYNCED_SUFFIX = ".unsynced"  # local edits kept when Overleaf deleted their file
REPO_CLI = Path(__file__).resolve().parents[2] / "wireleaf" / "dist" / "cli" / "index.js"


def olsyncd() -> list[str] | None:
    """The command that runs wireleaf: $LEAFWRIGHT_OLSYNCD, `olsyncd` on PATH, or the
    built copy in this repository's wireleaf/ run with node."""
    if env := os.environ.get("LEAFWRIGHT_OLSYNCD"):
        return env.split()
    if found := shutil.which("olsyncd"):
        return [found]
    node = shutil.which("node")
    if node and REPO_CLI.exists():
        return [node, str(REPO_CLI)]
    return None


def _require() -> list[str]:
    cmd = olsyncd()
    if cmd is None:
        raise LeafwrightError(
            "wireleaf (olsyncd) isn't installed. It needs Node 20+: in the leafwright repo, "
            "`cd wireleaf && npm ci && npm run build && npm link`; or set LEAFWRIGHT_OLSYNCD")
    return cmd


def overleaf_id(project: Project) -> str:
    return str(project.config.get("overleaf", {}).get("project_id") or "").strip()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def conflicts(project: Project) -> list[Path]:
    """What wireleaf couldn't reconcile on its own: <file>.remote (Overleaf's version,
    when its edits overlapped local ones) and <file>.unsynced (local edits to a file
    someone deleted on Overleaf)."""
    paper = project.paper_dir
    if not paper.exists():
        return []
    return sorted(p for suffix in (CONFLICT_SUFFIX, UNSYNCED_SUFFIX) for p in paper.rglob(f"*{suffix}")
                  if STATE_DIR not in p.relative_to(paper).parts and p.is_file())


def _tail(path: Path, n: int) -> list[str]:
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 64 * 1024))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return lines[-n:]


def _strip_stamp(line: str) -> str:
    """'[2026-12-03T14:32:39Z] ERROR Fatal: x' -> 'x'."""
    import re

    return re.sub(r"^\[[^\]]*\]\s*(?:ERROR|WARN|INFO)\s*(?:Fatal:\s*)?", "", line.strip())


def status(project: Project, log_lines: int = 10) -> dict:
    """Is paper/ linked to Overleaf, is the daemon running, how is each file doing."""
    state = project.paper_dir / STATE_DIR
    out: dict = {"configured": (state / "config.json").exists(), "overleaf_project": overleaf_id(project),
                 "running": False, "pid": None, "files": [], "snapshot_age_s": None,
                 "conflicts": [project.rel(p) for p in conflicts(project)],
                 "olsyncd": olsyncd() is not None, "log": []}
    if out["configured"]:
        try:
            cfg = json.loads((state / "config.json").read_text())
            out["overleaf_project"] = cfg.get("project_id") or out["overleaf_project"]
        except (OSError, json.JSONDecodeError):
            pass
    try:
        pid = int((state / "daemon.pid").read_text().strip())
        out["pid"], out["running"] = pid, _alive(pid)
    except (OSError, ValueError):
        pass
    try:
        snap = json.loads((state / "status.json").read_text())
        out["files"] = [{"file": d.get("name"), "state": d.get("state"), "version": d.get("version")}
                        for d in snap.get("docs", [])]
        if snap.get("updatedAt"):
            out["snapshot_age_s"] = round(time.time() - snap["updatedAt"] / 1000)
    except (OSError, json.JSONDecodeError, AttributeError):
        pass
    out["log"] = _tail(state / "daemon.log", log_lines)
    return out


def _run(args: list[str], project: Project, interactive: bool = False, timeout: int = 120) -> str:
    cmd = _require() + args
    if interactive:  # a browser login may happen: let the user see and answer it
        code = subprocess.call(cmd, cwd=project.root)
        if code:
            raise LeafwrightError(f"`{' '.join(args[:1])}` failed (exit {code})")
        return ""
    try:
        p = subprocess.run(cmd, cwd=project.root, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise LeafwrightError(f"olsyncd {args[0]} timed out after {timeout}s") from None
    if p.returncode:
        msg = (p.stderr or p.stdout).strip().splitlines()
        why = _strip_stamp(msg[-1]) if msg else f"exit {p.returncode}"
        if "check the log" in why.lower():  # the daemon died at startup: its log says why
            fatal = [line for line in _tail(project.paper_dir / STATE_DIR / "daemon.log", 20)
                     if " ERROR " in line or "Fatal" in line]
            if fatal:
                why = _strip_stamp(fatal[-1])
        if "olsyncd init" in why:  # in a leafwright project, setup is the way in
            why = why.replace("Run 'olsyncd init' first.", "Run `leafwright sync setup` first.")
        raise LeafwrightError(f"olsyncd {args[0]} failed: {why}")
    return p.stdout


def setup(project: Project, overleaf_project: str = "") -> dict:
    """Link paper/ to an Overleaf project (signs in through a browser the first time)."""
    pid = overleaf_project or overleaf_id(project)
    if not pid:
        raise LeafwrightError("no Overleaf project id: pass one, or set [overleaf] project_id in "
                              "leafwright.toml (it's the id in the project's URL)")
    project.paper_dir.mkdir(parents=True, exist_ok=True)
    _run(["init", str(project.paper_dir), pid], project, interactive=True)
    return status(project)


def _configured(project: Project) -> None:
    if not (project.paper_dir / STATE_DIR / "config.json").exists():
        raise LeafwrightError("paper/ isn't linked to Overleaf yet: run `leafwright sync setup`")


def start(project: Project) -> dict:
    _configured(project)
    if not status(project)["running"]:
        _run(["start", str(project.paper_dir), "--daemonize"], project, timeout=180)
    return status(project)


def stop(project: Project) -> dict:
    _configured(project)
    if status(project)["running"]:
        _run(["stop", str(project.paper_dir)], project)
    return status(project)


def _line(path: Path, n: int) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return lines[n - 1].strip() if 0 < n <= len(lines) else ""


def comments(project: Project, include_resolved: bool = False) -> list[dict]:
    """Review comments from Overleaf: the file and line (paths relative to the project),
    the commented text, that line as it reads locally, and the thread."""
    _configured(project)
    args = ["comments", str(project.paper_dir), "--json"] + (["--resolved"] if include_resolved else [])
    try:
        data = json.loads(_run(args, project, timeout=180))
    except json.JSONDecodeError as e:
        raise LeafwrightError(f"olsyncd comments returned something other than JSON: {e}") from None
    out = []
    for c in data.get("comments", []):
        local = project.paper_dir / c.get("path", "")
        out.append({"file": project.rel(local), "line": c.get("line"), "quote": c.get("quote", ""),
                    "local_line": _line(local, c.get("line") or 0), "resolved": c.get("resolved", False),
                    "thread": c.get("threadId"), "messages": c.get("messages", [])})
    return out
