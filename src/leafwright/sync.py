"""`leafwright sync`: keeping paper/ in sync with Overleaf.

The syncing is done by the sync daemon in this repository's sync/ folder, a Node
program (`leafwright-sync`). Its state lives in paper/.leafwright-sync/ (config.json,
daemon.pid, daemon.log, status.json), which this module reads directly, so `status`
works without Node. Setup, start, stop and review comments run the daemon's command.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from . import LeafwrightError
from .fsutil import atomic_write
from .project import Project

STATE_DIR = ".leafwright-sync"
LEGACY_STATE_DIR = ".olsync"  # the folder's name before the daemon joined leafwright
CONFLICT_SUFFIX = ".remote"  # the daemon's sidecar when local and Overleaf edits overlap
UNSYNCED_SUFFIX = ".unsynced"  # local edits kept when Overleaf deleted their file
REPO_CLI = Path(__file__).resolve().parents[2] / "sync" / "dist" / "cli" / "index.js"


def daemon_command() -> list[str] | None:
    """The command that runs the sync daemon: $LEAFWRIGHT_SYNC_CMD, `leafwright-sync`
    on PATH, or the built copy in this repository's sync/ folder run with node."""
    if env := os.environ.get("LEAFWRIGHT_SYNC_CMD"):
        return env.split()
    if found := shutil.which("leafwright-sync"):
        return [found]
    node = shutil.which("node")
    if node and REPO_CLI.exists():
        return [node, str(REPO_CLI)]
    return None


def _require() -> list[str]:
    cmd = daemon_command()
    if cmd is None:
        raise LeafwrightError(
            "the sync daemon isn't installed. It needs Node 20+: in the leafwright repo, "
            "`cd sync && npm ci && npm run build && npm link`; or set LEAFWRIGHT_SYNC_CMD")
    return cmd


def state_dir(project: Project) -> Path:
    """paper/.leafwright-sync, moving an old paper/.olsync there first (as the daemon does)."""
    new, old = project.paper_dir / STATE_DIR, project.paper_dir / LEGACY_STATE_DIR
    if old.is_dir() and not new.exists():
        try:
            old.rename(new)
        except OSError:
            return old
    return new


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
    """What the sync daemon couldn't reconcile on its own: <file>.remote (Overleaf's version,
    when its edits overlapped local ones) and <file>.unsynced (local edits to a file
    someone deleted on Overleaf)."""
    paper = project.paper_dir
    if not paper.exists():
        return []
    return sorted(p for suffix in (CONFLICT_SUFFIX, UNSYNCED_SUFFIX) for p in paper.rglob(f"*{suffix}")
                  if not {STATE_DIR, LEGACY_STATE_DIR} & set(p.relative_to(paper).parts) and p.is_file())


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
    state = state_dir(project)
    out: dict = {"configured": (state / "config.json").exists(), "overleaf_project": overleaf_id(project),
                 "running": False, "pid": None, "connection": None, "disconnected_since": None, "files": [], "snapshot_age_s": None,
                 "conflicts": [project.rel(p) for p in conflicts(project)],
                 "installed": daemon_command() is not None, "log": []}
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
        link = snap.get("connection")
        if out["running"] and isinstance(link, dict):  # connected | reconnecting | signed_out
            out["connection"] = link.get("state")
            if link.get("since"):
                out["disconnected_since"] = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(link["since"] / 1000))
        if snap.get("updatedAt"):
            out["snapshot_age_s"] = round(time.time() - snap["updatedAt"] / 1000)
    except (OSError, json.JSONDecodeError, AttributeError):
        pass
    out["log"] = _tail(state / "daemon.log", log_lines)
    return out


def _run(args: list[str], project: Project, interactive: bool = False, timeout: int = 120) -> str:
    cmd = _require() + args
    if interactive:  # a sign-in may happen (browser, or a hidden prompt): let the user answer it
        code = subprocess.call(cmd, cwd=project.root)
        if code:
            raise LeafwrightError(f"`{' '.join(args[:1])}` failed (exit {code})")
        return ""
    try:
        p = subprocess.run(cmd, cwd=project.root, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise LeafwrightError(f"leafwright-sync {args[0]} timed out after {timeout}s") from None
    if p.returncode:
        msg = (p.stderr or p.stdout).strip().splitlines()
        why = _strip_stamp(msg[-1]) if msg else f"exit {p.returncode}"
        if "check the log" in why.lower():  # the daemon died at startup: its log says why
            fatal = [line for line in _tail(state_dir(project) / "daemon.log", 20)
                     if " ERROR " in line or "Fatal" in line]
            if fatal:
                why = _strip_stamp(fatal[-1])
        if "leafwright-sync init" in why:  # in a leafwright project, setup is the way in
            why = why.replace("Run 'leafwright-sync init' first.", "Run `leafwright sync setup` first.")
        why = why.replace("'leafwright-sync login'", "`leafwright sync login`")
        raise LeafwrightError(f"leafwright-sync {args[0]} failed: {why}")
    return p.stdout


def setup(project: Project, overleaf_project: str = "") -> dict:
    """Link paper/ to an Overleaf project (signs in through a browser the first time)."""
    pid = overleaf_project or overleaf_id(project)
    if not pid:
        raise LeafwrightError("no Overleaf project id: pass one, or set [overleaf] project_id in "
                              "leafwright.toml (it's the id in the project's URL)")
    project.paper_dir.mkdir(parents=True, exist_ok=True)
    _run(["init", str(project.paper_dir), pid], project, interactive=True)
    keep_bib_local(project)
    return status(project)


def keep_bib_local(project: Project) -> bool:
    """List the generated bibliography in paper/.overleafignore, so the daemon never
    creates it in Overleaf: the authors copy what they cite into the paper's own .bib.
    Returns whether the file changed."""
    ignore = project.paper_dir / ".overleafignore"
    name = project.bib_path.relative_to(project.paper_dir).as_posix()
    lines = ignore.read_text(encoding="utf-8").splitlines() if ignore.exists() else []
    if f"/{name}" in lines or name in lines:
        return False
    lines += ["", "# leafwright's generated bibliography stays local", f"/{name}"]
    atomic_write(ignore, "\n".join(lines).lstrip("\n") + "\n")
    return True


def login(project: Project) -> dict:
    """Sign in to Overleaf again, replacing the stored session (after it expired). On a
    machine without a browser, the user pastes the session cookie at a hidden prompt."""
    _run(["login"], project, interactive=True)
    return status(project)


def _configured(project: Project) -> None:
    if not (state_dir(project) / "config.json").exists():
        raise LeafwrightError("paper/ isn't linked to Overleaf yet: run `leafwright sync setup`")


def start(project: Project) -> dict:
    _configured(project)
    if not status(project)["running"]:
        _run(["start", str(project.paper_dir), "--daemonize"], project, timeout=660)  # a first sync downloads everything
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
        raise LeafwrightError(f"leafwright-sync comments returned something other than JSON: {e}") from None
    out = []
    for c in data.get("comments", []):
        local = project.paper_dir / c.get("path", "")
        out.append({"file": project.rel(local), "line": c.get("line"), "quote": c.get("quote", ""),
                    "local_line": _line(local, c.get("line") or 0), "resolved": c.get("resolved", False),
                    "thread": c.get("threadId"), "messages": c.get("messages", [])})
    return out
