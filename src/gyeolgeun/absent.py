"""What the session changed, compared with what it had looked at."""

from __future__ import annotations

import ast
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import code
from .code import CODE, CONFIG, DATA, DOCS, FAMILIES, MANIFESTS, PY, Def, Project
from .session import Session, before

MARKERS = (".git", "pyproject.toml", "package.json", "go.mod", "Cargo.toml", "setup.py")
ORDER = ["caller", "unread part", "implementation", "test", "document"]
HISTORY = re.compile(r"(?i)^(changelog|changes|history|news|releases?)\b")
COMMON_KEYS = {"name", "version", "type", "description", "title", "license", "author", "path", "files", "main", "test", "build", "id", "key", "value", "url", "default", "true", "false"}


class TooSlow(Exception):
    pass


@dataclass
class Changed:
    file: str
    name: str
    what: str  # "removed", "parameters", "value", "body", "file"
    kind: str = ""
    old: Def | None = None
    new: Def | None = None
    at: int = 0

    @property
    def said(self) -> str:
        call = "()" if self.kind in ("function", "method") or self.kind == "definition" and re.search(r"\(", str((self.new or self.old or Def("", "", 0)).shape)) else ""
        how = {"removed": "was removed or renamed", "parameters": "has a new first line" if self.kind == "definition" else "has new parameters", "value": "has a new value",
               "body": "has a new body", "file": "was changed"}
        what = how[self.what] if not (self.kind == "class" and self.what == "parameters") else "has new fields or bases"
        return f"{self.name}{call} in {self.file} {what}" if self.what != "file" else f"{self.file} was changed"


@dataclass
class Finding:
    kind: str
    file: str
    lines: list[int]
    text: str
    name: str
    changed: str
    why: str
    what: str
    maybe: str = ""
    breaks: bool = False
    status: str = ""

    def rank(self) -> tuple:
        strong = {"removed": 0, "parameters": 1, "value": 2, "file": 2, "body": 3}[self.what]
        return ORDER.index(self.kind), not self.breaks, bool(self.maybe), strong, self.file, self.lines


@dataclass
class Report:
    session: str
    root: str
    changed: list[Changed] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    missing: list[Finding] = field(default_factory=list)
    covered: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def root_of(file: Path, cwd: str) -> Path:
    """The repository around a file, or else the nearest folder with a project file, or else the folder of the session."""
    home = Path(os.path.realpath(Path.home()))
    inside = []
    for d in file.parents:
        if d == home or d == d.parent:
            break
        inside.append(d)
    for marks in (MARKERS[:1], MARKERS[1:]):  # a package in a repository can be used by its neighbours
        for d in inside:
            if any((d / m).exists() for m in marks):
                return d
    here = Path(os.path.realpath(cwd)) if cwd else file.parent
    return here if here != home and here != here.parent and here in file.parents else file.parent


def _is_project(root: Path, cwd: str) -> bool:
    """A loose file in the home folder, a temporary folder or the like has no project around it."""
    if root in (Path.home(), Path(os.path.realpath(Path.home())), root.parent):
        return False
    return any((root / m).exists() for m in MARKERS) or bool(cwd) and root == Path(os.path.realpath(cwd))


def differences(rel: str, ext: str, old: str, new: str, at: int) -> list[Changed]:
    """Names whose definition differs. New names are left out, because nothing used them before."""
    out = []
    if ext in PY:
        a, b = code.parse(old), code.parse(new)
        if a is None or b is None:
            return []
        was, now = code.definitions(a), code.definitions(b)
    elif ext in CODE:
        was, now = code.word_definitions(old), code.word_definitions(new)
    elif ext in CONFIG:
        if rel.rsplit("/", 1)[-1] in MANIFESTS:
            return []
        x, y = code.settings(old, ext), code.settings(new, ext)
        gone = [Changed(rel, k, "value" if k in y else "removed", "setting", at=at) for k, v in x.items() if y.get(k) != v]
        return [c for c in gone if len(c.name) >= 4 and c.name.lower() not in COMMON_KEYS]
    else:
        return [Changed(rel, rel.rsplit("/", 1)[-1], "file", "file", at=at)] if ext in DATA and old != new else []
    for name, d in was.items():
        n = now.get(name)
        if n is None:
            what = "removed"
        elif n.shape != d.shape or n.kind != d.kind:
            what = "value" if n.kind == "constant" else "parameters"
        elif n.body != d.body:
            what = "body"
        else:
            continue
        if what == "removed" and d.kind == "method" and name.split(".")[0] not in now:
            continue  # the class itself is reported
        out.append(Changed(rel, name, what, d.kind, d, n, at))
    return out


class Check:
    def __init__(self, session: Session, root: Path, files: list[str], deadline: float | None, alone: bool = False):
        self.s, self.root, self.deadline = session, root, deadline
        self.p = Project(root, [Path(k) for k in files if root in Path(k).parents], alone)
        self.keys = {rel: os.path.normcase(os.path.realpath(f.path)) for rel, f in self.p.files.items()}
        self.rel = {k: rel for rel, k in self.keys.items()}
        self.names = {rel: str(f.path) for rel, f in self.p.files.items()}
        self.changed: list[Changed] = []
        self.missing: list[Finding] = []
        self.covered: list[Finding] = []
        self.notes: list[str] = []
        self.touched: list[str] = []
        self.tests: list[tuple[str, code.File]] | None = None
        self.old: dict[str, str] = {}
        for k in files:
            self._difference(k)
        if alone and self.changed:
            self.notes.append(f"{', '.join(dict.fromkeys(c.file for c in self.changed))}: not inside a project, so no other files were searched.")

    def tick(self) -> None:
        if self.deadline and time.monotonic() > self.deadline:
            raise TooSlow

    def _difference(self, k: str) -> None:
        changes = self.s.changes[k]
        path = Path(k)
        rel = self.rel.get(k) or Path(os.path.relpath(k, os.path.realpath(self.root))).as_posix()
        now = self.p.files[rel].text if rel in self.p.files else ""
        if rel not in self.p.files and path.exists():
            if path.suffix.lower() in CODE:
                self.notes.append(f"{rel}: too large or not a regular file, so its changes were not compared.")
            return  # a kind of file this tool does not read
        old = before(changes, now)
        if old is None:
            self.touched.append(rel)
            self.notes.append(f"{rel}: the text before the change could not be worked out, so its changes were not compared.")
            return
        if old == now:
            return
        self.touched.append(rel)
        self.old[rel] = old
        ext = path.suffix.lower() or (".env" if path.name.startswith(".env") else "")
        if ext in PY and now and code.parse(now) is None:
            self.notes.append(f"{rel}: Python cannot parse the file as it is now, so its changes were not compared.")
        try:
            self.changed += differences(rel, ext, old, now, max(c.at for c in changes))
        except RecursionError:
            self.notes.append(f"{rel}: an expression is nested too deeply to compare.")

    # What counts as seen or checked

    def look(self, rel: str, lines: list[int]) -> tuple[list[int], str]:
        """Lines that nothing in the session showed, and how the others were seen."""
        f, unseen, how = self.p.files[rel], [], []
        self.s.names.setdefault(self.keys[rel], self.names[rel])
        for n in sorted(set(lines)):
            hit = self.s.seen(self.keys[rel], f.line(n))
            if hit:
                how.append(hit[1] + (" (by a subagent only)" if hit[0] == "subagent" else ""))
            else:
                unseen.append(n)
        return unseen, ", ".join(dict.fromkeys(how))

    def ran(self, test: str, after: int, need_pass: bool) -> bool:
        """Whether this whole test file ran after the change (and passed, if asked)."""
        for r in self.s.runs:
            if r.at <= after or r.partial or r.family == "script" or (r.family == "py") != (self.p.files[test].ext in PY) and r.family != "any" or need_pass and not r.passed:
                continue
            ways = [t.replace("\\", "/").removeprefix("./").rstrip("/") for t in r.targets]
            path = "/" + test
            if not ways or any(t in ("", ".") or path.endswith("/" + t) or f"/{t}/" in path or t.endswith(path) or t.endswith("/" + self.root.name) for t in ways):
                return True
        return False

    def reached(self, rel: str, after: int) -> str:
        """The passing run after the change that reaches a file, in words, or an empty string."""
        f = self.p.files[rel]
        for r in self.s.runs:
            if r.family == "script" and r.passed and r.at > after and ("/" + rel).endswith("/" + r.targets[0].removeprefix("./").replace("\\", "/")):
                return "it was run after the change without an error"
        if self.tests is None:
            self.tests = [(r, t) for r, t in self.p.files.items() if t.ext in CODE and code.is_test(r)]
        for test, t in self.tests:
            if test == rel or Path(rel).stem not in t.text and f.path.parent.name not in t.text:
                continue
            if f.ext in PY:
                hit = t.ext in PY and any(v[0] == rel for v in self.p.imports(t).values())
            else:
                hit = bool(code.word_lines(t, Path(rel).stem))
            if hit and self.ran(test, after, True):
                return f"{test} imports it and passed after the change"
        return ""

    def file(self, c: Changed, kind: str, rel: str, lines: list[int], why: str, maybe: str = "", breaks: bool = False) -> None:
        self.tick()
        unseen, how = self.look(rel, lines)
        lines = sorted(set(lines))
        opened = self.s.opened(self.keys[rel])
        out = Finding(kind, rel, unseen or lines, self.p.files[rel].line((unseen or lines)[0]), c.name, c.said, why, c.what, maybe, breaks)
        if kind == "test" and self.ran(rel, c.at, False):
            out.status = "it ran after the change" + ("" if self.ran(rel, c.at, True) else ", and that run did not pass")
        elif not unseen:
            out.status = how + (", but this call no longer fits the parameters" if breaks else "")
        elif kind in ("caller", "implementation") and (r := self.reached(rel, c.at)):
            out.status = r
        else:
            out.status = "the file was opened, but not this place" if opened else "never opened, and no search showed this line"
            self.missing.append(out)
            return
        self.covered.append(out)

    # The five things that can be missing

    def callers(self) -> None:
        targets = {(c.file, c.name): (c.new if c.what != "removed" else None) for c in self.changed if c.kind in ("function", "method", "class", "constant")}
        by = {f"{c.file}:{c.name}": c for c in self.changed}
        groups: dict[tuple[str, str], list[code.Use]] = {}
        for u in code.python_uses(self.p, targets) if targets else []:
            c = by[u.target]
            d = c.new
            if u.file == c.file and d and c.kind in ("function", "method") and self._inside(u, d):
                continue
            groups.setdefault((u.target, u.file), []).append(u)
        for (target, rel), uses in groups.items():
            sure = [u for u in uses if not u.maybe] or uses
            broken = [u for u in sure if u.fits is False and not u.maybe]
            self._use(by[target], rel, [u.line for u in broken or sure], sure[0].maybe, bool(broken), all(u.fits for u in sure))
        self._words()

    def _inside(self, u: code.Use, d: Def) -> bool:
        """Whether a function only calls itself."""
        tree = self.p.files[u.file].tree
        spans = [(n.lineno, n.end_lineno or n.lineno) for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.lineno == d.line] if tree else []
        return any(a <= u.line <= b for a, b in spans)

    def _use(self, c: Changed, rel: str, lines: list[int], maybe: str, breaks: bool, fits: bool) -> None:
        why = {
            "removed": "It uses a name that is no longer there.",
            "parameters": "This call no longer fits the parameters." if breaks else "The call still fits, but a parameter or default changed." if fits else "It relies on the old form.",
            "value": "It now works with another value.",
            "body": "It relies on what the old code did.",
            "file": "It reads a file whose content changed.",
        }[c.what]
        if code.is_test(rel) and self.p.files[rel].ext in CODE:
            self.file(c, "test", rel, lines, "It tests the changed code and was neither read nor run after the change.", maybe, breaks)
        else:
            self.file(c, "caller", rel, lines, why, maybe, breaks)

    def _words(self) -> None:
        for c in self.changed:
            ext = Path(c.file).suffix.lower()
            if c.kind == "definition":
                family = next((f for f in FAMILIES if ext in f), {ext})
                for rel, f in self.p.files.items():
                    self.tick()
                    if f.ext in family and (lines := code.word_lines(f, c.name)):
                        span = self._span(c) if rel == c.file else range(0)
                        if lines := [n for n in lines if n not in span]:
                            self._use(c, rel, lines, "matched by word search", False, False)
            elif c.kind in ("setting", "file"):
                for rel, f in self.p.files.items():
                    self.tick()
                    if rel != c.file and f.ext in CODE and (lines := code.word_lines(f, c.name)):
                        if c.kind == "setting" and not (lines := [n for n in lines if self._reads(f.line(n), c.name)]):
                            continue
                        self._use(c, rel, lines, "matched by word search", False, False)

    @staticmethod
    def _reads(line: str, name: str) -> bool:
        """Whether a line uses a setting: in quotes, as an attribute, as a typed field or as a name in capitals. A keyword argument is not one."""
        n = re.escape(name)
        return name.isupper() or bool(re.search(rf"[\"'`]{n}[\"'`]|[\w)\]]\.{n}(?![\w$(])|^{n}[ \t]*:", line[:2000]))

    def _span(self, c: Changed) -> range:
        if not c.new:
            return range(0)
        return range(c.new.line, c.new.line + 1)

    def unread_parts(self) -> None:
        """Edits that use names from a part of the same file that had not been shown before the edit."""
        for rel, old in self.old.items():
            f = self.p.files.get(rel)
            if not f or f.ext not in CODE or not old:
                continue
            k = self.keys[rel]
            tree = code.parse(old) if f.ext in PY else None
            defs = code.definitions(tree) if tree else code.word_definitions(old) if f.ext not in PY else {}
            rows = old.splitlines()
            for change in self.s.changes[k]:
                for was, new, _ in change.pieces:
                    text, words = self._bare(new, f.ext), set(re.findall(r"[\w$]+", was))
                    written = {x.strip() for x in new.splitlines()}
                    for name, d in defs.items():
                        short = name.split(".")[-1]
                        if short in words or short not in text or d.line > len(rows) or not self._relies(text, short, "." in name):
                            continue
                        row = rows[d.line - 1]
                        if row.strip() in written or self.s.seen(k, row, change.at):
                            continue
                        here = f.defs.get(name) if f.ext in PY else code.word_definitions(f.text).get(name)
                        if not here:
                            continue
                        why = "The edit relies on a definition in a part of the file that was not read first."
                        out = Finding("unread part", rel, [here.line], f.line(here.line), name, f"an edit in {rel} uses {name}", why, "body")
                        late = self.s.seen(k, row)
                        out.status = f"{late[1]}, but after the edit" if late else "this part of the file was not shown before the edit"
                        if not any(x.kind == "unread part" and x.file == rel and x.name == name for x in self.missing + self.covered):
                            (self.covered if late else self.missing).append(out)

    @staticmethod
    def _bare(text: str, ext: str) -> str:
        """Code without strings and comments, as far as single lines tell."""
        mark = "#" if ext in PY | {".sh", ".rb", ".r"} else "//"
        return "\n".join(re.sub(r"\"[^\"]*\"|'[^']*'", "''", line[:2000]).split(mark)[0] for line in text.splitlines())

    @staticmethod
    def _relies(text: str, name: str, method: bool) -> bool:
        """Whether an edit uses a name of the file, not an attribute, a keyword argument or a variable of its own."""
        n = re.escape(name)
        if method:
            return bool(re.search(rf"\b(?:self|cls|this)\.{n}(?![\w$])", text))
        own = re.search(rf"(?<![\w$.]){n}[ \t]*(?::[^=\n]{{0,80}})?=(?!=)|\bfor[ \t]+{n}\b|\bas[ \t]+{n}\b|\b(?:def|class|function|const|let|var)[ \t]+{n}\b", text)
        return not own and bool(re.search(rf"(?<![\w$.]){n}(?![\w$])", text))

    def implementations(self) -> None:
        for c in self.changed:
            if c.kind != "method" or c.what not in ("parameters", "removed") or c.name.endswith("__init__"):
                continue
            cls, method = c.name.split(".")
            home = self.p.files.get(c.file)
            mine = home.defs.get(cls) if home else None
            if not mine:
                continue
            bases = set(mine.bases) - {"object", "ABC", "Protocol", "Enum", "Generic", "Exception"}
            for rel, f in self.p.files.items():
                self.tick()
                if f.ext not in PY or method not in f.text:
                    continue
                for name, d in f.defs.items():
                    if d.kind != "class" or (rel, name) == (c.file, cls) or f"{name}.{method}" not in f.defs:
                        continue
                    if any(x.file == rel and x.name == f"{name}.{method}" for x in self.changed):
                        continue
                    if cls in d.bases or name in bases or bases & set(d.bases):
                        other = f.defs[f"{name}.{method}"]
                        self.file(c, "implementation", rel, [other.line], f"{name} has its own {method}() for the same interface.", "related by the name of the base class")

    def documents(self) -> None:
        for c in self.changed:
            if c.what == "body" or c.kind == "file":
                continue
            short = c.name.split(".")[-1]
            if c.kind == "method":
                pattern = re.escape(c.name) + r"\b" + ("" if short in code.BUILTIN or short.startswith("__") else rf"|\b{re.escape(short)}\(")
            elif "_" in short.strip("_") or re.search(r"[a-z][A-Z]|^[A-Z][A-Z\d]{3,}$", short):
                pattern = rf"(?<![\w$]){re.escape(short)}(?![\w$])"
            else:
                e, stem = re.escape(short), re.escape(Path(c.file).stem)
                pattern = rf"`{e}(?:\(|`)|\b{e}\(|\b{stem}[.:]{e}\b"
            find = re.compile(pattern)
            for rel, f in self.p.files.items():
                self.tick()
                if rel == c.file or f.ext not in DOCS | CONFIG or HISTORY.match(f.path.name) or short not in f.text:
                    continue
                if lines := [i for i, line in enumerate(f.lines, 1) if short in line and find.search(line)]:
                    self.file(c, "document", rel, lines, "It mentions the changed name and may now be wrong.", "matched by word search")


def check(session: Session, root: Path | None = None, limit: float | None = None) -> Report:
    deadline = time.monotonic() + limit if limit else None
    groups: dict[Path, list[str]] = {}
    for k in session.changes:
        groups.setdefault(Path(os.path.realpath(root)) if root else root_of(Path(k), session.cwd), []).append(k)
    if root:
        inside = Path(os.path.realpath(root))
        groups = {inside: [k for k in session.changes if inside in Path(os.path.realpath(k)).parents]}
    report = Report(session.path.stem, ", ".join(p.name for p in groups), notes=list(session.notes))
    many = len(groups) > 1
    for where, files in groups.items():
        c = Check(session, where, files, deadline, not root and not _is_project(where, session.cwd))
        c.callers()
        c.unread_parts()
        c.implementations()
        c.documents()
        if c.p.unparsed:
            broken = ", ".join(sorted(c.p.unparsed)[:5]) + (" and more" if len(c.p.unparsed) > 5 else "")
            c.notes.append(f"Python cannot parse these files, which mention a changed name, so calls in them were not searched: {broken}.")
        for name, n in sorted(c.p.unclear.items()):
            c.notes.append(f"{n} use(s) of .{name} on objects whose class is not clear were left out, because the name is very common.")
        if c.p.capped:
            c.notes.append(f"Only the first {code.MAX_FILES} files under {where.name} were searched.")
        for x in [*c.missing, *c.covered, *c.changed] if many else []:
            x.file = f"{where.name}/{x.file}"
        report.changed += c.changed
        report.files += [f"{where.name}/{t}" if many else t for t in c.touched]
        report.missing += c.missing
        report.covered += c.covered
        report.notes += c.notes
    report.missing.sort(key=Finding.rank)
    report.covered.sort(key=Finding.rank)
    if any(Path(c.file).suffix.lower() not in PY for c in report.changed):
        report.notes.append("Files other than Python were compared by the look of their lines and searched word by word, not parsed.")
    return report
