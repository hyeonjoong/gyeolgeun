from conftest import places

NEW = ("def price(net):\n    return net * (1 + TAX)", "def price(net, country):\n    return net * (1 + TAX)")
BODY = ("return net * (1 + TAX)", "return round(net * (1 + TAX), 2)")
CART, REPORT = ("caller", "shop/cart.py", (5,)), ("caller", "shop/report.py", (5,))
SAME, TEST = ("caller", "shop/pricing.py", (11,)), ("test", "tests/test_pricing.py", (5,))


def test_unopened_callers_and_test(shop):
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", *NEW)
    r = shop.check()
    assert places(r.missing) == [CART, REPORT, TEST]
    assert places(r.covered) == [SAME]  # line 11 was read, but it is broken now
    assert r.covered[0].status == "opened, but this call no longer fits the parameters"
    assert all(f.breaks for f in r.missing)
    assert [c.said for c in r.changed] == ["price() in shop/pricing.py has new parameters"]


def test_optional_parameter_still_fits(shop):
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", "def price(net):", "def price(net, country='KR'):")
    r = shop.check()
    assert [f.breaks for f in r.missing] == [False] * 3
    assert r.missing[0].why == "The call still fits, but a parameter or default changed."


def test_reading_everything_is_quiet(shop):
    for f in ("shop/pricing.py", "shop/cart.py", "shop/report.py", "tests/test_pricing.py"):
        shop.read(f)
    shop.edit("shop/pricing.py", *BODY)
    r = shop.check()
    assert r.missing == [] and places(r.covered) == [CART, SAME, REPORT, TEST]


def test_a_search_that_showed_the_line_counts(shop):
    shop.read("shop/pricing.py")
    out = "shop/cart.py:5:    return sum(price(i) for i in items)\n./shop/report.py:5:    return f'{pricing.price(net):.2f}'\ntests/test_pricing.py:5:    assert price(100) == 110"
    shop.bash("grep -rn 'price(' .", out)
    shop.edit("shop/pricing.py", *BODY)
    assert shop.check().missing == []


def test_a_search_that_listed_only_file_names_does_not_count(shop):
    shop.read("shop/pricing.py")
    shop.bash("grep -rl 'price(' .", "shop/cart.py\nshop/report.py\ntests/test_pricing.py")
    shop.edit("shop/pricing.py", *BODY)
    assert places(shop.check().missing) == [CART, REPORT, TEST]


def test_the_same_line_in_another_file_does_not_count(shop):
    shop.put("shop/other.py", shop.text("shop/cart.py"))
    shop.read("shop/pricing.py")
    shop.bash("cat shop/cart.py", shop.text("shop/cart.py"))
    shop.bash("grep -n price shop/report.py", "1:from shop import pricing\n5:    return f'{pricing.price(net):.2f}'")
    shop.edit("shop/pricing.py", *BODY)
    assert places(shop.check().missing) == [("caller", "shop/other.py", (5,)), TEST]


def test_half_opened_file(shop):
    shop.read("shop/pricing.py")
    shop.read("shop/cart.py", 1, 3)
    shop.edit("shop/pricing.py", *BODY)
    f = next(f for f in shop.check().missing if f.file == "shop/cart.py")
    assert f.status == "the file was opened, but not this place"


def test_passing_run_reaches_only_what_the_tests_import(shop):
    shop.put("tests/test_cart.py", "from shop.cart import total\n\n\ndef test_total():\n    assert total([100]) == 110\n")
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", *BODY)
    shop.bash("python -m pytest -q 2>&1 | tail -3", "2 passed in 0.02s")
    r = shop.check()
    assert places(r.missing) == [REPORT]
    assert next(f.status for f in r.covered if f.file == "shop/cart.py") == "tests/test_cart.py imports it and passed after the change"


def test_run_before_the_change_or_failing_or_selected_does_not_cover(shop):
    shop.put("tests/test_cart.py", "from shop.cart import total\n")
    shop.read("shop/pricing.py")
    shop.bash("pytest -q", "2 passed in 0.02s")
    shop.edit("shop/pricing.py", *BODY)
    shop.bash("pytest -q -k label", "1 passed in 0.02s")
    assert places(shop.check().missing) == [CART, REPORT, TEST]
    shop.bash("pytest -q", "1 failed, 1 passed in 0.02s", failed=True)
    r = shop.check()
    assert places(r.missing) == [CART, REPORT]
    assert next(f.status for f in r.covered if f.kind == "test") == "it ran after the change, and that run did not pass"


def test_constant(shop):
    shop.put("shop/invoice.py", "from shop.pricing import TAX as RATE\n\nprint(RATE)\n")
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", "TAX = 0.1", "TAX = 0.2")
    r = shop.check()
    assert places(r.missing) == [("caller", "shop/invoice.py", (3,))]
    assert r.missing[0].changed == "TAX in shop/pricing.py has a new value"


def test_removed_name_breaks_the_import(shop):
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", "def label(net):", "def caption(net):")
    shop.put("shop/page.py", "from shop.pricing import label\n\nprint(label(3))\n")
    r = shop.check()
    assert places(r.missing) == [("caller", "shop/page.py", (1, 3))]
    assert r.missing[0].why == "It uses a name that is no longer there."


def test_unrelated_names_are_left_alone(shop):
    shop.put("shop/other.py", "def price(x):\n    return x\n\n\ndef f(price):\n    return price(1)\n\n\nprint(price(2))\n")
    shop.put("shop/local.py", "from shop.pricing import price\n\n\ndef f(price):\n    return price(1)\n")
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", *NEW)
    assert not {"shop/other.py", "shop/local.py"} & {f.file for f in shop.check().missing}


def test_name_passed_on_by_the_package(shop):
    shop.put("shop/__init__.py", "from .pricing import price\n")
    shop.put("main.py", "import shop\n\nshop.price(1)\n")
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", *NEW)
    assert ("caller", "main.py", (3,)) in places(shop.check().missing)


def test_comment_docstring_and_annotation_are_no_change(shop):
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", "def price(net):\n", 'def price(net: float) -> float:\n    """Price with tax."""\n    # rounded elsewhere\n')
    r = shop.check()
    assert (r.changed, r.missing, r.files) == ([], [], ["shop/pricing.py"])


def test_methods_and_other_implementations(shop):
    shop.put("shop/store.py", "class Store:\n    def save(self, x):\n        raise NotImplementedError\n\n\nclass Disk(Store):\n    def save(self, x):\n        return x\n")
    shop.put("shop/cloud.py", "from shop.store import Store\n\n\nclass Cloud(Store):\n    def save(self, x):\n        return x\n")
    shop.put("shop/use.py", "from shop.store import Disk\n\nd = Disk()\nd.save(1)\n\n\ndef go(thing):\n    thing.save(2)\n")
    shop.put("shop/guess.py", "def go(thing):\n    thing.save(2)\n")
    shop.read("shop/store.py")
    shop.edit("shop/store.py", "    def save(self, x):\n        return x", "    def save(self, x, mode):\n        return x")
    r = shop.check()
    assert places(r.missing) == [("caller", "shop/guess.py", (2,)), ("caller", "shop/use.py", (4,)), ("implementation", "shop/cloud.py", (5,))]
    assert {f.file: f.maybe for f in r.missing if f.kind == "caller"} == {"shop/use.py": "", "shop/guess.py": "matched by method name only"}
    assert next(f for f in r.missing if f.file == "shop/use.py").breaks


def test_edit_that_relies_on_an_unread_part(shop):
    shop.read("shop/pricing.py", 1, 7)
    shop.edit("shop/pricing.py", "return net * (1 + TAX)", "return float(label(net)) + TAX")
    r = shop.check()
    row = next(f for f in r.missing if f.kind == "unread part")
    assert (row.name, row.lines, row.text) == ("label", [10], "def label(net):")
    assert [f.name for f in r.missing if f.kind == "unread part"] == ["label"]  # TAX was read


def test_unread_part_that_was_read_later(shop):
    shop.read("shop/pricing.py", 1, 7)
    shop.edit("shop/pricing.py", "return net * (1 + TAX)", "return float(label(net)) + TAX")
    shop.read("shop/pricing.py")
    row = next(f for f in shop.check().covered if f.kind == "unread part")
    assert row.status == "opened, but after the edit"


def test_documents_and_settings(shop):
    shop.put("docs/use.md", "Call `price(net)` for the price of an item.\nThe price is high.\n")
    shop.put("CHANGELOG.md", "Added `price(net)`.\n")
    shop.put("tasks.toml", "run = 'shop.pricing:price'\n")
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", *NEW)
    assert places(f for f in shop.check().missing if f.kind == "document") == [("document", "docs/use.md", (1,)), ("document", "tasks.toml", (1,))]


def test_changed_setting_and_data_file(shop):
    shop.put("conf.yaml", "retry_limit: 3\nname: shop\n")
    shop.put("rates.csv", "a,1\n")
    shop.put("shop/net.py", "def f(conf):\n    return conf['retry_limit'], conf['name']\n\n\nopen('rates.csv')\n")
    for f, old, new in (("conf.yaml", "retry_limit: 3\nname: shop", "retry_limit: 5\nname: store"), ("rates.csv", "a,1", "a,2")):
        shop.read(f)
        shop.edit(f, old, new)
    r = shop.check()
    assert [(f.file, f.lines, f.name) for f in r.missing] == [("shop/net.py", [2], "retry_limit"), ("shop/net.py", [5], "rates.csv")]


def test_other_language_by_word_search(shop):
    shop.put("web/price.ts", "export function price(net: number) {\n  return net * 1.1;\n}\n\nexport const LIMIT = 3;\n")
    shop.put("web/cart.ts", "import { price } from './price';\nconst priceless = 1;\nconsole.log(price(2));\n")
    shop.read("web/price.ts")
    shop.edit("web/price.ts", "price(net: number)", "price(net: number, country: string)")
    r = shop.check()
    assert places(r.missing) == [("caller", "web/cart.ts", (1, 3))]
    assert r.missing[0].maybe == "matched by word search"
    assert any("searched word by word" in n for n in r.notes)


def test_subagent_reading_is_said(shop):
    shop.read("shop/pricing.py")
    for f in ("shop/cart.py", "shop/report.py", "tests/test_pricing.py"):
        shop.read(f, agent="one")
    shop.edit("shop/pricing.py", *BODY)
    r = shop.check()
    assert r.missing == []
    assert next(f.status for f in r.covered if f.file == "shop/cart.py") == "opened (by a subagent only)"


def test_subagent_edits_are_checked_without_the_original_text(shop):
    shop.bash("ls")
    shop.read("shop/pricing.py", agent="one")
    shop.edit("shop/pricing.py", *BODY, agent="one", original=False)
    assert places(shop.check().missing) == [CART, REPORT, TEST]


def test_caller_fixed_in_the_middle_of_a_line_is_seen(shop):
    shop.read("shop/pricing.py")
    shop.read("shop/cart.py")
    shop.edit("shop/pricing.py", *NEW)
    shop.edit("shop/cart.py", "price(i)", "price(i, 'KR')")
    assert "shop/cart.py" not in {f.file for f in shop.check().missing if f.kind == "caller"}


def test_shell_edit_with_and_without_a_recorded_difference(shop):
    shop.read("shop/pricing.py")
    shop.put("shop/pricing.py", shop.text("shop/pricing.py").replace("TAX = 0.1", "TAX = 0.2"))
    shop.bash("sed -i '' 's/0.1/0.2/' shop/pricing.py")
    r = shop.check()
    assert (r.changed, len(r.notes)) == ([], 1)
    assert r.notes[0].startswith("1 shell command(s) edited files in place without a recorded difference.")
    hunk = {"lines": [" ", "-TAX = 0.1", "+TAX = 0.2", " "], "oldStart": 2, "newStart": 2, "oldLines": 3, "newLines": 3}
    shop.bash("sed -i '' 's/0.1/0.2/' shop/pricing.py", extra={"bashEditDiff": {"files": [{"filePath": str(shop.dir / "shop/pricing.py"), "hunks": [hunk]}]}})
    assert [c.name for c in shop.check().changed] == ["TAX"]


def test_failed_edit_and_reverted_edit_give_nothing(shop):
    shop.read("shop/pricing.py")
    shop.step("Edit", {"file_path": str(shop.dir / "shop/pricing.py"), "old_string": "x", "new_string": "y"}, "not found", failed=True)
    shop.edit("shop/pricing.py", *BODY)
    shop.edit("shop/pricing.py", *reversed(BODY))
    r = shop.check()
    assert (r.files, r.missing) == ([], [])


def test_a_new_function_has_no_callers_to_look_at(shop):
    shop.read("shop/pricing.py", 1, 7)
    shop.edit("shop/pricing.py", "TAX = 0.1\n", "TAX = 0.1\n\n\ndef free():\n    return 0\n")
    r = shop.check()
    assert (r.changed, r.missing) == ([], [])


def test_a_file_in_the_home_folder_does_not_make_the_home_folder_a_project(shop, monkeypatch):
    from pathlib import Path

    (shop.dir / "pyproject.toml").unlink()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: shop.dir))
    shop.put("a.py", "X = 1\n")
    shop.put("b.py", "from a import X\n\nprint(X)\n")
    shop.read("a.py")
    shop.edit("a.py", "X = 1", "X = 2")
    r = shop.check()
    assert ([c.name for c in r.changed], r.missing) == (["X"], [])
    assert r.notes == ["a.py: not inside a project, so no other files were searched."]


def test_deeply_nested_and_broken_files_do_not_stop_the_check(shop):
    shop.put("shop/deep.py", "from shop.pricing import price\nx = " + "+".join(["price(1)"] * 6000) + "\n")
    shop.put("shop/broken.py", "from shop.pricing import price\ndef (:\n")
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", *BODY)
    assert {CART, REPORT} <= set(places(shop.check().missing))


def test_attribute_keyword_and_own_variable_are_not_an_unread_part(shop):
    shop.read("shop/pricing.py", 1, 7)
    shop.edit("shop/pricing.py", "return net * (1 + TAX)", "return net.label + int(label=3) + len('label')  # label")
    assert [f for f in shop.check().missing if f.kind == "unread part"] == []


def test_constructor_and_calls_over_several_lines(shop):
    shop.put("shop/box.py", "class Box:\n    def __init__(self, w):\n        self.w = w\n")
    shop.put("shop/make.py", "from shop import box\nfrom shop.box import Box\n\na = Box(\n    1,\n)\nb = box.Box(1, 2)\n")
    shop.read("shop/box.py")
    shop.edit("shop/box.py", "def __init__(self, w):", "def __init__(self, w, h):")
    r = shop.check()
    assert places(r.missing) == [("caller", "shop/make.py", (4,))]  # the call in line 7 fits
    assert r.missing[0].changed == "Box.__init__() in shop/box.py has new parameters"


def test_multiedit_replace_all_and_write(shop):
    f = str(shop.dir / "shop/pricing.py")
    shop.read("shop/pricing.py")
    old = shop.text("shop/pricing.py")
    edits = [{"old_string": "net", "new_string": "gross", "replace_all": True}, {"old_string": "TAX = 0.1", "new_string": "TAX = 0.2"}]
    shop.put("shop/pricing.py", old.replace("net", "gross").replace("TAX = 0.1", "TAX = 0.2"))
    shop.step("MultiEdit", {"file_path": f, "edits": edits}, "ok")
    assert [(c.name, c.what) for c in shop.check().changed] == [("TAX", "value"), ("price", "parameters"), ("label", "parameters")]
    shop.put("shop/pricing.py", old)
    shop.step("Write", {"file_path": f, "content": old}, "The file has been updated.", {"type": "update", "originalFile": old})
    assert shop.check().changed == []  # the last state equals the first
    shop.put("shop/fresh.py", "def a():\n    return 1\n")
    shop.step("Write", {"file_path": str(shop.dir / "shop/fresh.py"), "content": shop.text("shop/fresh.py")}, "File created successfully", {"type": "create", "originalFile": None})
    assert shop.check().missing == []


def test_inherited_method_and_a_method_named_like_the_function(shop):
    shop.put("shop/job.py", "class Base:\n    @classmethod\n    def make(cls, a):\n        return a\n\n\nclass Child(Base):\n    pass\n")
    shop.put("shop/start.py", "from shop.job import Child\n\nprint(Child.make(1))\n")
    shop.put("shop/pricing.py", shop.text("shop/pricing.py") + "\n\nclass Row:\n    def price(self):\n        return price(3)\n")
    shop.read("shop/job.py")
    shop.read("shop/pricing.py", 1, 12)
    shop.edit("shop/job.py", "return a", "return [a]")
    shop.edit("shop/pricing.py", *BODY)
    missing = shop.check().missing
    assert {("caller", "shop/start.py", (3,)), ("caller", "shop/pricing.py", (16,))} <= set(places(missing))
    assert next(f.maybe for f in missing if f.file == "shop/start.py") == ""


def test_star_import_of_a_package_that_passes_names_on(shop):
    shop.put("shop/__init__.py", "from .pricing import *\n")
    shop.put("shop/api.py", "from shop import *\n")
    shop.put("main.py", "from shop.api import price\n\nprice(1)\n")
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", *BODY)
    assert ("caller", "main.py", (3,)) in places(shop.check().missing)


def test_what_was_left_out_is_said(shop):
    shop.put("shop/old.py", "from shop.pricing import price\nprint price(1)\n")
    shop.put("shop/job.py", "class Job:\n    def run(self):\n        return 1\n")
    shop.put("shop/go.py", "def go(x):\n    x.run()\n")
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", *BODY)
    shop.read("shop/job.py")
    shop.edit("shop/job.py", "return 1", "return 2")
    assert shop.check().notes == [
        "Python cannot parse these files, which mention a changed name, so calls in them were not searched: shop/old.py.",
        "1 use(s) of .run on objects whose class is not clear were left out, because the name is very common.",
    ]


def test_a_test_command_that_ran_no_test_covers_nothing(shop):
    shop.read("shop/pricing.py")
    shop.edit("shop/pricing.py", *BODY)
    shop.bash("python -m pytest -q", "No module named pytest", failed=True)
    shop.bash("git commit -F - <<'E'\nround\n\npytest passes\nE", "[main 1] round")
    assert places(shop.check().missing) == [CART, REPORT, TEST]


def test_a_new_version_of_a_dependency_is_no_changed_setting(shop):
    shop.put("package.json", '{"dependencies": {"react": "18"}}\n')
    shop.put("web/a.jsx", "import React from 'react';\n")
    shop.read("package.json")
    shop.edit("package.json", "18", "19")
    r = shop.check()
    assert (r.changed, r.missing) == ([], [])


def test_a_keyword_argument_does_not_read_a_setting(shop):
    shop.put("conf.yaml", "timeout: 30\n")
    shop.put("shop/net.py", "def get(url, timeout=3):\n    return url(timeout=timeout)\n")
    shop.put("shop/conf.py", "def f(c, s):\n    a = c['timeout']\n    return a, s.timeout\n")
    shop.read("conf.yaml")
    shop.edit("conf.yaml", "30", "60")
    assert places(shop.check().missing) == [("caller", "shop/conf.py", (2, 3))]


def test_a_neighbour_package_in_the_same_repository_is_searched(shop):
    (shop.dir / ".git").mkdir()
    shop.put("packages/a/package.json", "{}")
    shop.put("packages/a/index.js", "export function fmt(d) {\n  return d;\n}\n")
    shop.put("packages/b/x.js", "import { fmt } from 'a';\nfmt(1);\n")
    shop.read("packages/a/index.js")
    shop.edit("packages/a/index.js", "return d;", "return d + 1;")
    assert places(shop.check().missing) == [("caller", "packages/b/x.js", (1, 2))]


def test_lines_around_an_edit_were_not_shown(shop):
    was = shop.text("shop/pricing.py")
    shop.read("shop/pricing.py", 1, 7)
    shop.put("shop/pricing.py", was.replace(*BODY))
    patch = [{"lines": ["-    " + BODY[0], "+    " + BODY[1], " ", " ", " def label(net):", "     return str(price(net))"]}]
    f = str(shop.dir / "shop/pricing.py")
    shop.step("Edit", {"file_path": f, "old_string": BODY[0], "new_string": BODY[1]}, "updated", {"originalFile": was, "structuredPatch": patch})
    assert SAME in places(shop.check().missing)


def test_a_loose_file_outside_a_project(shop):
    loose = shop.dir.parent / "loose"
    loose.mkdir()
    (loose / "other.py").write_text("from a import x\n\nx()\n", encoding="utf-8")
    (loose / "a.py").write_text("def x():\n    return 2\n", encoding="utf-8")
    shop.step("Edit", {"file_path": str(loose / "a.py"), "old_string": "return 1", "new_string": "return 2"}, "ok", {"originalFile": "def x():\n    return 1\n"})
    r = shop.check()
    assert (r.missing, r.notes) == ([], ["a.py: not inside a project, so no other files were searched."])


def test_a_changed_file_past_the_file_limit_is_still_compared(shop, monkeypatch):
    from gyeolgeun import code

    monkeypatch.setattr(code, "MAX_FILES", 3)
    shop.read("shop/report.py")
    shop.edit("shop/report.py", ":.2f", ":.3f")
    r = shop.check()
    assert [c.name for c in r.changed] == ["row"]
    assert r.notes == ["Only the first 3 files under shop were searched."]


def test_many_empty_lines_take_no_time(shop):
    import time

    shop.read("shop/pricing.py", 1, 7)
    shop.edit("shop/pricing.py", BODY[0], "return label(net)" + "\n" * 60000)
    began = time.monotonic()
    assert "label" in [f.name for f in shop.check().missing if f.kind == "unread part"]
    assert time.monotonic() - began < 10
