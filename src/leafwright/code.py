"""refs/code/: a source paper's own code, cloned read-only and pinned to a commit.

refs/code.txt records key, repo URL and commit; the clones themselves are derived (and
kept out of git), so `ref sync` can bring back exactly the code the claims point at.
Nothing in a clone is ever run.
"""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import LeafwrightError
from .fsutil import atomic_write
from .project import Project

CODE_TXT = "code.txt"
DEFAULT_MAX_MB = 500
LARGE_FILE_MB = 1  # bigger files (datasets, weights) are left out of clones
SKIPPED_NAME = "leafwright-skipped.txt"  # in the clone's .git: what was left out
GIT_TIMEOUT = 600

_HOSTS = r"(?:github\.com|gitlab\.com|codeberg\.org|bitbucket\.org)"
_REPO_RE = re.compile(rf"(?:https?://)?(?:www\.)?({_HOSTS})/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", re.IGNORECASE)
# Paths on these hosts that are not owner/repo.
_NOT_OWNERS = {"features", "settings", "orgs", "topics", "about", "pricing", "marketplace", "sponsors",
               "login", "join", "explore", "collections", "site", "apps", "users"}
_STRONG = re.compile(r"\b(?:our|the|official|source)\s+(?:code|implementation|codebase|repository)|"
                     r"\bcode\s+(?:and\s+\w+\s+)?(?:is|are|will\s+be|has\s+been|can\s+be)\s+"
                     r"(?:made\s+)?(?:publicly\s+|openly\s+|freely\s+)?(?:available|released|found|accessed)|"
                     r"\bavailable\s+(?:at|on|from)\b|\bwe\s+(?:release|open[- ]source|publish|provide)\b|"
                     r"\breproduc", re.IGNORECASE)
_WEAK = re.compile(r"\b(?:code|implementation|repository|open[- ]source)\b", re.IGNORECASE)
_REFS_HEADING = re.compile(r"^\s*(?:references|bibliography)\s*$", re.IGNORECASE | re.MULTILINE)
_APPENDIX_HEADING = re.compile(r"^\s*(?:appendix|appendices|supplementary material)\b", re.IGNORECASE | re.MULTILINE)
# A citation in the bibliography, not the paper pointing at its own code.
_BIBLIOGRAPHIC = re.compile(r"et al\.|\bIn\s+Proceedings|\bProceedings of\b|arXiv preprint|\b(?:19|20)\d\d[a-z]?\.\s*(?:URL\b|https?:)|"
                            r"\bURL\s+https?:|\bvol\.|\bpp\.", re.IGNORECASE)
_COMMON = {"the", "and", "for", "with", "from", "via", "using", "towards", "toward", "into", "learning",
           "model", "models", "network", "networks", "deep", "neural", "data", "time", "series", "code",
           "official", "implementation", "pytorch", "paper", "repo", "src", "main"}


@dataclass
class Candidate:
    url: str
    score: int = 0
    reasons: list[str] = field(default_factory=list)
    pages: set = field(default_factory=set)

    def to_dict(self) -> dict:
        return {"url": self.url, "score": self.score, "why": "; ".join(self.reasons),
                "pages": sorted(self.pages)}


def normalize_repo(url: str) -> str | None:
    """https://github.com/owner/repo, from any link into a repo (tree/, .git, trailing dot)."""
    m = _REPO_RE.search(url)
    if not m:
        return None
    host, owner, repo = m.group(1).lower(), m.group(2), m.group(3)
    repo = re.sub(r"(?:\.git)?[.,;:)]*$", "", repo)
    if owner.lower() in _NOT_OWNERS or not repo or repo.startswith("."):
        return None
    return f"https://{host}/{owner}/{repo}"


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if len(t) >= 3 and t not in _COMMON}


def _pdf_mentions(pdf: Path) -> list[tuple[str, int, str, bool]]:
    """(repo url, page, nearby text, in the references) for every repo link in the PDF:
    clickable links and URLs printed in the text."""
    import pymupdf

    out = []
    in_refs = False
    with pymupdf.open(pdf) as doc:
        for n, page in enumerate(doc, start=1):
            text = page.get_text()
            # Where the references start and end on this page, as character offsets.
            refs_from = len(text) + 1
            m = _REFS_HEADING.search(text)
            if m:
                refs_from = m.start()
            a = _APPENDIX_HEADING.search(text)
            refs_to = a.start() if a and a.start() > (0 if in_refs else refs_from) else len(text) + 1

            def in_references(pos: int) -> bool:
                return (in_refs and pos < refs_to) or refs_from <= pos < refs_to

            # URLs broken over lines ("github.com/owner/\nrepo") are joined first.
            joined = re.sub(rf"({_HOSTS}/\S*?[/-])\n(\S)", r"\1\2", text, flags=re.IGNORECASE)
            for m in _REPO_RE.finditer(joined):
                url = normalize_repo(m.group(0))
                if url:
                    ctx = joined[max(0, m.start() - 160): m.end() + 80]
                    out.append((url, n, ctx, in_references(min(m.start(), len(text)))))
            for link in page.get_links():
                url = normalize_repo(link.get("uri") or "")
                if url:
                    r = link["from"]
                    box = pymupdf.Rect(0, r.y0 - 30, page.rect.width, r.y1 + 12)
                    ctx = page.get_textbox(box)
                    pos = text.find(ctx.strip()[:40]) if ctx.strip() else -1
                    out.append((url, n, ctx, in_references(pos) if pos >= 0 else in_refs))
            if refs_from <= len(text) and refs_to > len(text):
                in_refs = True
            elif refs_to <= len(text):
                in_refs = False
    return out


def _names(title: str) -> set[str]:
    """What a repo would be named after: the system name before a colon ("AnoMamba:"),
    and coined words (TranAD, MemStream, KAN-AD). Not generic title words."""
    names = set()
    head = title.split(":", 1)[0] if ":" in title else ""
    if head and len(head.split()) <= 3:
        names.add(re.sub(r"[^a-z0-9]", "", head.lower()))
    for w in re.findall(r"[A-Za-z][A-Za-z0-9-]*", title):
        if sum(ch.isupper() for ch in w) >= 2 or (any(ch.isdigit() for ch in w) and w[0].isupper()):
            names.add(re.sub(r"[^a-z0-9]", "", w.lower()))
    return {n for n in names if len(n) >= 3 and n not in _COMMON}


def find_candidates(pdf: Path | None, meta: dict, hf_repo: str | None = None) -> list[Candidate]:
    """Every repo the paper links to, best first, with the reasons for its score."""
    names = _names(meta.get("title") or "")
    surnames = {re.sub(r"[^a-z]", "", a.split()[-1].lower()) for a in meta.get("authors") or [] if a.split()}
    cands: dict[str, Candidate] = {}

    def cand(url: str) -> Candidate:
        return cands.setdefault(url.lower(), Candidate(url))

    def once(c: Candidate, reason: str, points: int) -> None:
        if reason not in c.reasons:
            c.reasons.append(reason)
            c.score += points

    if hf_repo and normalize_repo(hf_repo):
        once(cand(normalize_repo(hf_repo)), "listed as the paper's code on Hugging Face Papers", 6)

    try:
        mentions = _pdf_mentions(pdf) if pdf and pdf.exists() else []
    except Exception:  # an unreadable PDF just has no links to offer
        mentions = []
    for url, page, ctx, in_refs in mentions:
        c = cand(url)
        c.pages.add(page)
        if in_refs and _BIBLIOGRAPHIC.search(ctx):
            once(c, "cited in the references", -3)
            continue
        # A footnote list of baselines' repos: the words around it are about all of them.
        others = {normalize_repo(m.group(0)) for m in _REPO_RE.finditer(ctx)} - {url, None}
        if not others:
            if _STRONG.search(ctx):
                once(c, "says the code is there", 4)
            elif _WEAK.search(ctx):
                once(c, "mentions code nearby", 1)
        if page == 1:
            once(c, "on page 1", 2)
        elif page == 2:
            once(c, "on page 2", 1)

    for c in cands.values():
        _, owner, repo = c.url.rsplit("/", 2)
        flat = re.sub(r"[^a-z0-9]", "", repo.lower())
        if any(n == flat or (len(n) >= 4 and n in flat) or (len(flat) >= 4 and flat in n) for n in names):
            once(c, "repo named like the paper's method", 3)
        if any(len(sn) >= 3 and sn in owner.lower() for sn in surnames):
            once(c, "owner named like an author", 3)
    return sorted(cands.values(), key=lambda c: (-c.score, c.url))


def choose(cands: list[Candidate]) -> Candidate | None:
    """The paper's own repo, if one clearly stands out."""
    if not cands or cands[0].score < 4:
        return None
    if len(cands) > 1 and cands[0].score - cands[1].score < 3:
        return None
    return cands[0]


# -- refs/code.txt -------------------------------------------------------------------


@dataclass(frozen=True)
class CodeRef:
    key: str
    url: str
    commit: str


def load_code(path: Path) -> list[CodeRef]:
    if not path.exists():
        return []
    rows = []
    for row in csv.reader(io.StringIO(path.read_text(encoding="utf-8"))):
        if not row or row[0].startswith("#"):
            continue
        if len(row) != 3:
            raise LeafwrightError(f"{path}: expected key,url,commit, got {','.join(row)!r}")
        rows.append(CodeRef(*(c.strip() for c in row)))
    return rows


def _write_code(path: Path, rows: list[CodeRef]) -> None:
    buf = io.StringIO()
    buf.write("# key,repo,commit: each source's own code, pinned (managed by `leafwright ref code`)\n")
    w = csv.writer(buf, lineterminator="\n")
    for r in rows:
        w.writerow([r.key, r.url, r.commit])
    atomic_write(path, buf.getvalue())


# -- cloning -------------------------------------------------------------------------


def _git(args: list[str], cwd: Path | None = None) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1", "GIT_ASKPASS": "true",
           "GIT_NO_LAZY_FETCH": "1"}
    try:
        p = subprocess.run(["git", "-c", "core.symlinks=false", "-c", "protocol.allow=never",
                            "-c", "protocol.https.allow=always", *args],
                           cwd=cwd, env=env, capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except FileNotFoundError as e:
        raise LeafwrightError("git is not installed; it is needed to fetch code") from e
    except subprocess.TimeoutExpired as e:
        raise LeafwrightError(f"git {args[0]} took over {GIT_TIMEOUT}s") from e
    if p.returncode != 0:
        msg = (p.stderr or p.stdout).strip().splitlines()
        raise LeafwrightError(f"git {args[0]} failed: {msg[-1] if msg else p.returncode}")
    return p.stdout.strip()


def _sparse_pattern(path: str) -> str:
    return "!/" + re.sub(r"([*?\[\]\\!#])", r"\\\1", path)


def clone(url: str, dest: Path, commit: str | None = None) -> str:
    """Shallow-fetch one commit (the default branch's latest if none) into dest; return it.
    Files over LARGE_FILE_MB are left out (listed in .git/leafwright-skipped.txt), symlinks
    are checked out as plain files, LFS objects are skipped, hooks never run."""
    if not url.startswith("https://"):
        raise LeafwrightError(f"only https repositories can be fetched, not {url}")
    tmp = dest.with_name(dest.name + ".partial")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        _git(["init", "-q", str(tmp)])
        _git(["remote", "add", "origin", url], cwd=tmp)
        _git(["fetch", "-q", "--depth", "1", "--no-tags", f"--filter=blob:limit={LARGE_FILE_MB}m",
              "origin", commit or "HEAD"], cwd=tmp)
        missing = {line[1:] for line in _git(["rev-list", "--objects", "--missing=print", "FETCH_HEAD"],
                                             cwd=tmp).splitlines() if line.startswith("?")}
        skipped = []
        if missing:
            for entry in _git(["ls-tree", "-r", "-z", "FETCH_HEAD"], cwd=tmp).split("\0"):
                if "\t" in entry and entry.split("\t", 1)[0].split()[-1] in missing:
                    skipped.append(entry.split("\t", 1)[1])
            _git(["config", "core.sparseCheckout", "true"], cwd=tmp)
            info = tmp / ".git" / "info"
            info.mkdir(exist_ok=True)
            (info / "sparse-checkout").write_text("/*\n" + "".join(_sparse_pattern(p) + "\n" for p in skipped),
                                                 encoding="utf-8")
            (tmp / ".git" / SKIPPED_NAME).write_text("".join(p + "\n" for p in skipped), encoding="utf-8")
        _git(["checkout", "-q", "--detach", "FETCH_HEAD"], cwd=tmp)
        sha = _git(["rev-parse", "HEAD"], cwd=tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    shutil.rmtree(dest, ignore_errors=True)
    tmp.replace(dest)
    return sha


def skipped_files(dest: Path) -> list[str]:
    f = dest / ".git" / SKIPPED_NAME
    return f.read_text(encoding="utf-8").splitlines() if f.exists() else []


def repo_size_mb(client, url: str) -> float | None:
    """GitHub's size for the repo, or None if unknown (other hosts, API limits)."""
    m = re.match(r"https://github\.com/([^/]+)/([^/]+)$", url)
    if not m or client is None:
        return None
    try:
        data = client.get_json(f"https://api.github.com/repos/{m.group(1)}/{m.group(2)}", retries=0)
    except Exception:
        return None
    size = data.get("size") if isinstance(data, dict) else None
    return size / 1024 if isinstance(size, (int, float)) else None


def hf_repo(client, arxiv_id: str | None) -> str | None:
    """The paper's code link on Hugging Face Papers (arXiv papers only)."""
    if not arxiv_id or client is None:
        return None
    from .arxiv import strip_version

    try:
        data = client.get_json(f"https://huggingface.co/api/papers/{strip_version(arxiv_id)}", retries=0)
    except Exception:
        return None
    return data.get("githubRepo") if isinstance(data, dict) else None


# -- the store -----------------------------------------------------------------------


class CodeStore:
    def __init__(self, project: Project, client=None) -> None:
        self.project = project
        self._client = client

    @property
    def client(self):
        if self._client is None:
            from .sources.http import HttpClient

            self._client = HttpClient()
        return self._client

    @property
    def list_path(self) -> Path:
        return self.project.refs_dir / CODE_TXT

    @property
    def dir(self) -> Path:
        return self.project.refs_dir / "code"

    def path(self, key: str) -> Path:
        return self.dir / key

    def rows(self) -> list[CodeRef]:
        return load_code(self.list_path)

    def get(self, key: str) -> CodeRef | None:
        return next((r for r in self.rows() if r.key == key), None)

    def _ensure_dir(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        ignore = self.dir / ".gitignore"
        if not ignore.exists():
            # The clones are derived from code.txt; this keeps them (and their .git) out
            # of the project's repository wherever it is.
            ignore.write_text("*\n", encoding="utf-8")

    def candidates(self, key: str) -> list[Candidate]:
        from .refs import RefStore

        store = RefStore(self.project)
        meta = store.meta(key) or {}
        return find_candidates(store.pdf_path(key), meta, hf_repo(self.client, meta.get("arxiv_id")))

    def fetch(self, key: str, repo: str | None = None, update: bool = False,
              max_mb: float | None = None) -> dict:
        """Clone key's code (found in the paper, or repo) pinned to a commit. Idempotent:
        an existing clone is kept unless repo changes it or update asks for the latest."""
        from .refs import RefStore

        if RefStore(self.project).find(key) is None or RefStore(self.project).find(key).key != key:
            raise LeafwrightError(f"`{key}` is not in refs/refs.txt; add the paper first with `ref add`")
        old = self.get(key)
        dest = self.path(key)
        notes: list[str] = []
        if repo:
            url = normalize_repo(repo) or repo.rstrip("/")
            notes.append("repo given by you")
        elif old:
            url = old.url
        else:
            cands = self.candidates(key)
            best = choose(cands)
            if best is None:
                listing = "; ".join(f"{c.url} ({c.score}: {', '.join(c.reasons) or 'no clues'})"
                                    for c in cands[:5])
                raise LeafwrightError(
                    f"couldn't tell which repo is {key}'s own code. "
                    + (f"Candidates: {listing}. Pick one with `ref code {key} --repo <url>`."
                       if cands else "The paper links to no repository; if you know it, "
                                     f"use `ref code {key} --repo <url>`."))
            url = best.url
            notes.append(f"found {url}: {', '.join(best.reasons)}")

        same = old is not None and old.url == url
        if same and not update and dest.is_dir():
            return {"key": key, "status": "exists", "repo": url, "commit": old.commit,
                    "path": self.project.rel(dest)}
        limit = DEFAULT_MAX_MB if max_mb is None else max_mb
        size = repo_size_mb(self.client, url)
        if size is not None and size > limit:
            raise LeafwrightError(f"{url} is {size:.0f} MB, over the {limit:.0f} MB limit; "
                                  f"raise it with --max-mb if you need it")
        self._ensure_dir()
        pin = old.commit if same and not update else None
        commit = clone(url, dest, pin)
        rows = [r for r in self.rows() if r.key != key] + [CodeRef(key, url, commit)]
        _write_code(self.list_path, rows)
        status = "restored" if pin else ("updated" if old else "added")
        skipped = skipped_files(dest)
        if skipped:
            notes.append(f"left out {len(skipped)} file(s) over {LARGE_FILE_MB} MB (data, weights): "
                         + ", ".join(skipped[:5]) + (" ..." if len(skipped) > 5 else "")
                         + f"; the full list is in {self.project.rel(dest)}/.git/{SKIPPED_NAME}")
        return {"key": key, "status": status, "repo": url, "commit": commit,
                "path": self.project.rel(dest), "notes": notes}

    def sync(self) -> list[dict]:
        """Bring back missing clones at their recorded commits."""
        out = []
        for r in self.rows():
            if self.path(r.key).is_dir():
                continue
            try:
                self._ensure_dir()
                clone(r.url, self.path(r.key), r.commit)
                out.append({"key": r.key, "status": "restored", "commit": r.commit})
            except LeafwrightError as e:
                out.append({"key": r.key, "status": "error", "notes": [f"code: {e}"]})
        return out

    def remove(self, key: str) -> bool:
        shutil.rmtree(self.path(key), ignore_errors=True)
        rows = self.rows()
        if not any(r.key == key for r in rows):
            return False
        _write_code(self.list_path, [r for r in rows if r.key != key])
        return True


# -- reading and citing code ------------------------------------------------------------

MIN_CODE_QUOTE = 8  # characters, ignoring spaces: "window=10" is enough, "lr" is not
_SEARCH_MAX_BYTES = 1 << 20


def permalink(url: str, commit: str, file: str, line: int | None = None) -> str:
    """A link to the file (and line) at the pinned commit, for readers to check."""
    host = url.split("/")[2]
    if host == "gitlab.com":
        link = f"{url}/-/blob/{commit}/{file}" + (f"#L{line}" if line else "")
    elif host == "codeberg.org":
        link = f"{url}/src/commit/{commit}/{file}" + (f"#L{line}" if line else "")
    elif host == "bitbucket.org":
        link = f"{url}/src/{commit}/{file}" + (f"#lines-{line}" if line else "")
    else:
        link = f"{url}/blob/{commit}/{file}" + (f"#L{line}" if line else "")
    return link


def _text_files(root: Path):
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if rel.parts[0] == ".git" or not path.is_file() or path.is_symlink():
            continue
        try:
            if path.stat().st_size > _SEARCH_MAX_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if b"\0" in data[:8192]:
            continue  # binary
        yield rel.as_posix(), data.decode("utf-8", errors="replace")


def _squeeze(text: str) -> str:
    return re.sub(r"\s+", "", text)


def search_code(store: "CodeStore", text: str, key: str | None = None, limit: int = 20) -> list[dict]:
    """Lines of the cloned code containing text (case and spacing don't matter)."""
    needle = _squeeze(text).lower()
    if not needle:
        return []
    rows = []
    for r in store.rows():
        if key and r.key != key:
            continue
        root = store.path(r.key)
        if not root.is_dir():
            continue
        for rel, content in _text_files(root):
            for n, line in enumerate(content.splitlines(), start=1):
                if needle in _squeeze(line).lower():
                    rows.append({"key": r.key, "file": rel, "line": n, "text": line.strip()[:200],
                                 "permalink": permalink(r.url, r.commit, rel, n)})
                    if len(rows) >= limit:
                        return rows
    return rows


@dataclass
class CodeVerdict:
    ok: bool
    problem: str = ""
    found_line: int | None = None  # where the quote is, when not on the cited line

    def explain(self, key: str, file: str, line: int) -> str:
        if self.problem:
            return self.problem
        if self.found_line:
            return f"the quote is in {key} {file} at line {self.found_line}, not line {line}"
        return f"the quote is not in {key} {file}"


def read_code_file(store: "CodeStore", key: str, file: str) -> tuple[CodeRef, str]:
    """The text of file in key's clone, with problems explained (no clone, left out...)."""
    row = store.get(key)
    if row is None:
        raise LeafwrightError(f"{key} has no code; fetch it with `ref code {key}`")
    root = store.path(key)
    if not root.is_dir():
        raise LeafwrightError(f"{key}'s code is not on disk; `ref sync` restores it")
    path = (root / file).resolve()
    if not path.is_relative_to(root.resolve()) or Path(file).parts[:1] == (".git",):
        raise LeafwrightError(f"{file} is not a file in {key}'s code")
    if file in skipped_files(root):
        raise LeafwrightError(f"{file} was left out of {key}'s clone (over {LARGE_FILE_MB} MB); "
                              "cite a smaller file")
    if not path.is_file():
        raise LeafwrightError(f"{key}'s code (commit {row.commit[:12]}) has no file {file}")
    return row, path.read_text(encoding="utf-8", errors="replace")


def verify_code_quote(store: "CodeStore", key: str, file: str, line: int, quote: str) -> CodeVerdict:
    """Is quote in file at line (it may run over several lines)? Spacing doesn't matter;
    case and every other character do."""
    q = _squeeze(quote)
    if len(q) < MIN_CODE_QUOTE:
        return CodeVerdict(False, f"quote is too short to prove anything (need {MIN_CODE_QUOTE}+ "
                                  "characters, ignoring spaces)")
    try:
        _, content = read_code_file(store, key, file)
    except LeafwrightError as e:
        return CodeVerdict(False, str(e))
    # The squeezed file, and the line each kept character came from.
    chars, lines = [], []
    for n, text in enumerate(content.splitlines(), start=1):
        s = _squeeze(text)
        chars.append(s)
        lines.extend([n] * len(s))
    flat = "".join(chars)
    starts = []
    i = flat.find(q)
    while i != -1:
        starts.append(lines[i])
        i = flat.find(q, i + 1)
    if line in starts:
        return CodeVerdict(True)
    if starts:
        return CodeVerdict(False, found_line=min(starts, key=lambda s: abs(s - line)))
    return CodeVerdict(False)
