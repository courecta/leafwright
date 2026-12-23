"""leafwright sync: driving the sync daemon (sync/), reading its state, review comments."""

import json
import os
import sys
import time

import pytest

from leafwright import LeafwrightError, api
from leafwright.check import run_checks
from leafwright.cli import main

# A stand-in for the sync daemon (leafwright-sync): records its arguments, answers `comments --json` with
# what $FAKE_COMMENTS holds, and writes a pid file on `start` like the real daemon.
FAKE = r'''
import json, os, sys
from pathlib import Path
log = Path(os.environ["FAKE_LOG"]); log.write_text(log.read_text() + " ".join(sys.argv[1:]) + "\n" if log.exists() else " ".join(sys.argv[1:]) + "\n")
cmd, paper = sys.argv[1], Path(sys.argv[2]) if len(sys.argv) > 2 else None
if cmd == "comments":
    print(Path(os.environ["FAKE_COMMENTS"]).read_text())
elif cmd == "start":
    (paper / ".leafwright-sync" / "daemon.pid").write_text(str(os.getppid()))
elif cmd == "stop":
    (paper / ".leafwright-sync" / "daemon.pid").unlink()
elif cmd == "fail":
    print("[2026-12-03T14:32:39Z] ERROR No stored session for x. Run 'leafwright-sync init' first.", file=sys.stderr); sys.exit(1)
elif cmd == "expired":
    print("[t] ERROR Session for x expired and was cleared. Run 'leafwright-sync login' to sign in again.", file=sys.stderr); sys.exit(1)
elif cmd == "die":
    (paper / ".leafwright-sync" / "daemon.log").write_text("[t] INFO Starting\n[t] ERROR Fatal: No stored credentials.\n")
    print("[t] ERROR Daemon failed to become ready (PID 1). Check the log.", file=sys.stderr); sys.exit(1)
'''


@pytest.fixture
def fake_daemon(tmp_path, monkeypatch):
    script = tmp_path / "daemon.py"
    script.write_text(FAKE)
    monkeypatch.setenv("LEAFWRIGHT_SYNC_CMD", f"{sys.executable} {script}")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "calls.log"))
    monkeypatch.setenv("FAKE_COMMENTS", str(tmp_path / "comments.json"))
    return tmp_path


def link(project, project_id="abc123"):
    state = project.paper_dir / ".leafwright-sync"
    state.mkdir(parents=True)
    (state / "config.json").write_text(json.dumps({"server": "https://www.overleaf.com", "project_id": project_id}))
    return state


def test_status_of_an_unlinked_project(project, monkeypatch):
    monkeypatch.delenv("LEAFWRIGHT_SYNC_CMD", raising=False)
    monkeypatch.setenv("PATH", "/nonexistent")
    r = api.sync_status(project)
    assert r["configured"] is False and r["running"] is False and r["files"] == [] and r["conflicts"] == []
    with pytest.raises(LeafwrightError, match="sync setup"):
        api.sync_start(project)
    with pytest.raises(LeafwrightError, match="Overleaf project id"):
        api.sync_setup(project)


def test_status_reads_the_daemon_files(project):
    state = link(project)
    (state / "daemon.pid").write_text(str(os.getpid()))  # a live process
    (state / "status.json").write_text(json.dumps({"docs": [{"name": "main.tex", "state": "synced", "version": 42}],
                                                   "updatedAt": time.time() * 1000 - 5000}))
    (state / "daemon.log").write_text("".join(f"line {i}\n" for i in range(30)))
    r = api.sync_status(project)
    assert r["configured"] and r["running"] and r["overleaf_project"] == "abc123"
    assert r["files"] == [{"file": "main.tex", "state": "synced", "version": 42}]
    assert 4 <= r["snapshot_age_s"] <= 7 and r["log"][-1] == "line 29" and len(r["log"]) == 10
    (state / "daemon.pid").write_text("999999999")  # stale
    assert api.sync_status(project)["running"] is False


def test_status_says_when_the_link_is_down(project, capsys):
    state = link(project)
    (state / "daemon.pid").write_text(str(os.getpid()))

    def snapshot(link_state, since):
        (state / "status.json").write_text(json.dumps({
            "connection": {"state": link_state, "since": since}, "updatedAt": time.time() * 1000,
            "docs": [{"name": "main.tex", "state": "offline", "version": 3}]}))
        r = api.sync_status(project)
        main(["--project", str(project.root), "sync", "status"])
        return r, capsys.readouterr().out

    r, out = snapshot("signed_out", 1766380918000)
    assert r["connection"] == "signed_out" and r["disconnected_since"] == "2025-12-22 05:21 UTC"
    assert "NOT SYNCING since 2025-12-22 05:21 UTC: the Overleaf sign-in expired. Run `leafwright sync login`" in out
    r, out = snapshot("reconnecting", 1766380918000)
    assert "disconnected from Overleaf, reconnecting" in out
    r, out = snapshot("connected", None)
    assert r["connection"] == "connected" and "NOT SYNCING" not in out
    (state / "daemon.pid").write_text("999999999")  # stopped: the last snapshot says nothing about now
    assert api.sync_status(project)["connection"] is None


def test_unmerged_overleaf_edits_fail_check(project):
    (project.paper_dir / "main.tex.remote").write_text("their version")
    (project.paper_dir / ".leafwright-sync").mkdir()
    (project.paper_dir / ".leafwright-sync" / "ignored.remote").write_text("internal")
    f = [x for x in run_checks(project) if x.rule == "sync-conflict"]
    assert len(f) == 1 and f[0].level == "error" and f[0].file == "paper/main.tex.remote"
    assert "delete main.tex.remote" in f[0].fix
    assert api.sync_status(project)["conflicts"] == ["paper/main.tex.remote"]
    (project.paper_dir / "intro.tex.unsynced").write_text("local edits to a file deleted on Overleaf")
    f = {x.file: x for x in run_checks(project) if x.rule == "sync-conflict"}
    assert "deleted on Overleaf" in f["paper/intro.tex.unsynced"].message
    assert "rename intro.tex.unsynced back to intro.tex" in f["paper/intro.tex.unsynced"].fix


def test_setup_start_stop_drive_the_daemon(project, fake_daemon):
    project.config.setdefault("overleaf", {})["project_id"] = "abc123"
    link(project)
    assert api.sync_start(project)["running"] is True
    assert api.sync_start(project)["running"] is True  # already running: not started twice
    assert api.sync_stop(project)["running"] is False
    calls = (fake_daemon / "calls.log").read_text().splitlines()
    paper = str(project.paper_dir)
    assert calls == [f"start {paper} --daemonize", f"stop {paper}"]


def test_login_signs_in_again_interactively(project, fake_daemon):
    link(project)
    assert api.sync_login(project)["configured"] is True
    assert (fake_daemon / "calls.log").read_text().splitlines() == ["login"]


def test_review_comments(project, fake_daemon):
    link(project)
    (project.paper_dir / "main.tex").write_text("\\section{Intro}\nWe train for 300 epochs.\n")
    (fake_daemon / "comments.json").write_text(json.dumps({"project_id": "abc123", "comments": [
        {"threadId": "t1", "path": "main.tex", "line": 2, "quote": "300 epochs", "resolved": False,
         "messages": [{"author": "Ada Lovelace", "content": "Cite the page?", "timestamp": 1}]}]}))
    (c,) = api.review_comments(project)
    assert c["file"] == "paper/main.tex" and c["line"] == 2 and c["local_line"] == "We train for 300 epochs."
    assert c["thread"] == "t1" and c["messages"][0]["author"] == "Ada Lovelace"
    assert "comments " + str(project.paper_dir) + " --json" in (fake_daemon / "calls.log").read_text()
    api.review_comments(project, include_resolved=True)
    assert (fake_daemon / "calls.log").read_text().splitlines()[-1].endswith("--json --resolved")


def test_daemon_errors_are_reported(project, fake_daemon, monkeypatch):
    from leafwright import sync

    link(project)
    with pytest.raises(LeafwrightError, match=r"^leafwright-sync fail failed: No stored session for x\. Run `leafwright sync setup`"):
        sync._run(["fail", str(project.paper_dir)], project)
    with pytest.raises(LeafwrightError, match=r"Run `leafwright sync login` to sign in again"):
        sync._run(["expired", str(project.paper_dir)], project)
    with pytest.raises(LeafwrightError, match=r"^leafwright-sync die failed: No stored credentials\.$"):
        sync._run(["die", str(project.paper_dir)], project)
    monkeypatch.setenv("LEAFWRIGHT_SYNC_CMD", "")
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setattr(sync, "REPO_CLI", project.root / "missing.js")
    with pytest.raises(LeafwrightError, match="Node 20"):
        api.review_comments(project)


def test_cli(project, fake_daemon, capsys):
    link(project)
    (project.paper_dir / ".leafwright-sync" / "status.json").write_text(json.dumps(
        {"docs": [{"name": "main.tex", "state": "synced", "version": 3}], "updatedAt": time.time() * 1000}))
    assert main(["--project", str(project.root), "sync", "status"]) == 0
    out = capsys.readouterr().out
    assert "Overleaf project abc123: daemon stopped" in out and "main.tex  [synced]  v3" in out
    (fake_daemon / "comments.json").write_text(json.dumps({"comments": []}))
    assert main(["--project", str(project.root), "sync", "comments"]) == 0
    assert "No open comments." in capsys.readouterr().out


def test_an_old_state_folder_is_moved(project):
    old = project.paper_dir / ".olsync"  # the name before the daemon joined leafwright
    old.mkdir()
    (old / "config.json").write_text(json.dumps({"project_id": "legacy1"}))
    r = api.sync_status(project)
    assert r["configured"] and r["overleaf_project"] == "legacy1"
    assert not old.exists() and (project.paper_dir / ".leafwright-sync" / "config.json").exists()
