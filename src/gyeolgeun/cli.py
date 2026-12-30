"""Command line and Stop hook."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import threading
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .absent import Finding, Report, TooSlow, check
from .session import SessionError, find, last, load

HOOK_SECONDS = 5.0
TITLES = {
    "caller": "Places that use what changed",
    "unread part": "Edits that rely on an unread part of the file",
    "implementation": "Other implementations of the same method",
    "test": "Tests that were neither read nor run after the change",
    "document": "Documents and settings that mention the name",
}


def plain(text: str) -> str:
    """Text from a project, safe to print on one terminal line."""
    return "".join(c if c.isprintable() else "?" for c in text)


def count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def where(f: Finding) -> str:
    return plain(f"{f.file}:{', '.join(map(str, f.lines[:6]))}{' and more' if len(f.lines) > 6 else ''}")


def tick(text: str) -> str:
    """Inline code in Markdown, also when the text has backticks in it."""
    fence = "`" * (max((len(m) for m in re.findall("`+", text)), default=0) + 1)
    return f"{fence} {text} {fence}" if "`" in text else f"`{text}`"


CANNOT_SEE = ("calls through getattr, a variable or a framework, other projects that use this one, "
              "and files changed by a script or by commands such as mv, rm and git checkout.")


def as_text(r: Report, md: bool = False) -> str:
    out = [("# " if md else "") + f"gyeolgeun, session {plain(r.session)}", ""]
    if not r.changed:
        out.append(f"{count(len(r.files), 'file')} changed. No changed function, constant or setting that something else could use was found.")
    else:
        found = f"{count(len(r.missing), 'place')} not looked at" if r.missing else "Nothing was missed that this tool can find"
        out.append(f"{count(len(r.files), 'file')} changed, {count(len(r.changed), 'changed name')}. {found}, {len(r.covered)} covered.")
    for kind, title in TITLES.items():
        rows = [f for f in r.missing if f.kind == kind]
        if not rows:
            continue
        out += ["", ("## " if md else "") + title, *([""] if md else [])]
        for f in rows:
            text = plain(f.text)[:160]
            maybe = f" Maybe: {f.maybe}." if f.maybe else ""
            out.append(f"- {tick(where(f)) if md else where(f)}  {tick(text) if md and text else text}".rstrip())
            out.append(f"  {tick(plain(f.changed)) if md else plain(f.changed)}. {f.why}{maybe}")
            out.append(f"  Seen: {f.status}.")
    if r.covered:
        out += ["", ("## " if md else "") + "Covered", *([""] if md else [])]
        for f in r.covered[:30]:
            out.append(f"- {tick(where(f)) if md else where(f)}  {f.kind}, {plain(f.name)}: {plain(f.status)}")
        if len(r.covered) > 30:
            out.append(f"- and {len(r.covered) - 30} more, see --json")
    if r.notes:
        out += ["", ("## " if md else "") + "Notes", *([""] if md else []), *(f"- {plain(n)}" for n in r.notes)]
    if r.changed:
        out += ["", f"This tool cannot see: {CANNOT_SEE}"]
    return "\n".join(out) + "\n"


def as_json(r: Report) -> str:
    drop = {"old", "new", "at"}
    return json.dumps({
        "session": r.session, "files": r.files,
        "changed": [{k: getattr(c, k) for k in c.__dataclass_fields__ if k not in drop} for c in r.changed],
        "missing": [asdict(f) for f in r.missing], "covered": [asdict(f) for f in r.covered], "notes": r.notes, "cannot_see": CANNOT_SEE,
    }, ensure_ascii=False, indent=2) + "\n"


def _memory(session: str) -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "gyeolgeun"
    return base / (hashlib.sha256(session.encode()).hexdigest()[:24] + ".json")


def answer(d: dict) -> dict:
    """The reply to one Stop event. Each caller is named once per session, at most three at a time."""
    if d.get("hook_event_name") != "Stop" or d.get("stop_hook_active") or not d.get("transcript_path"):
        return {}
    try:
        r = check(load(Path(str(d["transcript_path"]))), limit=HOOK_SECONDS - 1)
    except (SessionError, TooSlow):
        return {}
    memory = _memory(str(d.get("session_id") or d["transcript_path"]))
    try:
        named = json.loads(memory.read_text(encoding="utf-8"))
        named = [n for n in named if isinstance(n, str)] if isinstance(named, list) else []
    except (OSError, ValueError):
        named = []
    rows = [f for f in r.missing if f.kind == "caller" and not f.maybe and f"{f.name}|{f.file}" not in named]
    if not rows:
        return {}
    show = rows[:3]
    try:
        memory.parent.mkdir(parents=True, exist_ok=True)
        memory.write_text(json.dumps(named + [f"{f.name}|{f.file}" for f in show]), encoding="utf-8")
    except OSError:
        return {}  # without a memory the same place would be named again and again
    lines = [f"- {where(f)}: {plain(f.changed)}. {f.why}" for f in show]
    more = f"\n{count(len(rows) - 3, 'more place')} like this: gyeolgeun check --last" if len(rows) > 3 else ""
    return {"decision": "block", "reason": "gyeolgeun: these places use code that was changed in this session, and they were never looked at. "
            "Open them, and fix them only if the change affects them.\n" + "\n".join(lines) + more}


def hook() -> int:
    threading.Timer(HOOK_SECONDS, lambda: os._exit(0)).start()  # over time: say nothing, stop nothing
    try:
        d = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        out = answer(d) if isinstance(d, dict) else {}
        if out:
            sys.stdout.buffer.write((json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8"))
            sys.stdout.buffer.flush()
    except Exception:  # a report is never worth disturbing the session
        pass
    os._exit(0)


def hook_settings() -> dict:
    # -P keeps Python from importing files of the project it runs in, such as a planted json.py.
    command = f'"{sys.executable}" -P -m gyeolgeun hook'
    return {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command, "timeout": 10}]}]}}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="gyeolgeun", description="List what a Claude Code session changed code for but never looked at.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="do", required=True)
    c = sub.add_parser("check", help="compare a session's changes with what it had seen")
    c.add_argument("session", nargs="?", help="session file (.jsonl) or session id")
    c.add_argument("--last", action="store_true", help="the newest session of this folder")
    c.add_argument("--root", type=Path, help="project folder (default: found from the changed files)")
    form = c.add_mutually_exclusive_group()
    form.add_argument("--json", action="store_true")
    form.add_argument("--markdown", action="store_true")
    h = sub.add_parser("hook", help="answer a Stop hook on standard input")
    h.add_argument("--settings", action="store_true", help="print the lines for .claude/settings.local.json and stop")
    a = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    if a.do == "hook":
        if a.settings:
            print(json.dumps(hook_settings(), indent=2, ensure_ascii=False))
            return 0
        return hook()
    if bool(a.session) == a.last:
        print("gyeolgeun: name one session, or use --last", file=sys.stderr)
        return 2
    if a.root and not a.root.is_dir():
        print(f"gyeolgeun: {a.root} is not a folder", file=sys.stderr)
        return 2
    try:
        r = check(load(last(Path.cwd()) if a.last else find(a.session)), a.root)
    except SessionError as e:
        print(f"gyeolgeun: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(as_json(r) if a.json else as_text(r, a.markdown))
    return 1 if r.missing else 0
