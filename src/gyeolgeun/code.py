"""Definitions in a file, and the places in a project that use them."""

from __future__ import annotations

import ast
import json
import os
import re
import stat
import tomllib
import warnings
from dataclasses import dataclass, field
from pathlib import Path

PY = {".py", ".pyi"}
FAMILIES = [
    {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte"}, {".java", ".kt", ".kts", ".scala"}, {".c", ".h", ".cc", ".cpp", ".hpp", ".m", ".mm", ".swift"},
    {".go"}, {".rs"}, {".rb"}, {".php"}, {".cs"}, {".sh", ".bash", ".zsh"}, {".r"}, {".lua"}, {".dart"},
]
CODE = PY.union(*FAMILIES)
DOCS = {".md", ".rst", ".adoc", ".txt"}
CONFIG = {".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".env", ".properties"}
DATA = {".csv", ".tsv", ".sql", ".html", ".css", ".xml", ".j2", ".tmpl"}
SKIP = {"node_modules", "venv", "env", "dist", "build", "target", "__pycache__", "site-packages", "vendor", "coverage"}
MANIFESTS = {"package.json", "pyproject.toml", "Cargo.toml", "composer.json"}  # their keys are packages and tool settings, not settings that code reads
LOCKS = {"package-lock.json", "yarn.lock", "poetry.lock", "uv.lock", "pnpm-lock.yaml", "Cargo.lock"}
MAX_FILES, MAX_BYTES = 5000, 1_000_000
BUILTIN = {n for t in (str, bytes, list, dict, set, int, float, tuple) for n in dir(t)} | {"read", "write", "close", "open", "run", "get", "put", "send"}


@dataclass
class Def:
    name: str  # "price" or "Cart.total"
    kind: str  # function, method, class, constant
    line: int
    shape: object = None
    body: str = ""
    args: ast.arguments | None = None
    bases: tuple[str, ...] = ()


@dataclass
class File:
    path: Path
    rel: str
    text: str
    lines: list[str] = field(default_factory=list)
    _tree: ast.Module | None | bool = False
    _imports: dict | None = None
    _defs: dict | None = None

    def __post_init__(self) -> None:
        self.lines = self.text.splitlines()

    @property
    def ext(self) -> str:
        return self.path.suffix.lower() or (".env" if self.path.name.startswith(".env") else "")

    @property
    def tree(self) -> ast.Module | None:
        if self._tree is False:
            self._tree = parse(self.text)
        return self._tree  # type: ignore[return-value]

    @property
    def defs(self) -> dict[str, Def]:
        if self._defs is None:
            try:
                self._defs = definitions(self.tree, False) if self.tree else {}
            except RecursionError:  # an expression nested deeper than Python can walk
                self._defs = {}
        return self._defs

    def line(self, n: int) -> str:
        return self.lines[n - 1].strip() if 0 < n <= len(self.lines) else ""


def parse(text: str) -> ast.Module | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def is_test(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return bool(re.match(r"tests?_|conftest\.py", name) or re.search(r"(_test|\.test|\.spec|_spec|Test|Tests)\.\w+$", name)) or bool({"tests", "test", "__tests__", "spec"} & set(rel.split("/")[:-1]))


def _dump(nodes: list[ast.stmt]) -> str:
    if nodes and isinstance(nodes[0], ast.Expr) and isinstance(nodes[0].value, ast.Constant) and isinstance(nodes[0].value.value, str):
        nodes = nodes[1:]
    return "\n".join(ast.dump(n) for n in nodes)


def _shape(f: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple:
    a = f.args
    names = tuple(tuple(x.arg for x in part) for part in (a.posonlyargs, a.args, a.kwonlyargs))
    defaults = tuple(ast.dump(d) if d else "" for d in [*a.defaults, *a.kw_defaults])
    return type(f).__name__, names, bool(a.vararg), bool(a.kwarg), len(a.defaults), defaults, tuple(ast.dump(d) for d in f.decorator_list)


def _flat(body: list[ast.stmt]) -> list[ast.stmt]:
    out = []
    for n in body:
        if isinstance(n, ast.If | ast.Try):
            out += _flat([*n.body, *n.orelse, *(s for h in getattr(n, "handlers", []) for s in h.body)])
        else:
            out.append(n)
    return out


def _assigned(n: ast.stmt) -> list[tuple[str, ast.expr | None]]:
    if isinstance(n, ast.Assign):
        return [(t.id, n.value) for t in n.targets if isinstance(t, ast.Name)]
    if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
        return [(n.target.id, n.value)]
    return []


def definitions(tree: ast.Module, compare: bool = True) -> dict[str, Def]:
    """Names defined in a file. Their form and content are written out only to compare two versions, because that is slow."""
    dump = _dump if compare else lambda nodes: ""
    shape = _shape if compare else lambda f: None
    out: dict[str, Def] = {}
    for n in _flat(tree.body):
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef):
            out[n.name] = Def(n.name, "function", n.lineno, shape(n), dump(n.body), n.args)
        elif isinstance(n, ast.ClassDef):
            bases = tuple(b.id if isinstance(b, ast.Name) else b.attr for b in n.bases if isinstance(b, ast.Name | ast.Attribute))
            rest = []
            for m in _flat(n.body):
                if isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef):
                    out[f"{n.name}.{m.name}"] = Def(f"{n.name}.{m.name}", "method", m.lineno, shape(m), dump(m.body), m.args)
                else:
                    rest.append(m)
            out[n.name] = Def(n.name, "class", n.lineno, (bases, tuple(ast.dump(d) for d in n.decorator_list), dump(rest)), "", None, bases)
        else:
            for name, value in _assigned(n):
                out[name] = Def(name, "constant", n.lineno, ast.dump(value) if value and compare else "")
    return out


WORD_DEF = re.compile(
    r"^[ \t]{0,40}(?:(?:export|default|public|private|protected|static|final|abstract|async|pub|pub\(crate\)|override|open|internal|data|sealed|inline|declare)[ \t]+){0,6}"
    r"(?:(?:function\*?|class|interface|type|enum|struct|trait|func|fn|fun|def|const|let|var|val|static|module|object)[ \t]+(?:\([^()\n]{0,200}\)[ \t]*)?([A-Za-z_$][\w$]*)"
    r"|([A-Za-z_$][\w$]*)[ \t]*\([^()\n]{0,300}\)[^;\n]{0,80}\{[ \t]*$)"
)
NOT_NAMES = {"if", "for", "while", "switch", "catch", "return", "else", "function", "do", "with"}


def word_definitions(text: str) -> dict[str, Def]:
    """Definitions in other languages by the look of the line. A definition lasts until the next one that is not deeper."""
    rows = []
    lines = text.splitlines()
    for i, line in enumerate(lines, 1):
        m = WORD_DEF.match(line[:1000])
        name = m and (m[1] or m[2])
        if name and name not in NOT_NAMES:
            rows.append((name, i, len(line) - len(line.lstrip())))
    out: dict[str, Def] = {}
    for n, (name, i, depth) in enumerate(rows):
        end = next((j - 1 for _, j, d in rows[n + 1 :] if d <= depth), len(lines)) if n < 3000 else i
        body = "\n".join(x.strip() for x in lines[i:end] if x.strip() and not x.strip().startswith(("//", "#", "*", "/*")))
        if depth == 0 or re.search(r"function|func|fn |fun |def |class |\{\s{0,5}$", lines[i - 1][:1000]):
            out.setdefault(name, Def(name, "definition", i, lines[i - 1].strip(), body))
    return out


def settings(text: str, ext: str) -> dict[str, str]:
    """Leaf keys of a configuration file with their values."""
    out: dict[str, str] = {}

    def walk(v: object, name: str) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, str(k))
        elif name:
            out[name] = out.get(name, "") + "|" + repr(v)

    try:
        if ext in (".json", ".toml"):
            walk(json.loads(text) if ext == ".json" else tomllib.loads(text), "")
            return out
    except (ValueError, RecursionError):
        return {}
    for line in text.splitlines():
        if m := re.match(r"[ \t]*(?:export[ \t]+)?(?:-[ \t]+)?[\"']?([A-Za-z_][\w.-]*)[\"']?[ \t]*[:=](.*)", line[:1000]):
            if m[2].strip():
                out[m[1]] = out.get(m[1], "") + "|" + m[2].split(" #")[0].strip()
    return out


class Project:
    def __init__(self, root: Path, first: list[Path], alone: bool = False):
        """Read the files in first, which may be past the limit or in a folder that is left out, and then the project unless alone."""
        self.root = root
        self.files: dict[str, File] = {}
        self.capped = False
        self._modules: dict[tuple[str, ...], list[str]] | None = None
        self.unparsed: set[str] = set()  # Python files that mention a changed name and cannot be parsed
        self.unclear: dict[str, int] = {}  # calls of a method with a very common name on an object of unknown class
        for p in first:
            self._add(p)
        for folder, dirs, names in [] if alone else os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP and (not d.startswith(".") or d == ".github"))
            for name in sorted(names):
                if len(self.files) >= MAX_FILES:
                    self.capped = True
                    return
                self._add(Path(folder) / name)

    def _add(self, p: Path) -> None:
        known = p.suffix.lower() in CODE | DOCS | CONFIG | DATA or p.name.startswith(".env") or p.name in ("Makefile", "Dockerfile")
        rel = p.relative_to(self.root).as_posix()
        if not known or p.name in LOCKS or rel in self.files:
            return
        try:
            info = p.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_size <= MAX_BYTES:
                self.files[rel] = File(p, rel, p.read_bytes().decode("utf-8", errors="replace"))
        except OSError:
            return

    @property
    def modules(self) -> dict[tuple[str, ...], list[str]]:
        if self._modules is None:
            self._modules = {}
            for rel, f in self.files.items():
                if f.ext in PY:
                    parts = rel.rsplit(".", 1)[0].split("/")
                    parts = parts[:-1] if parts[-1] == "__init__" else parts
                    for i in range(len(parts)):
                        self._modules.setdefault(tuple(parts[i:]), []).append(rel)
        return self._modules

    def module(self, name: str, level: int, user: str) -> str | None:
        """The file that an import means, or None when it is outside the project or there are several."""
        parts = tuple(p for p in name.split(".") if p)
        here = user.split("/")[:-1]
        if level:
            base = "/".join([*here[: len(here) - level + 1], *parts])
            return next((r for r in (f"{base}.py", f"{base}/__init__.py".lstrip("/")) if r in self.files), None)
        hits = self.modules.get(parts, []) if parts else []
        near = "/".join([*here, *parts])
        first = "/".join(parts)
        for want in (near, first, "src/" + first):
            for hit in hits:
                if hit in (f"{want}.py", f"{want}/__init__.py"):
                    return hit
        return hits[0] if len(hits) == 1 else None

    def imports(self, f: File) -> dict[str, tuple[str, str]]:
        """Local name to (file, name in that file). The name is empty for a whole module."""
        if f._imports is not None:
            return f._imports
        out: dict[str, tuple[str, str]] = {}
        f._imports = out
        for n in ast.walk(f.tree) if f.tree else []:
            if isinstance(n, ast.Import):
                for a in n.names:
                    if hit := self.module(a.name, 0, f.rel):
                        out[a.asname or a.name] = (hit, "")
            elif isinstance(n, ast.ImportFrom):
                source = self.module(n.module or "", n.level, f.rel)
                for a in n.names:
                    sub = self.module(f"{n.module or ''}.{a.name}", n.level, f.rel)
                    if sub:
                        out[a.asname or a.name] = (sub, "")
                    elif source and a.name == "*":
                        for name in self.files[source].defs:
                            if "." not in name:
                                out.setdefault(name, (source, name))
                        for name, hit in list(self.imports(self.files[source]).items()):  # names that the module itself imports
                            if "." not in name:
                                out.setdefault(name, hit)
                    elif source:
                        out[a.asname or a.name] = self.origin(source, a.name)
        return out

    def origin(self, rel: str, name: str, depth: int = 0) -> tuple[str, str]:
        """Follow a name that a package only passes on, as in "from .money import price" in __init__.py."""
        f = self.files[rel]
        if depth < 6 and name not in f.defs:
            hit = self.imports(f).get(name)
            if hit and hit[1]:
                return self.origin(*hit, depth + 1)
        return rel, name

    def inherits(self, cls: tuple[str, str], base: tuple[str, str], method: str, depth: int = 0) -> bool:
        """Whether a class takes this method from the base class, as far as the names of the bases tell."""
        f = self.files.get(cls[0])
        d = f.defs.get(cls[1]) if f else None
        if not f or not d or depth > 6 or f"{cls[1]}.{method}" in f.defs:
            return False
        above = [self.imports(f).get(b) or (cls[0], b) for b in d.bases]
        return base in above or any(self.inherits(a, base, method, depth + 1) for a in above)


@dataclass
class Use:
    file: str
    line: int
    target: str
    maybe: str = ""  # why it is not certain
    fits: bool | None = None  # whether the call still fits the parameters


def fits(call: ast.Call, d: Def, bound: bool) -> bool | None:
    """Whether a call can be bound to the new parameters. None when stars hide the answer."""
    a = d.args
    if a is None or any(isinstance(x, ast.Starred) for x in call.args) or any(k.arg is None for k in call.keywords):
        return None
    if d.shape[6]:  # type: ignore[index]
        return None  # a decorator can change the parameters
    pos = [x.arg for x in (*a.posonlyargs, *a.args)]
    need = pos[: len(pos) - len(a.defaults)]
    if bound:
        pos, need = pos[1:], need[1:]
    given = pos[: len(call.args)]
    words = [k.arg for k in call.keywords]
    if len(call.args) > len(pos) and not a.vararg:
        return False
    only = [x.arg for x in a.kwonlyargs]
    allowed = set(pos) - {x.arg for x in a.posonlyargs} | set(only)
    if any((w not in allowed and not a.kwarg) or w in given for w in words):
        return False
    need += [x for x, v in zip(only, a.kw_defaults, strict=True) if v is None]
    return all(n in given or n in words for n in need)


class _Finder(ast.NodeVisitor):
    def __init__(self, project: Project, f: File, targets: dict[tuple[str, str], Def | None]):
        self.f, self.targets, self.imports = f, targets, project.imports(f)
        self.project = project
        self.own = f.defs
        self.methods: dict[str, list[tuple[str, str]]] = {}
        for t in targets:
            if "." in t[1]:
                self.methods.setdefault(t[1].split(".")[1], []).append(t)
        self.uses: list[Use] = []
        self.shadow: list[set[str]] = []
        self.classes: list[str] = []
        self.calls: dict[int, ast.Call] = {}
        self.typed: dict[str, tuple[str, str]] = {}
        for n in ast.walk(f.tree) if f.tree else []:
            if isinstance(n, ast.Call):
                self.calls[id(n.func)] = n
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and len(n.targets) == 1:
                c = self.meaning(n.value.func)
                if c and c[1]:
                    self.typed[ast.unparse(n.targets[0])] = c

    def meaning(self, e: ast.expr) -> tuple[str, str] | None:
        if isinstance(e, ast.Name):
            if any(e.id in s for s in self.shadow):
                return None
            return self.imports.get(e.id) or ((self.f.rel, e.id) if e.id in self.own or (self.f.rel, e.id) in self.targets else None)
        if isinstance(e, ast.Attribute):
            dotted = ast.unparse(e) if isinstance(e.value, ast.Name | ast.Attribute) else ""
            if dotted in self.imports:
                return self.imports[dotted]
            base = self.meaning(e.value)
            if base and base[1] == "":
                return self.project.origin(base[0], e.attr)
            owner = self.project.files[base[0]].defs.get(base[1]) if base else None
            if base and "." not in base[1] and (owner is None or owner.kind == "class"):
                return base[0], f"{base[1]}.{e.attr}"
        return None

    def add(self, e: ast.expr, t: tuple[str, str], maybe: str = "") -> None:
        d, call = self.targets[t], self.calls.get(id(e))
        ok = None
        if d and call:
            through = isinstance(e, ast.Attribute) and self.meaning(e.value)
            bound = "." in t[1] and not (through and "." not in through[1] and t[1].split(".")[0] == through[1])
            ok = fits(call, d, bound)
        self.uses.append(Use(self.f.rel, e.end_lineno or e.lineno, t[0] + ":" + t[1], maybe, ok))

    def visit_Name(self, n: ast.Name) -> None:
        if isinstance(n.ctx, ast.Load):
            t = self.meaning(n)
            if t in self.targets:
                self.add(n, t)
            if t and id(n) in self.calls and (t[0], t[1] + ".__init__") in self.targets:
                self.add(n, (t[0], t[1] + ".__init__"))

    def visit_Attribute(self, n: ast.Attribute) -> None:
        t = self.meaning(n)
        if t in self.targets:
            self.add(n, t)
        elif t and id(n) in self.calls and (t[0], t[1] + ".__init__") in self.targets:
            self.add(n, (t[0], t[1] + ".__init__"))
        elif n.attr in self.methods and (not t or "." in t[1] and t[1] not in self.project.files[t[0]].defs):
            self.method(n)
        self.generic_visit(n)

    def method(self, n: ast.Attribute) -> None:
        owner = None
        if isinstance(n.value, ast.Name) and n.value.id in ("self", "cls") and self.classes:
            owner = (self.f.rel, self.classes[-1])
        elif isinstance(n.value, ast.Call):
            owner = self.meaning(n.value.func)
        elif isinstance(n.value, ast.Name | ast.Attribute):
            owner = self.typed.get(ast.unparse(n.value)) or self.meaning(n.value)
        for t in self.methods[n.attr]:
            cls = t[1].split(".")[0]
            if owner and (owner == (t[0], cls) or self.project.inherits(owner, (t[0], cls), n.attr)):
                self.add(n, t)
            elif n.attr.startswith("__") or owner and owner[1] in self.own and n.attr in {d.split(".")[1] for d in self.own if d.startswith(owner[1] + ".")}:
                continue
            elif cls in self.f.text or n.attr not in BUILTIN:
                self.add(n, t, "matched by method name only")
            else:
                self.project.unclear[n.attr] = self.project.unclear.get(n.attr, 0) + 1

    def _function(self, n: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> None:
        a = n.args
        local = {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg) if x}
        if not isinstance(n, ast.Lambda):
            for e in (*n.decorator_list, *a.defaults, *(d for d in a.kw_defaults if d)):
                self.visit(e)
            shared = {name for x in ast.walk(n) if isinstance(x, ast.Global) for name in x.names}
            local |= {x.id for x in ast.walk(n) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)} - shared
        self.shadow.append(local)
        for b in n.body if isinstance(n.body, list) else [n.body]:
            self.visit(b)
        self.shadow.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_Lambda = _function

    def visit_ClassDef(self, n: ast.ClassDef) -> None:
        for e in (*n.bases, *n.decorator_list):
            self.visit(e)
        self.classes.append(n.name)
        for b in n.body:
            self.visit(b)
        self.classes.pop()

    def visit_ImportFrom(self, n: ast.ImportFrom) -> None:
        for a in n.names:
            t = self.imports.get(a.asname or a.name)
            if t in self.targets and self.targets[t] is None:  # the name is gone, so the import itself breaks
                self.uses.append(Use(self.f.rel, a.lineno, t[0] + ":" + t[1]))

    def visit_Constant(self, n: ast.Constant) -> None:
        if isinstance(n.value, str) and "." in n.value and len(n.value) < 200:
            for t in self.targets:
                stem = Path(t[0]).stem if not t[0].endswith("__init__.py") else Path(t[0]).parent.name
                if re.search(rf"(?:^|\.){re.escape(stem)}[.:]{re.escape(t[1])}$", n.value):
                    self.uses.append(Use(self.f.rel, n.lineno, t[0] + ":" + t[1], "named in a string"))


def python_uses(project: Project, targets: dict[tuple[str, str], Def | None]) -> list[Use]:
    words = {t[1].split(".")[-1] if not t[1].endswith("__init__") else t[1].split(".")[0] for t in targets}
    out = []
    for f in project.files.values():
        if f.ext in PY and any(w in f.text for w in words):
            try:
                if not f.tree:
                    raise RecursionError
                finder = _Finder(project, f, targets)
                finder.visit(f.tree)
            except RecursionError:
                project.unparsed.add(f.rel)
                continue
            out += finder.uses
            f._tree = False  # its names and imports are kept, and thousands of trees would fill the memory
    return out


def word_lines(f: File, name: str) -> list[int]:
    if name not in f.text:
        return []
    pattern = re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")
    return [i for i, line in enumerate(f.lines, 1) if name in line and pattern.search(line)]
