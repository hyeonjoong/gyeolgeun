"""Invented projects and invented session files. The record shapes follow what Claude Code writes."""

import json

import pytest


class Fake:
    def __init__(self, home):
        self.dir = home / "shop"
        self.dir.mkdir()
        (self.dir / "pyproject.toml").write_text("[project]\nname = 'shop'\n", encoding="utf-8")
        self.file = home / "logs" / "abc123.jsonl"
        self.file.parent.mkdir()
        self.n = 0
        self.rows = {"": []}

    def put(self, rel, text):
        p = self.dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))

    def text(self, rel):
        return (self.dir / rel).read_bytes().decode("utf-8")

    def step(self, tool, given, output, extra=None, failed=False, agent=""):
        self.n += 1
        base = {"cwd": str(self.dir), "isSidechain": bool(agent)}
        rows = self.rows.setdefault(agent, [])
        use = {"type": "tool_use", "id": f"t{self.n}", "name": tool, "input": given}
        rows.append({**base, "type": "assistant", "timestamp": f"2026-12-30T00:{self.n:02}:00Z", "message": {"role": "assistant", "content": [use]}})
        result = {"type": "tool_result", "tool_use_id": f"t{self.n}", "content": output, "is_error": failed}
        row = {**base, "type": "user", "timestamp": f"2026-12-30T00:{self.n:02}:30Z", "message": {"role": "user", "content": [result]}}
        rows.append(row | ({"toolUseResult": extra} if extra else {}))

    def read(self, rel, start=1, stop=None, agent=""):
        lines = self.text(rel).splitlines()[start - 1 : stop]
        self.step("Read", {"file_path": str(self.dir / rel)}, "\n".join(f"{i:6}\t{x}" for i, x in enumerate(lines, start)), agent=agent)

    def edit(self, rel, old, new, agent="", original=True):
        was = self.text(rel)
        assert was.count(old) == 1
        self.put(rel, was.replace(old, new))
        extra = {"filePath": str(self.dir / rel), "originalFile": was} if original else None
        self.step("Edit", {"file_path": str(self.dir / rel), "old_string": old, "new_string": new}, "The file has been updated.", extra, agent=agent)

    def bash(self, command, output="", failed=False, extra=None, agent=""):
        self.step("Bash", {"command": command}, output, extra, failed, agent)

    def save(self):
        for agent, rows in self.rows.items():
            f = self.file if not agent else self.file.parent / self.file.stem / "subagents" / f"agent-{agent}.jsonl"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return self.file

    def check(self):
        from gyeolgeun.absent import check
        from gyeolgeun.session import load

        return check(load(self.save()))


PRICING = '''"""Prices."""

TAX = 0.1


def price(net):
    return net * (1 + TAX)


def label(net):
    return str(price(net))
'''


@pytest.fixture
def shop(tmp_path):
    s = Fake(tmp_path)
    s.put("shop/__init__.py", "")
    s.put("shop/pricing.py", PRICING)
    s.put("shop/cart.py", "from .pricing import price\n\n\ndef total(items):\n    return sum(price(i) for i in items)\n")
    s.put("shop/report.py", "from shop import pricing\n\n\ndef row(net):\n    return f'{pricing.price(net):.2f}'\n")
    s.put("tests/test_pricing.py", "from shop.pricing import price\n\n\ndef test_price():\n    assert price(100) == 110\n")
    return s


def places(findings):
    return sorted((f.kind, f.file, tuple(f.lines)) for f in findings)
