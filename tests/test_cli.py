import json
import os
import subprocess
import sys

import pytest

from gyeolgeun.cli import as_text, hook_settings, main, tick
from gyeolgeun.session import runs

NEW = ("def price(net):", "def price(net, country):")

REPORT = """gyeolgeun, session abc123

1 file changed, 1 changed name. 3 places not looked at, 1 covered.

Places that use what changed
- shop/cart.py:5  return sum(price(i) for i in items)
  price() in shop/pricing.py has new parameters. This call no longer fits the parameters.
  Seen: never opened, and no search showed this line.
- shop/report.py:5  return f'{pricing.price(net):.2f}'
  price() in shop/pricing.py has new parameters. This call no longer fits the parameters.
  Seen: never opened, and no search showed this line.

Tests that were neither read nor run after the change
- tests/test_pricing.py:5  assert price(100) == 110
  price() in shop/pricing.py has new parameters. It tests the changed code and was neither read nor run after the change.
  Seen: never opened, and no search showed this line.

Covered
- shop/pricing.py:11  caller, price: opened, but this call no longer fits the parameters

This tool cannot see: calls through getattr, a variable or a framework, other projects that use this one, and files changed by a script or by commands such as mv, rm and git checkout.
"""


@pytest.fixture
def changed(shop):
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", *NEW)
    return shop


def test_the_whole_report(changed, capsys):
    assert main(["check", str(changed.save())]) == 1
    assert capsys.readouterr().out == REPORT


def test_json_and_markdown(changed, capsys):
    f = str(changed.save())
    main(["check", f, "--json"])
    d = json.loads(capsys.readouterr().out)
    assert [(m["file"], m["lines"], m["breaks"]) for m in d["missing"]] == [("shop/cart.py", [5], True), ("shop/report.py", [5], True), ("tests/test_pricing.py", [5], True)]
    assert d["changed"] == [{"file": "shop/pricing.py", "name": "price", "what": "parameters", "kind": "function"}]
    main(["check", f, "--markdown"])
    out = capsys.readouterr().out
    assert "## Places that use what changed\n\n- `shop/cart.py:5`  `return sum(price(i) for i in items)`\n" in out
    assert tick("a `b` c") == "`` a `b` c ``"


def test_last_and_id(changed, capsys, monkeypatch, tmp_path):
    import re

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "conf"))
    monkeypatch.chdir(changed.dir)
    assert main(["check", "--last"]) == 2
    assert "no Claude Code session was found" in capsys.readouterr().err
    d = tmp_path / "conf" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(changed.dir.resolve()))
    d.mkdir(parents=True)
    (d / "abc123.jsonl").write_bytes(changed.save().read_bytes())
    for how in (["--last"], ["abc1"]):
        assert main(["check", *how]) == 1
        assert capsys.readouterr().out == REPORT


@pytest.mark.parametrize("content", ["", "not json\n", "[1]\n", '{"a": 1}\n'])
def test_a_file_that_is_no_session(content, tmp_path, capsys):
    f = tmp_path / "x.jsonl"
    f.write_text(content, encoding="utf-8")
    assert main(["check", str(f)]) == 2
    assert "has no messages" in capsys.readouterr().err


def test_control_characters_do_not_reach_the_terminal(changed):
    r = changed.check()
    r.missing[0].text = "x\x1b[31m\ny"
    assert "x?[31m?y" in as_text(r)


def hook(shop, tmp_path, cwd=None, **more):
    event = {"hook_event_name": "Stop", "session_id": "s1", "transcript_path": str(shop.save()), "stop_hook_active": False, **more}
    env = {**os.environ, "XDG_CACHE_HOME": str(tmp_path / "cache")}
    command = [sys.executable, "-P", "-m", "gyeolgeun", "hook"]
    done = subprocess.run(command, input=json.dumps(event).encode(), capture_output=True, env=env, cwd=cwd or shop.dir, timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout.decode("utf-8")


def test_hook_names_at_most_three_callers_and_each_once(changed, tmp_path):
    for i in "ab":
        changed.put(f"shop/z{i}.py", "from shop.pricing import price\n\nprice(1)\n")
    assert hook(changed, tmp_path, stop_hook_active=True) == ""
    first = json.loads(hook(changed, tmp_path))
    assert first["decision"] == "block"
    assert [x.split(":")[0] for x in first["reason"].splitlines()[1:4]] == ["- shop/cart.py", "- shop/report.py", "- shop/za.py"]
    assert first["reason"].splitlines()[4] == "1 more place like this: gyeolgeun check --last"
    assert "shop/zb.py:3" in json.loads(hook(changed, tmp_path))["reason"]
    assert hook(changed, tmp_path) == ""


def test_hook_does_not_run_files_of_the_project(changed, tmp_path):
    (changed.dir / "json.py").write_text("raise SystemExit('planted')\n", encoding="utf-8")
    assert "shop/cart.py" in hook(changed, tmp_path)
    assert " -P -m gyeolgeun hook" in hook_settings()["hooks"]["Stop"][0]["hooks"][0]["command"]


def test_hook_is_quiet_when_nothing_is_missing_or_it_is_too_slow(shop, tmp_path, monkeypatch):
    shop.read("shop/pricing.py")
    assert hook(shop, tmp_path) == ""
    from gyeolgeun import cli

    shop.edit("shop/pricing.py", *NEW)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(cli, "HOOK_SECONDS", 0.5)  # the limit is one second less, so it is already over
    assert cli.answer({"hook_event_name": "Stop", "session_id": "s", "transcript_path": str(shop.save())}) == {}


@pytest.mark.parametrize(
    "command, output, failed, want",
    [
        ("pytest -q", "3 passed in 1s", False, [("py", True, [], False)]),
        ("cd a && python3 -m pytest tests/test_a.py | tail", "3 passed", False, [("py", True, ["tests/test_a.py"], False)]),
        ("pytest | tail", "no summary here", False, []),
        ("pytest", "1 failed, 3 passed", True, [("py", False, [], False)]),
        ("pytest", "3 passed, 1 error", True, [("py", False, [], False)]),
        ("uv run pytest tests/test_a.py::test_x", "1 passed", False, [("py", True, ["tests/test_a.py"], True)]),
        ("python -m unittest tests.test_a", "Ran 2 tests\n\nOK", False, [("py", True, ["tests/test_a.py"], False)]),
        ("npm test", "ok", False, [("other", True, [], False)]),
        ("npm test | tail", "ok", False, [("other", False, [], False)]),
        ("go test ./...", "ok", False, [("other", True, [], False)]),
        ("python app.py", "", False, [("script", True, ["app.py"], False)]),
        ("pip install pytest", "", False, []),
        ("grep -rn pytest .", "", False, []),
        ("echo pytest", "3 passed", False, []),
    ],
)
def test_runs(command, output, failed, want):
    assert [(r.family, r.passed, r.targets, r.partial) for r in runs(command, output, failed, 1)] == want


def test_hook_is_silent_on_an_error():
    for text in (b"", b"not json", b"[1]", b'{"hook_event_name": "Stop", "transcript_path": "missing"}'):
        done = subprocess.run([sys.executable, "-P", "-m", "gyeolgeun", "hook"], input=text, capture_output=True, timeout=30)
        assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")


def test_hook_stops_itself_when_the_time_is_over():
    code = "import time, gyeolgeun.cli as c\nc.HOOK_SECONDS = 0.3\nc.answer = lambda d: time.sleep(25)\nc.hook()"
    done = subprocess.run([sys.executable, "-P", "-c", code], input=b"{}", capture_output=True, timeout=20)
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")
