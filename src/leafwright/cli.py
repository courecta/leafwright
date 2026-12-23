"""leafwright command line."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from . import LeafwrightError, __version__, api
from .project import find_project

log = logging.getLogger("leafwright")


def _out(data, as_json: bool, text: str) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False) if as_json else text)


def _project(args):
    return find_project(args.project)


# -- commands -------------------------------------------------------------------


def cmd_init(args) -> int:
    r = api.init(Path(args.dir), overleaf=args.overleaf or "")
    for rel in r["created"]:
        print(f"created {rel}")
    if not r["created"]:
        print(f"{r['root']} is already a leafwright project")
    return 0


def cmd_ref_add(args) -> int:
    project = _project(args)
    if args.key and len(args.refs) > 1:
        raise LeafwrightError("--key works with one source at a time")
    failed = 0
    for ref in args.refs:
        try:
            r = api.ref_add(project, ref, key=args.key, pdf=args.pdf, title=args.title,
                            authors=args.authors, year=args.year, venue=args.venue)
        except LeafwrightError as e:
            print(f"error  {ref}: {e}", file=sys.stderr)
            failed += 1
            continue
        pages = f", {r['pages']} pages" if r.get("pages") else ""
        supp = f" + supplement, {r['supp_pages']} pages" if r.get("supp_pages") else ""
        print(f"{r['status']:8} {r['key']}  {r.get('pdf', '')}{pages}{supp}")
        for note in r.get("notes", []):
            print(f"         note: {note}")
    return 1 if failed else 0


def cmd_ref_list(args) -> int:
    rows = api.ref_list(_project(args))
    lines = [f"{'ok ' if r['pdf'] else '-- '}{'S' if str(r.get('supplement') or '').endswith('.pdf') else ' '} "
             f"{r['key']:32} {r['title'][:60]}" + (f"  [{r['venue'][:30]}]" if r.get("venue") else "")
             + ("  WITHDRAWN" if r.get("withdrawn") else "") + ("  +code" if r.get("code") else "")
             + ("  BIB ONLY" if r.get("bib_only") else "")
             + (f"  (also {', '.join(r['aliases'])})" if r.get("aliases") else "") for r in rows]
    _out(rows, args.json, "\n".join(lines) if lines else "no sources yet; add one with `leafwright ref add`")
    return 0


def cmd_ref_import(args) -> int:
    def show(row) -> None:
        if args.json:
            return
        stored = f" -> {row.stored_as}" if row.stored_as and row.stored_as != row.key else ""
        via = f" (by {row.via})" if row.via else ""
        print(f"{row.status:9} {row.key}{stored}{via}  {row.title[:60]}", flush=True)
        for note in row.notes:
            print(f"          {note[:300]}", flush=True)

    r = api.ref_import(_project(args), args.bib or None, dry_run=args.dry_run, retry=not args.no_retry, progress=show)
    if args.json:
        print(json.dumps(r, indent=2, ensure_ascii=False))
        return 0
    for note in r["notes"]:
        print(f"note: {note}")
    summary = ", ".join(f"{n} {s}" for s, n in sorted(r["counts"].items()))
    print(f"\n{'would import' if r['dry_run'] else 'imported'} {', '.join(r['files'])}: {summary}")
    if r["counts"].get("bib-only"):
        print("bib-only entries can be cited but not quoted: add a PDF with `leafwright ref add <key> --pdf <file>`, "
              "or run the import again later to retry them")
    return 0


def cmd_ref_remove(args) -> int:
    r = api.ref_remove(_project(args), args.ref, keep_files=args.keep_files)
    print(f"removed {r['key']}")
    return 0


def cmd_ref_sync(args) -> int:
    results = api.ref_sync(_project(args), force=args.force, refresh=args.refresh)
    for r in results:
        print(f"{r['status']:8} {r['key']}")
        for note in r.get("notes", []):
            print(f"         note: {note}")
    print("agent.bib regenerated")
    return 1 if any(r["status"] == "error" for r in results) else 0


def cmd_ref_code(args) -> int:
    r = api.ref_code(_project(args), args.key, repo=args.repo, update=args.update,
                     candidates=args.candidates, max_mb=args.max_mb)
    if args.candidates:
        text = "\n".join(f"{c['score']:3}  {c['url']}  ({c['why'] or 'no clues'}; pages "
                         f"{', '.join(map(str, c['pages'])) or '-'})" for c in r["candidates"]) \
            or "the paper links to no repository"
    else:
        text = f"{r['status']:8} {r['key']}  {r['path']}  {r['repo']} @ {r['commit'][:12]}"
        text += "".join(f"\n         note: {n}" for n in r.get("notes", []))
    _out(r, args.json, text)
    return 0


def cmd_ref_search(args) -> int:
    rows = api.ref_search(args.query, limit=args.limit, source=args.source)
    text = "\n".join(f"{str(r['ref'])[:40]:40} {r['year']}  {r['title'][:70]}"
                     + (f"  [{r['venue'][:30]}]" if r.get("venue") else "") for r in rows) or "no results"
    _out(rows, args.json, text)
    return 0


def cmd_ref_find(args) -> int:
    rows = api.ref_find(_project(args), args.text, key=args.key, limit=args.limit, code=args.code)
    if args.code:
        text = "\n".join(f"{r['key']} {r['file']}:{r['line']}: {r['text']}" for r in rows) or "not found"
    else:
        text = "\n".join(f"{r['key']} p.{r['page']}: {r['snippet']}" for r in rows) or "not found"
    _out(rows, args.json, text)
    return 0 if rows else 1


def cmd_ref_page(args) -> int:
    project = _project(args)
    r = api.ref_page(project, args.key, args.page)
    if args.region:
        args.image = True
    if args.image:
        r["image"] = api.ref_page_image(project, args.key, args.page, region=args.region)
    text = f"--- {r['key']} page {r['page']} ({r['pdf']} p.{r['pdf_page']}; {r['pages']}) ---\n{r['text']}"
    if args.image:  # last, so it survives `| tail`
        text += f"\n--- page image: {r['image']} ---"
    _out(r, args.json, text)
    return 0


def cmd_claim_add(args) -> int:
    r = api.claim_add(_project(args), args.id, text=args.text or "", key=args.key, page=args.page,
                      quote=args.quote, run=args.run, metric=args.metric, force=args.force,
                      file=args.file, line=args.line)
    if "file" in r:
        print(f"added claim {r['id']} ({r['key']} {r['file']}:{r['line']} at {(r['commit'] or '')[:12]})")
        if r.get("permalink"):
            print(f"permalink:     {r['permalink']}")
    elif "key" in r:
        print(f"added claim {r['id']} ({r['key']} p.{r['page']}, match {r['match']:.0%})")
    else:
        print(f"added claim {r['id']} (run {r['run']}, {r['metric']} = {r['value']})")
    print(f"in the paper:  {r['latex']}")
    return 0


def cmd_claim_list(args) -> int:
    rows = api.claim_list(_project(args))

    def evidence(r):
        if "file" in r:
            return f"{r['key']} {r['file']}:{r['line']}"
        if "key" in r:
            return f"{r['key']} p.{r['page']}"
        res = r.get("result") or {}
        return f"run {res.get('run')} / {res.get('metric')}" if res else "-"

    text = "\n".join(f"{r['id']:24} {evidence(r):34} {r['text'][:50]}" for r in rows)
    _out(rows, args.json, text or "no claims yet")
    return 0


def cmd_run(args) -> int:
    command = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    r = api.run(_project(args), command, name=args.name, echo=not args.quiet, timeout=args.timeout)
    status = "ok" if r["exit_code"] == 0 else (
        "timed out" if r["timed_out"] else f"failed (exit {r['exit_code']})")
    print(f"\nrun {r['id']}: {status}, {len(r['metrics'])} metric(s)", file=sys.stderr)
    if r.get("note"):
        print(f"  {r['note']}", file=sys.stderr)
    for m, value in r["metrics"].items():
        print(f"  {r['latex'][m]} = {value}", file=sys.stderr)
    print(f"  {r['results_tex']} updated", file=sys.stderr)
    return r["exit_code"] if r["exit_code"] and r["exit_code"] > 0 else (1 if r["exit_code"] else 0)


def cmd_results(args) -> int:
    project = _project(args)
    rows = api.results(project, all_runs=args.all)
    if args.all:
        text = "\n".join(f"{'*' if r['current'] else ' '} {r['id']:40} exit={r['exit_code']} "
                         f"metrics={r['metrics']}" for r in rows)
    else:
        text = "\n".join(f"{r['name']} ({r['run']})\n" + "\n".join(
            f"    {m} = {v}" for m, v in r["metrics"].items()) for r in rows)
    _out(rows, args.json, (text or "no successful runs yet") + "\n(paper/results.tex regenerated)")
    return 0


def cmd_build(args) -> int:
    r = api.build(_project(args))
    if args.json:
        print(json.dumps(r, indent=2))
    else:
        if not r["ok"]:
            print(r.get("log_tail", ""))
            print("\nbuild FAILED")
        if r["pdf"]:
            limit = f" (limit {r['page_limit']})" if r["page_limit"] else ""
            print(f"{r['pdf']}: {r['pages']} pages, main text {r['main_pages']}{limit}")
        for w in r["warnings"]:
            print(f"warning: {w}")
        if r["over_limit"]:
            print(f"OVER the page limit by {r['main_pages'] - r['page_limit']} page(s)")
    return 0 if r["ok"] and not r["over_limit"] else 1


def _sync_text(r: dict) -> str:
    if not r["configured"]:
        head = "paper/ isn't linked to Overleaf (leafwright sync setup)"
    else:
        state = f"running (pid {r['pid']})" if r["running"] else "stopped (leafwright sync start)"
        head = f"Overleaf project {r['overleaf_project'] or '?'}: daemon {state}"
    lines = [head]
    since = f" since {r['disconnected_since']}" if r["disconnected_since"] else ""
    if r["connection"] == "signed_out":
        lines.append(f"NOT SYNCING{since}: the Overleaf sign-in expired. Run `leafwright sync login`; "
                     "syncing then resumes by itself")
    elif r["connection"] == "reconnecting":
        lines.append(f"NOT SYNCING{since}: disconnected from Overleaf, reconnecting")
    if not r["installed"]:
        lines.append("the sync daemon is not installed: cd sync && npm ci && npm run build && npm link")
    for f in r["files"]:
        lines.append(f"  {f['file']}  [{f['state']}]  v{f['version']}")
    if r["snapshot_age_s"] is not None:
        lines.append(f"  (as of {r['snapshot_age_s']}s ago)")
    for c in r["conflicts"]:
        lines.append(f"conflict: {c} holds Overleaf's version; merge it and delete it")
    if r["log"]:
        lines += ["recent log:"] + [f"  {line}" for line in r["log"]]
    return "\n".join(lines)


def cmd_sync(args) -> int:
    project = _project(args)
    action = args.sync_command
    if action == "comments":
        cs = api.review_comments(project, include_resolved=args.resolved)
        text = "\n".join(
            f"{c['file']}:{c['line']}{' (resolved)' if c['resolved'] else ''}  \"{c['quote']}\"\n"
            + "\n".join(f"    {m['author']}: {m['content']}" for m in c["messages"]) for c in cs) or "No open comments."
        _out(cs, args.json, text)
        return 0
    r = {"status": api.sync_status, "start": api.sync_start, "stop": api.sync_stop,
         "login": api.sync_login}.get(action)
    r = r(project) if r else api.sync_setup(project, args.overleaf or "")
    _out(r, args.json, _sync_text(r))
    return 0


def cmd_check(args) -> int:
    from .check import Finding

    if args.baseline:
        return _write_baseline(_project(args))
    r = api.check(_project(args), all=args.all)
    if args.json:
        print(json.dumps(r, indent=2, ensure_ascii=False))
    else:
        for f in r["findings"]:
            print(Finding(**f).format())
        if r["baselined"]:
            print(f"\n{r['baselined']} finding(s) were already in the paper when it was adopted "
                  "(notes/baseline.yaml); `leafwright check --all` lists them")
        print(f"\n{'ok' if r['ok'] else 'FAIL'}: {r['errors']} error(s), {r['warnings']} warning(s)")
    return 0 if r["ok"] else 1


def _write_baseline(project) -> int:
    """Only a person at a terminal may set findings aside: an agent's shell has no TTY."""
    import sys

    if not sys.stdin.isatty():
        print("error: `check --baseline` must be run by a person in a terminal: it hides the paper's "
              "current findings from check. Agents: never run it; fix the findings instead.", file=sys.stderr)
        return 2
    r = api.check(project, all=True)
    lines = [f for f in r["findings"] if f.get("line") and str(f.get("file", "")).endswith(".tex")]
    print(f"This records {len(lines)} finding(s) in the paper's LaTeX as already there: `check` will stop "
          "reporting them\n(`check --all` still lists them; editing a line makes its findings new).")
    if input("Type yes to record them: ").strip().lower() != "yes":
        print("nothing recorded")
        return 1
    out = api.check_baseline(project)
    print(f"recorded {out['recorded']} finding(s) in {out['file']}")
    return 0


def cmd_mcp(args) -> int:
    from .mcp_server import serve

    serve(args.project)
    return 0


# -- parser -----------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--project", default=argparse.SUPPRESS,
                        help="project folder (default: $LEAFWRIGHT_PROJECT, else search up from cwd)")
    common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS)

    p = argparse.ArgumentParser(prog="leafwright", parents=[common],
                                description="A paper, its sources and its results, checked against each other.")
    p.add_argument("--version", action="version", version=f"leafwright {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def json_flag(sp):
        sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("init", parents=[common], help="create the project layout")
    sp.add_argument("dir", nargs="?", default=".")
    sp.add_argument("--overleaf", help="Overleaf project id for later syncing")
    sp.set_defaults(func=cmd_init)

    ref = sub.add_parser("ref", parents=[common], help="manage sources in refs/").add_subparsers(dest="ref_cmd", required=True)
    sp = ref.add_parser("add", parents=[common],
                        help="fetch a paper: arXiv id/URL, DOI, OpenReview or proceedings URL, or exact title")
    sp.add_argument("refs", nargs="+")
    sp.add_argument("--key", help="BibTeX key to use instead of the generated one")
    sp.add_argument("--pdf", help="use this local PDF (a paper you have but can't download)")
    for flag, what in (("--title", "title"), ("--authors", "authors, separated by ';'"), ("--year", "year"),
                       ("--venue", "venue")):
        sp.add_argument(flag, help=f"with --pdf, for a paper no index has: its {what}")
    sp.set_defaults(func=cmd_ref_add)
    sp = ref.add_parser("list", parents=[common], help="list sources")
    json_flag(sp)
    sp.set_defaults(func=cmd_ref_list)
    sp = ref.add_parser("remove", parents=[common], help="remove a source")
    sp.add_argument("ref")
    sp.add_argument("--keep-files", action="store_true")
    sp.set_defaults(func=cmd_ref_remove)
    sp = ref.add_parser("import", parents=[common],
                        help="import the authors' .bib (default: the ones the main paper uses) under their keys")
    sp.add_argument("bib", nargs="*", help=".bib files (paths from the project or from paper/)")
    sp.add_argument("--dry-run", action="store_true", help="look the entries up, but change nothing")
    sp.add_argument("--no-retry", action="store_true", help="don't look up bib-only entries again")
    json_flag(sp)
    sp.set_defaults(func=cmd_ref_import)
    sp = ref.add_parser("sync", parents=[common], help="fetch anything missing; rebuild page text and agent.bib")
    sp.add_argument("--force", action="store_true", help="re-download and re-extract everything")
    sp.add_argument("--refresh", action="store_true",
                    help="look every paper up again (venue, supplement), keeping its PDF")
    sp.set_defaults(func=cmd_ref_sync)
    sp = ref.add_parser("code", parents=[common],
                        help="clone a source's own code into refs/code/<key>/, pinned to a commit")
    sp.add_argument("key")
    sp.add_argument("--repo", help="the repository to use, instead of the one found in the paper")
    sp.add_argument("--candidates", action="store_true",
                    help="only list the repositories the paper links to, and why each scored as it did")
    sp.add_argument("--update", action="store_true", help="move the pin to the repository's latest commit")
    sp.add_argument("--max-mb", type=float, help=f"size limit for the repository (default 500)")
    json_flag(sp)
    sp.set_defaults(func=cmd_ref_code)
    sp = ref.add_parser("search", parents=[common], help="search for papers (OpenAlex by default)")
    sp.add_argument("query")
    sp.add_argument("--limit", type=int, default=8)
    sp.add_argument("--source", default="openalex", choices=["openalex", "arxiv", "semanticscholar"])
    json_flag(sp)
    sp.set_defaults(func=cmd_ref_search)
    sp = ref.add_parser("find", parents=[common], help="find text in the sources; prints key and page")
    sp.add_argument("text")
    sp.add_argument("--code", action="store_true", help="search the sources' code (ref code) instead; "
                    "prints key, file and line")
    sp.add_argument("--key", help="search one source only")
    sp.add_argument("--limit", type=int, default=20)
    json_flag(sp)
    sp.set_defaults(func=cmd_ref_find)
    sp = ref.add_parser("page", parents=[common], help="print one page of a source's text")
    sp.add_argument("key")
    sp.add_argument("page", help="page number, or S3 for page 3 of the supplementary material")
    sp.add_argument("--image", action="store_true",
                    help="also save the page as a PNG (for figures and tables) and print its path")
    sp.add_argument("--region", help="zoom into part of the page (saved as a PNG): top, bottom, middle, left, "
                    "right, top-left, top-right, bottom-left, bottom-right, or x0,y0,x1,y1 as fractions "
                    "of the page (0,0 = top left)")
    json_flag(sp)
    sp.set_defaults(func=cmd_ref_page)

    claim = sub.add_parser("claim", parents=[common], help="record claims and their evidence").add_subparsers(dest="claim_cmd", required=True)
    sp = claim.add_parser("add", parents=[common], help="add a claim; the quote is verified first")
    sp.add_argument("id")
    sp.add_argument("--key", help="source key (a claim about a paper)")
    sp.add_argument("--page", help="PDF page counting from 1, or S3 for the supplement's page 3")
    sp.add_argument("--quote", help="exact words from that page (or that line of code)")
    sp.add_argument("--file", help="a file in the source's code, refs/code/<key>/ (a claim about its code)")
    sp.add_argument("--line", type=int, help="the line in --file where the quote starts")
    sp.add_argument("--run", help="run name (a claim about our results)")
    sp.add_argument("--metric", help="metric logged by that run")
    sp.add_argument("--text", help="the claim as stated in the paper")
    sp.add_argument("--force", action="store_true", help="record it even if the quote isn't found")
    sp.set_defaults(func=cmd_claim_add)
    sp = claim.add_parser("list", parents=[common], help="list claims")
    json_flag(sp)
    sp.set_defaults(func=cmd_claim_list)

    sp = sub.add_parser("run", parents=[common], help="run an experiment and record it in results/",
                        usage="leafwright run [--name NAME] -- <command> [args...]")
    sp.add_argument("--name", help="run name the paper cites, e.g. base (default: script name)")
    sp.add_argument("-q", "--quiet", action="store_true", help="don't echo the command's output")
    sp.add_argument("--timeout", type=float, help="kill the command after this many seconds")
    sp.add_argument("cmd", nargs=argparse.REMAINDER)
    sp.set_defaults(func=cmd_run)

    sp = sub.add_parser("results", parents=[common], help="show current results; regenerate paper/results.tex")
    sp.add_argument("--all", action="store_true", help="list every run, not just the current ones")
    json_flag(sp)
    sp.set_defaults(func=cmd_results)

    sync = sub.add_parser("sync", help="keep paper/ in sync with Overleaf").add_subparsers(
        dest="sync_command", required=True)
    sp = sync.add_parser("setup", parents=[common], help="link paper/ to an Overleaf project (signs in once)")
    sp.add_argument("--overleaf", help="Overleaf project id (default: [overleaf] project_id in leafwright.toml)")
    json_flag(sp)
    sp.set_defaults(func=cmd_sync)
    for name, help_text in (("login", "sign in to Overleaf again (no browser here: paste the session cookie)"),
                            ("start", "start the sync daemon in the background"), ("stop", "stop the sync daemon"),
                            ("status", "daemon, per-file sync state, conflicts, recent log")):
        sp = sync.add_parser(name, parents=[common], help=help_text)
        json_flag(sp)
        sp.set_defaults(func=cmd_sync)
    sp = sync.add_parser("comments", parents=[common], help="review comments from Overleaf: file, line, thread")
    sp.add_argument("--resolved", action="store_true", help="include resolved threads")
    json_flag(sp)
    sp.set_defaults(func=cmd_sync)

    sp = sub.add_parser("build", parents=[common], help="compile the paper; report pages against the limit")
    json_flag(sp)
    sp.set_defaults(func=cmd_build)

    sp = sub.add_parser("check", parents=[common], help="check the paper against its evidence")
    sp.add_argument("--all", action="store_true", help="also list findings recorded in notes/baseline.yaml")
    sp.add_argument("--baseline", action="store_true",
                    help="record the paper's current findings as already there (people only, in a terminal)")
    json_flag(sp)
    sp.set_defaults(func=cmd_check)

    sp = sub.add_parser("mcp", parents=[common], help="serve the tools to an agent over MCP (stdio)")
    sp.set_defaults(func=cmd_mcp)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.project = getattr(args, "project", None)
    logging.basicConfig(level=logging.INFO if getattr(args, "verbose", False) else logging.WARNING,
                        format="%(message)s", stream=sys.stderr)
    try:
        return args.func(args)
    except LeafwrightError as e:
        print(f"leafwright: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
