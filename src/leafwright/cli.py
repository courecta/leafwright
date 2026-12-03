"""leafwright command line."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from . import LeafwrightError, __version__
from .arxiv import Http, arxiv_search, make_key
from .check import ERROR, run_checks, verify_quote
from .claims import Claim, Source, append_claim, load_claims
from .pages import QUOTE_THRESHOLD, search
from .project import find_project, init_project
from .refs import RefStore
from .runs import current_runs, execute, list_runs, write_results_tex

log = logging.getLogger("leafwright")


def _out(data, as_json: bool, text: str) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False) if as_json else text)


# -- commands -------------------------------------------------------------------


def cmd_init(args) -> int:
    project, created = init_project(Path(args.dir), overleaf=args.overleaf or "")
    for rel in created:
        print(f"created {rel}")
    if not created:
        print(f"{project.root} is already a leafwright project")
    return 0


def cmd_ref_add(args) -> int:
    store = RefStore(find_project(args.project))
    if args.key and len(args.refs) > 1:
        raise LeafwrightError("--key works with one source at a time")
    failed = 0
    for ref in args.refs:
        try:
            r = store.add(ref, key=args.key)
        except LeafwrightError as e:
            print(f"error  {ref}: {e}", file=sys.stderr)
            failed += 1
            continue
        pages = f", {r.pages} pages" if r.pages else ""
        print(f"{r.status:8} {r.key}  {r.pdf}{pages}")
        for note in r.notes:
            print(f"         note: {note}")
    return 1 if failed else 0


def cmd_ref_list(args) -> int:
    store = RefStore(find_project(args.project))
    rows = []
    for ref in store.refs():
        meta = store.meta(ref.key) or {}
        rows.append({
            "key": ref.key, "url": ref.url, "title": meta.get("title", ""),
            "year": meta.get("year", ""), "pdf": store.pdf_path(ref.key).exists(),
            "pages_txt": store.pages_path(ref.key).exists(),
        })
    lines = [f"{'ok ' if r['pdf'] else '-- '}{r['key']:32} {r['title'][:70]}" for r in rows]
    _out(rows, args.json, "\n".join(lines) if lines else "no sources yet; add one with `leafwright ref add`")
    return 0


def cmd_ref_remove(args) -> int:
    r = RefStore(find_project(args.project)).remove(args.ref, keep_files=args.keep_files)
    print(f"removed {r.key}")
    return 0


def cmd_ref_sync(args) -> int:
    results = RefStore(find_project(args.project)).sync(force=args.force)
    for r in results:
        print(f"{r.status:8} {r.key}")
        for note in r.notes:
            print(f"         note: {note}")
    print("refs.bib regenerated")
    return 1 if any(r.status == "error" for r in results) else 0


def cmd_ref_search(args) -> int:
    hits = arxiv_search(Http(), args.query, limit=args.limit)
    rows = [{"arxiv_id": m.arxiv_id, "key": make_key(m), "title": m.title, "year": m.year,
             "authors": m.authors[:5], "abstract": m.abstract[:400]} for m in hits]
    text = "\n".join(f"{r['arxiv_id']:12} {r['year']}  {r['title']}" for r in rows) or "no results"
    _out(rows, args.json, text)
    return 0


def cmd_ref_find(args) -> int:
    store = RefStore(find_project(args.project))
    keys = [args.key] if args.key else [r.key for r in store.refs()]
    rows = []
    for key in keys:
        if not store.pages_path(key).exists():
            continue
        for page, snippet in search(args.text, store.pages(key)):
            rows.append({"key": key, "page": page, "snippet": snippet})
            if len(rows) >= args.limit:
                break
        if len(rows) >= args.limit:
            break
    text = "\n".join(f"{r['key']} p.{r['page']}: {r['snippet']}" for r in rows) or "not found"
    _out(rows, args.json, text)
    return 0 if rows else 1


def cmd_ref_page(args) -> int:
    store = RefStore(find_project(args.project))
    pages = store.pages(args.key)
    if args.page not in pages:
        raise LeafwrightError(f"{args.key} has pages 1-{max(pages, default=0)}")
    pdf = store.project.rel(store.pdf_path(args.key))
    _out({"key": args.key, "page": args.page, "pdf": pdf, "text": pages[args.page]}, args.json,
         f"--- {args.key} page {args.page} of {len(pages)} ({pdf}) ---\n{pages[args.page]}")
    return 0


def cmd_claim_add(args) -> int:
    project = find_project(args.project)
    store = RefStore(project)
    if any(c.id == args.id for c in load_claims(project.claims_path)):
        raise LeafwrightError(f"claim `{args.id}` already exists in {project.rel(project.claims_path)}")
    if store.find(args.key) is None:
        raise LeafwrightError(f"`{args.key}` is not in refs/refs.txt; add it with `leafwright ref add`")
    v = verify_quote(store, args.key, args.page, args.quote)
    if not v.ok and not args.force:
        hint = "" if (v.problem or v.numbers_differ or v.best_score >= QUOTE_THRESHOLD) else \
            f". Copy it from `leafwright ref page {args.key} <n>`, or pass --force"
        raise LeafwrightError(v.explain(args.key, args.page) + hint)
    append_claim(project.claims_path, Claim(id=args.id, text=args.text or "",
                                            source=Source(args.key, args.page, args.quote)))
    print(f"added claim {args.id} ({args.key} p.{args.page}, match {v.score:.0%})")
    print(f"mark the sentence in the paper with:  % claim: {args.id}")
    return 0


def cmd_claim_list(args) -> int:
    claims = load_claims(find_project(args.project).claims_path)
    rows = [{"id": c.id, "text": c.text,
             **({"key": c.source.key, "page": c.source.page, "quote": c.source.quote} if c.source else {})}
            for c in claims]
    text = "\n".join(f"{r['id']:24} {r.get('key', '-')} p.{r.get('page', '-')}  {r['text'][:60]}" for r in rows)
    _out(rows, args.json, text or "no claims yet")
    return 0


def cmd_run(args) -> int:
    project = find_project(args.project)
    command = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    run = execute(project, command, name=args.name, echo=not args.quiet)
    path = write_results_tex(project)
    status = "ok" if run.exit_code == 0 else f"failed (exit {run.exit_code})"
    print(f"\nrun {run.id}: {status}, {len(run.metrics)} metric(s)", file=sys.stderr)
    if run.exit_code == 0 and not run.metrics:
        print("  no metrics logged: call leafwright.log_metric(name, value) in the script, "
              "or this run can't feed the paper", file=sys.stderr)
    for name in sorted(run.metrics):
        print(f"  \\result{{{run.name}}}{{{name}}} = {run.display(name)}", file=sys.stderr)
    print(f"  {project.rel(path)} updated", file=sys.stderr)
    return run.exit_code or 0


def cmd_results(args) -> int:
    project = find_project(args.project)
    path = write_results_tex(project)
    current = current_runs(project)
    if args.all:
        rows = [{"id": r.id, "name": r.name, "exit_code": r.exit_code, "metrics": len(r.metrics),
                 "current": getattr(current.get(r.name), "id", None) == r.id} for r in list_runs(project)]
        text = "\n".join(f"{'*' if r['current'] else ' '} {r['id']:40} exit={r['exit_code']} "
                         f"metrics={r['metrics']}" for r in rows)
    else:
        rows = [{"name": n, "run": r.id, "metrics": {m: r.display(m) for m in sorted(r.metrics)}}
                for n, r in sorted(current.items())]
        text = "\n".join(f"{r['name']} ({r['run']})\n" + "\n".join(
            f"    {m} = {v}" for m, v in r["metrics"].items()) for r in rows)
    _out(rows, args.json, (text or "no successful runs yet") + f"\n({project.rel(path)} regenerated)")
    return 0


def cmd_build(args) -> int:
    from .build import build

    project = find_project(args.project)
    r = build(project)
    data = {"ok": r.ok, "pdf": project.rel(r.pdf) if r.pdf else None, "pages": r.pages,
            "main_pages": r.main_pages, "page_limit": r.page_limit, "over_limit": r.over_limit,
            "warnings": r.warnings}
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        if not r.ok:
            print(r.log_tail)
            print("\nbuild FAILED")
        if r.pdf:
            limit = f" (limit {r.page_limit})" if r.page_limit else ""
            print(f"{data['pdf']}: {r.pages} pages, main text {r.main_pages}{limit}")
        for w in r.warnings:
            print(f"warning: {w}")
        if r.over_limit:
            print(f"OVER the page limit by {r.main_pages - r.page_limit} page(s)")
    return 0 if r.ok and not r.over_limit else 1


def cmd_check(args) -> int:
    findings = run_checks(find_project(args.project))
    errors = sum(f.level == ERROR for f in findings)
    warnings = len(findings) - errors
    if args.json:
        print(json.dumps({"ok": errors == 0, "errors": errors, "warnings": warnings,
                          "findings": [f.to_dict() for f in findings]}, indent=2, ensure_ascii=False))
    else:
        for f in findings:
            print(f.format())
        print(f"\n{'FAIL' if errors else 'ok'}: {errors} error(s), {warnings} warning(s)")
    return 1 if errors else 0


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
    sp = ref.add_parser("add", parents=[common], help="fetch a paper (arXiv id or URL)")
    sp.add_argument("refs", nargs="+")
    sp.add_argument("--key", help="BibTeX key to use instead of the generated one")
    sp.set_defaults(func=cmd_ref_add)
    sp = ref.add_parser("list", parents=[common], help="list sources")
    json_flag(sp)
    sp.set_defaults(func=cmd_ref_list)
    sp = ref.add_parser("remove", parents=[common], help="remove a source")
    sp.add_argument("ref")
    sp.add_argument("--keep-files", action="store_true")
    sp.set_defaults(func=cmd_ref_remove)
    sp = ref.add_parser("sync", parents=[common], help="fetch anything missing; rebuild page text and refs.bib")
    sp.add_argument("--force", action="store_true", help="re-download and re-extract everything")
    sp.set_defaults(func=cmd_ref_sync)
    sp = ref.add_parser("search", parents=[common], help="search arXiv")
    sp.add_argument("query")
    sp.add_argument("--limit", type=int, default=8)
    json_flag(sp)
    sp.set_defaults(func=cmd_ref_search)
    sp = ref.add_parser("find", parents=[common], help="find text in the sources; prints key and page")
    sp.add_argument("text")
    sp.add_argument("--key", help="search one source only")
    sp.add_argument("--limit", type=int, default=20)
    json_flag(sp)
    sp.set_defaults(func=cmd_ref_find)
    sp = ref.add_parser("page", parents=[common], help="print one page of a source's text")
    sp.add_argument("key")
    sp.add_argument("page", type=int)
    json_flag(sp)
    sp.set_defaults(func=cmd_ref_page)

    claim = sub.add_parser("claim", parents=[common], help="record claims and their evidence").add_subparsers(dest="claim_cmd", required=True)
    sp = claim.add_parser("add", parents=[common], help="add a claim; the quote is verified first")
    sp.add_argument("id")
    sp.add_argument("--key", required=True, help="source key")
    sp.add_argument("--page", type=int, required=True, help="PDF page, counting from 1")
    sp.add_argument("--quote", required=True, help="exact words from that page")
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
    sp.add_argument("cmd", nargs=argparse.REMAINDER)
    sp.set_defaults(func=cmd_run)

    sp = sub.add_parser("results", parents=[common], help="show current results; regenerate paper/results.tex")
    sp.add_argument("--all", action="store_true", help="list every run, not just the current ones")
    json_flag(sp)
    sp.set_defaults(func=cmd_results)

    sp = sub.add_parser("build", parents=[common], help="compile the paper; report pages against the limit")
    json_flag(sp)
    sp.set_defaults(func=cmd_build)

    sp = sub.add_parser("check", parents=[common], help="check the paper against its evidence")
    json_flag(sp)
    sp.set_defaults(func=cmd_check)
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
