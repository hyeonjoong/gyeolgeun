"""Read a Claude Code session file: what was shown, what was changed, which tests ran."""

from __future__ import annotations

import fnmatch
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

EDITS = {"Edit", "MultiEdit", "Write"}
NUMBERED = re.compile(r"[ ]{0,12}(\d{1,9})(?:\t|\u2192)(.*)")
PREFIXED = re.compile(r"((?:[A-Za-z]:)?[^:]+):(?:\d{1,9}[:-])?(.*)")
CONTEXT = re.compile(r"([^:]{1,300}?\.\w{1,6})-\d{1,9}-(.*)")
LINE_NO = re.compile(r"\d{1,9}[:\-\t ](.*)")
IN_PLACE = re.compile(r"\b(?:sed|perl)\s+(?:-\w+\s+)?-\w*i")
MAX_LINE = 2000


class SessionError(Exception):
    pass


def key(path: str, cwd: str = "") -> str:
    """One spelling per file, whatever the session called it."""
    return os.path.normcase(os.path.realpath(os.path.join(cwd, os.path.expanduser(path))))


@dataclass
class Look:
    """The output of a search or a shell command. It counts for a line only when it shows that line of that file."""

    at: int
    who: str
    asked: str
    output: str
    plain: set[str] | None = None
    by_file: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    headers: set[str] = field(default_factory=set)

    def _index(self) -> set[str]:
        """Sort the output into lines, lines with a file name in front, and lines that are only a file name."""
        plain: set[str] = set()
        for raw in self.output.splitlines():
            raw = raw[:MAX_LINE]
            text = raw.strip()
            if not text:
                continue
            plain.add(text)
            if text[0] in "+-":
                plain.add(text[1:].strip())
            if m := LINE_NO.match(text):
                plain.add(m[1].strip())
            for m in (PREFIXED.match(raw), CONTEXT.match(raw)):
                if m:
                    shown = m[1].strip().replace("\\", "/")
                    self.by_file.setdefault(shown.rsplit("/", 1)[-1], []).append((shown, m[2].strip()))
            words = text.split()
            if len(words) <= 4:
                self.headers.update(w.replace("\\", "/").rsplit("/", 1)[-1] for w in words)
        return plain

    def lines(self) -> set[str]:
        """Every line in the output, also without a file name or line number in front of it."""
        if self.plain is None:
            self.plain = self._index()
        return self.plain.union(line for rows in self.by_file.values() for _, line in rows)

    def shows(self, path: str, text: str) -> bool:
        path = path.replace("\\", "/")
        name = path.rsplit("/", 1)[-1]
        for shown, line in self.by_file.get(name, ()):
            if line == text and ("/" + path).endswith("/" + shown.removeprefix("./").lstrip("/")):
                return True
        if text not in (self.plain or ()):
            return False
        if re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", self.asked) or name in self.headers:
            return True
        return any("*" in w and fnmatch.fnmatch(name, w.strip("\"'").rsplit("/", 1)[-1]) for w in self.asked.split())


@dataclass
class Change:
    at: int
    who: str
    pieces: list[tuple[str, str, bool]]
    original: str | None = None
    created: bool = False


@dataclass
class Run:
    """One run of tests or of a script."""

    at: int
    passed: bool
    family: str  # "py", "other", "any" or "script"
    targets: list[str]
    partial: bool


@dataclass
class Session:
    path: Path
    cwd: str = ""
    read: dict[str, dict[str, list[tuple[int, str]]]] = field(default_factory=dict)
    looks: list[Look] = field(default_factory=list)
    changes: dict[str, list[Change]] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    runs: list[Run] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    subagents: int = 0
    _by_line: dict[str, list[Look]] | None = None

    def saw(self, file: str, lines: list[str], at: int, who: str) -> None:
        have = self.read.setdefault(file, {})
        for line in lines:
            if t := line.strip():
                have.setdefault(t, []).append((at, who))

    def looks_with(self, text: str) -> list[Look]:
        if self._by_line is None:
            self._by_line = {}
            for k in self.looks:
                for line in k.lines():
                    self._by_line.setdefault(line, []).append(k)
        return self._by_line.get(text, [])

    def seen(self, file: str, text: str, before: int | None = None) -> tuple[str, str] | None:
        """How this line was seen, as (who, how), or None. The session itself wins over a subagent."""
        text = text.strip()
        found = [(who, "opened") for at, who in self.read.get(file, {}).get(text, ()) if before is None or at < before]
        if not any(who == "session" for who, _ in found):
            found += [(k.who, "shown by a search or command") for k in self.looks_with(text) if (before is None or k.at < before) and k.shows(self.names.get(file, file), text)]
        return min(found, key=lambda f: f[0] != "session") if found else None

    def opened(self, file: str) -> bool:
        return bool(self.read.get(file))


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(x["text"] for x in content if isinstance(x, dict) and isinstance(x.get("text"), str))
    return ""


def _hunks(patch: object) -> list[tuple[str, str, bool]]:
    out = []
    for h in patch if isinstance(patch, list) else []:
        lines = h.get("lines") if isinstance(h, dict) else None
        if isinstance(lines, list) and all(isinstance(x, str) for x in lines):
            lines = [x for x in lines if not x.startswith("\\")]
            out.append(("\n".join(x[1:] for x in lines if x[:1] != "+"), "\n".join(x[1:] for x in lines if x[:1] != "-"), False))
    return out


def _added(patch: object) -> list[str]:
    """Lines that an edit wrote. The lines around them are in the record, but nothing shows that the session saw them."""
    return [x[1:] for h in patch if isinstance(h, dict) for x in h.get("lines") or [] if isinstance(x, str) and x[:1] == "+"] if isinstance(patch, list) else []


SPLIT = re.compile(r"\n|;|&&|\|\|?")
WRAPPERS = {"uv", "poetry", "pdm", "hatch", "run", "npx", "pnpx", "bunx", "exec", "env", "time", "command", "-P", "-u", "-I", "-B"}
OTHER_TESTS = {"jest", "vitest", "mocha", "rspec", "phpunit", "ctest"}
WITH_TEST = {"npm", "pnpm", "yarn", "bun", "go", "cargo", "make", "mvn", "gradle", "gradlew", "dotnet", "deno", "swift"}
SELECT = ("-k", "-m", "--lf", "--last-failed", "--ff", "--ignore", "--deselect", "--co", "--collect-only", "--version", "--help", "-h", "-t", "-run", "--run", "--grep")


def runs(command: str, output: str, failed: bool, at: int) -> list[Run]:
    """Test runs and script runs in a shell line. A pass has to be visible in the output when the exit code can be hidden."""
    parts = [p.split() for p in SPLIT.split(command[:20000]) if p.strip()]
    hidden = any(p[0] not in ("cd", "export", "source", ".") for p in parts[:-1])
    out = []
    for words in parts:
        while words and (words[0] in WRAPPERS or re.match(r"\w+=", words[0])):
            words = words[1:]
        if len(words) > 2 and words[0] == "timeout":
            words = words[2:]
        if not words:
            continue
        prog, args = words[0].strip("\"'").replace("\\", "/").rsplit("/", 1)[-1], words[1:]
        python = bool(re.fullmatch(r"python[\d.]*(\.exe)?", prog))
        if python:
            while args and args[0] in ("-P", "-u", "-I", "-B"):
                args = args[1:]
            if args[:1] == ["-m"] and len(args) > 1:
                prog, args = args[1], args[2:]
        args = [a.strip("\"'") for a in args if not re.match(r"\d?>|&", a)]
        names = [a for a in args if not a.startswith("-")]
        if prog in ("pytest", "py.test", "unittest", "tox", "nox"):
            bad = re.search(r"\b[1-9]\d{0,8} (?:failed|errors?)\b|^FAILED\b", output, re.M)
            good = re.search(r"\b[1-9]\d{0,8} passed\b|^OK\b", output, re.M)
            passed = not bad and (bool(good) or (not failed and not hidden and "no tests ran" not in output))
            if not bad and not good and (failed or hidden or "no tests ran" in output):
                continue  # nothing shows that a test ran: a missing pytest, or the word in a commit message
            targets = [a.split("::")[0] for a in names if "/" in a or a.endswith(".py") or "::" in a or prog != "pytest" and "." in a]
            if prog in ("pytest", "py.test") and not targets:
                targets = [a for a in names if a in ("tests", "test")]
            if prog == "unittest":
                targets = [t if t.endswith(".py") else t.replace(".", "/") + ".py" for t in targets]
            partial = any(a == s or a.startswith(s + "=") for a in args for s in SELECT) or any("::" in a for a in names)
            out.append(Run(at, passed, "py", targets, partial))
        elif prog in OTHER_TESTS or prog in WITH_TEST and any(a == "test" or a.startswith("test:") for a in args[:2]):
            if failed and re.search(r"command not found|not recognized as|No such file|[Mm]issing script", output[:20000]):
                continue
            targets = [a for a in names if re.search(r"[./]", a) and "..." not in a]
            partial = any(a == s or a.startswith(s + "=") for a in args for s in SELECT)
            out.append(Run(at, not failed and not hidden, "any" if prog == "make" else "other", targets, partial))
        elif names and (python or prog in ("node", "ruby", "php", "bash", "sh", "tsx", "ts-node")) and args[0] == names[0]:
            out.append(Run(at, not failed and not hidden and "Traceback (most recent call last)" not in output, "script", names[:1], False))
    return out


def _records(path: Path, who: str) -> list[tuple[str, str, dict]]:
    out, stamp = [], ""
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(d, dict):
                    t = d.get("timestamp")
                    stamp = t if isinstance(t, str) else stamp
                    out.append((stamp, "subagent" if d.get("isSidechain") else who, d))
    except OSError as e:
        raise SessionError(f"cannot read {path}: {e.strerror}") from e
    return out


def load(path: Path) -> Session:
    s = Session(path)
    records = _records(path, "session")
    if not any("message" in d for _, _, d in records):
        raise SessionError(f"{path} has no messages of a Claude Code session in it")
    sub = path.parent / path.stem / "subagents"
    for f in sorted(sub.rglob("*.jsonl")) if sub.is_dir() else []:
        s.subagents += 1
        records += _records(f, "subagent")
    records.sort(key=lambda r: r[0])  # stable, so records without a time keep their place
    calls: dict[str, tuple[int, str, dict]] = {}
    blind = 0
    for at, (_, who, d) in enumerate(records):
        cwd = d["cwd"] if isinstance(d.get("cwd"), str) else s.cwd
        s.cwd = s.cwd or cwd
        _attached(s, d, at, who, cwd)
        message = d.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        for x in content if isinstance(content, list) else []:
            if not isinstance(x, dict):
                continue
            if x.get("type") == "tool_use" and isinstance(x.get("input"), dict):
                calls[str(x.get("id"))] = (at, str(x.get("name")), x["input"])
            elif x.get("type") == "tool_result" and str(x.get("tool_use_id")) in calls:
                began, tool, given = calls.pop(str(x.get("tool_use_id")))
                blind += _result(s, at, began, who, cwd, tool, given, x, d.get("toolUseResult"))
    if blind:
        s.notes.append(f"{blind} shell command(s) edited files in place without a recorded difference. Those changes are not in this report.")
    return s


def _attached(s: Session, d: dict, at: int, who: str, cwd: str) -> None:
    a = d.get("attachment")
    file = a.get("content") if isinstance(a, dict) and a.get("type") == "file" else None
    file = file.get("file") if isinstance(file, dict) else None
    if isinstance(file, dict) and isinstance(file.get("filePath"), str) and isinstance(file.get("content"), str):
        k = key(file["filePath"], cwd)
        s.names.setdefault(k, file["filePath"])
        s.saw(k, file["content"].splitlines(), at, who)


def _result(s: Session, at: int, began: int, who: str, cwd: str, tool: str, given: dict, x: dict, extra: object) -> int:
    """Take in one tool result. Returns 1 for a shell edit whose content is unknown."""
    output, failed = _text(x.get("content")), bool(x.get("is_error"))
    extra = extra if isinstance(extra, dict) else {}
    path = given.get("file_path") or given.get("notebook_path")
    if isinstance(path, str) and tool in EDITS | {"Read"}:
        k = key(path, cwd)
        s.names.setdefault(k, os.path.join(cwd, path))
        if failed:
            return 0
        if tool == "Read":
            s.saw(k, [m[2] for line in output.splitlines() if (m := NUMBERED.match(line))], at, who)
            return 0
        original = extra.get("originalFile")
        if tool == "Write":
            text = str(given.get("content", ""))
            created = extra.get("type") == "create" or "created successfully" in output[:400]
            pieces = [(original or "", text, False)]
        else:
            created = False
            rows = given.get("edits") if tool == "MultiEdit" else [given]
            pieces = [(str(e.get("old_string", "")), str(e.get("new_string", "")), bool(e.get("replace_all"))) for e in rows or [] if isinstance(e, dict)]
        _changed(s, k, Change(at, who, pieces, original if isinstance(original, str) else None, created), _added(extra.get("structuredPatch")))
        s.saw(k, [m[2] for line in output.splitlines() if (m := NUMBERED.match(line))], at, who)  # some versions answer with the lines around the edit
        return 0
    asked = str(given.get("command", "")) if tool == "Bash" else json.dumps(given, ensure_ascii=False).replace("\\\\", "/")
    s.looks.append(Look(at, who, asked, output))
    if tool != "Bash":
        return 0
    command = str(given.get("command", ""))
    s.runs += runs(command, output, failed, began)
    diff = extra.get("bashEditDiff")
    if not isinstance(diff, dict):
        return int(not failed and bool(IN_PLACE.search(command[:20000])))
    for f in diff.get("files") or []:
        if isinstance(f, dict) and isinstance(f.get("filePath"), str):
            k = key(f["filePath"], cwd)
            s.names.setdefault(k, os.path.join(cwd, f["filePath"]))
            if pieces := _hunks(f.get("hunks")):
                _changed(s, k, Change(at, who, pieces, None, bool(f.get("created"))), _added(f.get("hunks")), written=False)
    return 0


def _changed(s: Session, k: str, c: Change, added: list[str], written: bool = True) -> None:
    have = s.read.get(k, {})
    for old, new, _ in c.pieces if written else []:
        # A line that was seen and then edited in the middle is still a seen line.
        if old and "\n" not in old:
            s.saw(k, [t.replace(old, new) for t in list(have) if old in t], c.at, c.who)
        s.saw(k, new.splitlines(), c.at, c.who)
    s.saw(k, added, c.at, c.who)
    s.changes.setdefault(k, []).append(c)


def before(changes: list[Change], now: str) -> str | None:
    """The file as it was before the first change, or None when that cannot be worked out."""
    first = changes[0]
    if first.original is not None:
        return first.original
    if first.created:
        return ""
    text = now
    for c in reversed(changes):
        if c.original is not None:
            text = c.original
            continue
        for old, new, every in reversed(c.pieces):
            if new and new in text:
                text = text.replace(new, old) if every else text.replace(new, old, 1)
            else:
                return None
    return text


def home() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"


def find(name: str) -> Path:
    p = Path(name).expanduser()
    if p.is_file():
        return p
    if re.fullmatch(r"[\w-]+", name):
        hits = sorted(home().glob(f"*/{name}*.jsonl"))
        if len(hits) == 1:
            return hits[0]
        if hits:
            raise SessionError(f"{len(hits)} sessions start with {name}. Give more of the id.")
    raise SessionError(f"no session file or session id {name}")


def last(folder: Path) -> Path:
    where = home() / re.sub(r"[^A-Za-z0-9]", "-", str(folder.resolve()))
    files = sorted(where.glob("*.jsonl"), key=lambda f: f.stat().st_mtime)
    if not files:
        raise SessionError(f"no Claude Code session was found for {folder.resolve()}. Run this in the folder where the session was started, or name a session file.")
    return files[-1]
