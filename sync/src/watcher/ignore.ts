// `.overleafignore` — which local files must never be created in Overleaf.
//
// Semantics: the ignore list only stops *new* local files from being pushed up.
// A file that already exists in the Overleaf project is always synced, ignored
// or not (the caller checks that before asking us).
//
// Pattern syntax is the useful subset of .gitignore:
//   # comment           blank lines and comments are skipped
//   name                matches a file or directory named `name` at any depth
//   dir/                trailing slash: directories only
//   /main.pdf           leading slash (or any inner slash): anchored to the root
//   *.pdf  fig?.png     `*` and `?` never cross a `/`
//   **/out  papers/**   `**` crosses directories
//   !keep.pdf           negation; the last matching rule wins
// As in git, a file inside an ignored directory cannot be re-included.
//
// Built-in defaults apply only when no user rule matched, so a user `!rule`
// overrides them. They cover dependency/build directories and the compiled
// PDF of a local LaTeX build (`X.pdf` next to `X.tex`).

import { existsSync, readFileSync, statSync } from "node:fs";
import { basename, dirname, join, extname } from "node:path";

export const IGNORE_FILE = ".overleafignore";
/** The same file under its name before the tool joined leafwright; read if the new one is absent. */
export const LEGACY_IGNORE_FILE = ".olsyncignore";

interface Rule {
  re: RegExp;
  negate: boolean;
  dirOnly: boolean;
  source: string;
}

/** Default rules, used only when no user rule decides a path. */
export const DEFAULT_IGNORE_PATTERNS = [
  "node_modules/",
  "__pycache__/",
  ".venv/",
  "venv/",
  "_minted*/",
  "*.synctex.gz",
  "*.synctex(busy)",
  "*.remote", // leafwright-sync's own conflict sidecars
  "*.unsynced", // local edits kept when Overleaf deleted their file
];

export const IGNORE_TEMPLATE = `# .overleafignore — local files leafwright-sync must never create in Overleaf.
# Same syntax as .gitignore. Files already in the Overleaf project always sync.
#
# Built in (override with !pattern): node_modules/, __pycache__/, venv dirs,
# _minted*/, *.synctex.gz, *.remote and *.unsynced sidecars, and X.pdf when X.tex sits next
# to it (the output of a local LaTeX build).
#
# Examples:
# papers/          # downloaded reference PDFs
# build/
# !figures/diagram.pdf
`;

function escapeRe(ch: string): string {
  return /[.+^${}()|[\]\\]/.test(ch) ? `\\${ch}` : ch;
}

/** Compile one gitignore-style pattern; null for blank lines and comments. */
export function compileRule(line: string): Rule | null {
  let p = line.replace(/\r$/, "");
  // Trailing unescaped spaces are insignificant in .gitignore.
  p = p.replace(/(?<!\\) +$/, "");
  if (!p || p.startsWith("#")) return null;

  let negate = false;
  if (p.startsWith("!")) {
    negate = true;
    p = p.slice(1);
  } else if (p.startsWith("\\!") || p.startsWith("\\#")) {
    p = p.slice(1);
  }

  let dirOnly = false;
  if (p.endsWith("/")) {
    dirOnly = true;
    p = p.replace(/\/+$/, "");
  }
  if (!p) return null;

  const anchored = p.includes("/");
  p = p.replace(/^\/+/, "");

  let re = "";
  for (let i = 0; i < p.length; i++) {
    const ch = p[i];
    if (ch === "*") {
      if (p[i + 1] === "*") {
        const atStart = i === 0 || p[i - 1] === "/";
        const atEnd = i + 2 === p.length || p[i + 2] === "/";
        if (atStart && atEnd) {
          if (i + 2 === p.length) {
            re += ".*"; // trailing `/**`: everything inside
          } else {
            re += "(?:.*/)?"; // `**/`: zero or more directories
            i++; // also consume the following slash
          }
          i++;
          continue;
        }
        re += "[^/]*";
        i++;
        continue;
      }
      re += "[^/]*";
    } else if (ch === "?") {
      re += "[^/]";
    } else if (ch === "\\" && i + 1 < p.length) {
      re += escapeRe(p[++i]);
    } else {
      re += escapeRe(ch);
    }
  }

  const full = anchored ? `^${re}$` : `^(?:.*/)?${re}$`;
  return { re: new RegExp(full), negate, dirOnly, source: line.trim() };
}

export function compileRules(text: string): Rule[] {
  return text
    .split("\n")
    .map(compileRule)
    .filter((r): r is Rule => r !== null);
}

/** Last matching rule wins; undefined when no rule matches. */
function decide(rules: Rule[], rel: string, isDir: boolean): boolean | undefined {
  let verdict: boolean | undefined;
  for (const rule of rules) {
    if (rule.dirOnly && !isDir) continue;
    if (rule.re.test(rel)) verdict = !rule.negate;
  }
  return verdict;
}

export class IgnoreMatcher {
  private readonly defaults = compileRules(DEFAULT_IGNORE_PATTERNS.join("\n"));
  private user: Rule[] = [];
  private loadedMtime = -1;

  /**
   * @param rootDir   the watch directory (for the LaTeX-output heuristic and
   *                  to find `.overleafignore`); omit for pure pattern tests
   * @param userText  rules to use instead of reading `.overleafignore`
   */
  constructor(
    private readonly rootDir?: string,
    userText?: string,
  ) {
    if (userText !== undefined) {
      this.user = compileRules(userText);
      this.loadedMtime = Number.POSITIVE_INFINITY; // never reload
    }
  }

  /** Re-read `.overleafignore` if it changed, so edits apply without a restart. */
  private refresh(): void {
    if (!this.rootDir || this.loadedMtime === Number.POSITIVE_INFINITY) return;
    const preferred = join(this.rootDir, IGNORE_FILE);
    const legacy = join(this.rootDir, LEGACY_IGNORE_FILE);
    const file = !existsSync(preferred) && existsSync(legacy) ? legacy : preferred;
    let mtime = 0;
    try {
      mtime = statSync(file).mtimeMs;
    } catch {
      mtime = 0; // no file
    }
    if (mtime === this.loadedMtime) return;
    this.loadedMtime = mtime;
    try {
      this.user = mtime ? compileRules(readFileSync(file, "utf-8")) : [];
    } catch {
      this.user = [];
    }
  }

  /**
   * Is `rel` (forward-slash path relative to the watch dir) ignored?
   * Pass isDir when known; otherwise it is inferred from the filesystem.
   */
  ignores(rel: string, isDir?: boolean): boolean {
    this.refresh();
    rel = rel.replace(/\\/g, "/").replace(/^\.\/+/, "").replace(/\/+$/, "");
    if (!rel || rel === ".") return false;

    // A file inside an ignored directory is ignored, whatever later rules say.
    const parts = rel.split("/");
    for (let i = 1; i < parts.length; i++) {
      if (this.ignoresOne(parts.slice(0, i).join("/"), true)) return true;
    }
    return this.ignoresOne(rel, isDir ?? this.isDirOnDisk(rel));
  }

  private ignoresOne(rel: string, isDir: boolean): boolean {
    const userVerdict = decide(this.user, rel, isDir);
    if (userVerdict !== undefined) return userVerdict;
    if (decide(this.defaults, rel, isDir)) return true;
    return !isDir && this.isLatexOutput(rel);
  }

  /** `X.pdf` with `X.tex` beside it is a local build artifact. */
  private isLatexOutput(rel: string): boolean {
    if (!this.rootDir || extname(rel).toLowerCase() !== ".pdf") return false;
    const stem = basename(rel, extname(rel));
    return existsSync(join(this.rootDir, dirname(rel), `${stem}.tex`));
  }

  private isDirOnDisk(rel: string): boolean {
    if (!this.rootDir) return false;
    try {
      return statSync(join(this.rootDir, rel)).isDirectory();
    } catch {
      return false;
    }
  }
}
