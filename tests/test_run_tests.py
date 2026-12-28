"""Tests for `tools/run_tests.py`: which tests it chooses, and that a failure counts.

Most use a small invented project in a temporary folder. None of them starts pytest.
"""

import ast
from pathlib import Path

import pytest

from tools import run_tests

TESTS_FOLDER = Path(__file__).resolve().parent
REPORT = """<testsuites>
<testsuite tests="4" failures="1" errors="1" skipped="1" time="2.5">
<testcase classname="tests.test_rules" name="test_a[x]" time="0.5"/>
<testcase classname="tests.test_rules" name="test_b" time="1.5"/>
</testsuite></testsuites>"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project with a few modules that import each other, and their tests."""
    files = {
        "finance/rules.py": "from finance import words\n",
        "finance/words.py": "",
        "finance/views.sql": "",
        "finance/migrations/0001_first.sql": "",
        "app/main.py": "",
        "app/pages/review.py": "import finance.rules\n",
        "app/assets/extra.js": "",
        "mcp_server/server.py": "",
        "tools/alone.py": "",
        "tests/conftest.py": (
            "from finance import rules\n"
            "def dash_app():\n    from app import main\n"
            "def review_page(dash_app):\n    return find('pages.review')\n"
        ),
        "tests/helper.py": "",
        "tests/test_rules.py": "from finance import rules\n",
        "tests/test_start.py": "import helper\ndef test_it(dash_app):\n    pass\n",
        "tests/test_page.py": "def test_it(review_page):\n    pass\n",
        "tests/test_views.py": '"""Reads views.sql."""\nimport test_rules\n',
        "tests/test_layout.py": "",
        "tests/test_app_x_browser.py": "",
    }
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        ("finance/rules.py", ["test_rules"]),
        # No test imports it, so the tests of what imports it are taken.
        ("finance/words.py", ["test_rules"]),
        # Used through a fixture, and as a page that nobody imports.
        ("app/main.py", ["test_start"]),
        ("app/pages/review.py", ["test_page"]),
        ("tests/helper.py", ["test_start"]),
        # A test file, with the one that borrows from it.
        ("tests/test_rules.py", ["test_rules", "test_views"]),
        ("tests/test_removed.py", []),
        # Files that are not Python: by name, else by folder.
        ("finance/views.sql", ["test_views"]),
        ("finance/migrations/0001_first.sql", ["test_layout"]),
        ("app/assets/extra.js", ["test_app_x_browser"]),
        ("tools/alone.py", []),
        ("README.md", []),
    ],
)
def test_the_tests_of_a_changed_file(
    project: Path, changed: str, expected: list[str]
) -> None:
    """Check: each kind of file leads to its own tests."""
    found = run_tests.tests_for([changed], project)

    assert found == {changed: {f"tests/{name}.py" for name in expected}}


def test_shared_fixtures_concern_every_test(project: Path) -> None:
    """Check: after a change to conftest.py every test file runs."""
    found = run_tests.tests_for(["tests/conftest.py"], project)

    assert len(found["tests/conftest.py"]) == 6


def test_names_may_be_typed_in_short() -> None:
    """Check: three ways to write a name, and a clear answer to a wrong one."""
    typed = ["test_rules", "test_rules.py", "tests/test_rules.py"]
    assert run_tests.named_files(typed) == ["tests/test_rules.py"] * 3
    with pytest.raises(ValueError, match="no test file tests/test_rulez.py"):
        run_tests.named_files(["test_rulez"])


def test_a_report_is_added_up(tmp_path: Path) -> None:
    """Check: errors count as failures, and two runs are added together."""
    report = tmp_path / "report.xml"
    report.write_text(REPORT)
    totals = run_tests.Totals()
    run_tests.add_report(totals, report)
    run_tests.add_report(totals, report)

    assert (totals.passed, totals.failed, totals.skipped) == (2, 4, 2)
    assert max(totals.times) == (1.5, "tests/test_rules.py::test_b")


@pytest.mark.parametrize(
    ("code", "may_be_empty", "is_good"),
    [(0, False, True), (1, True, False), (2, True, False), (5, True, True),
     (5, False, False)],
)  # fmt: skip
def test_only_a_good_run_is_good(
    monkeypatch: pytest.MonkeyPatch, code: int, may_be_empty: bool, is_good: bool
) -> None:
    """Check: a failure in one part makes the whole run fail, also after a good part."""
    codes = [code, 0]

    class Finished:
        """Stands in for a pytest run that has ended."""

        def __init__(self, *_arguments: object, **_named: object) -> None:
            """Take the next exit code."""
            self.returncode = codes.pop(0)

    monkeypatch.setattr(run_tests.subprocess, "run", Finished)
    totals = run_tests.Totals()
    run_tests.run_pytest(totals, [], may_be_empty)
    run_tests.run_pytest(totals, [], may_be_empty)

    assert totals.is_good is is_good


# --- The markers --------------------------------------------------------------------


def has_marker(tree: ast.Module, function: ast.FunctionDef, name: str) -> bool:
    """Say whether a test, or its whole file, carries a marker."""
    marks = [ast.unparse(mark) for mark in function.decorator_list]
    for part in tree.body:
        if (
            isinstance(part, ast.Assign)
            and ast.unparse(part.targets[0]) == "pytestmark"
        ):
            marks.append(ast.unparse(part.value))
    return any(f"pytest.mark.{name}" in mark for mark in marks)


def read_tests(path: Path) -> tuple[ast.Module, list[ast.FunctionDef]]:
    """Read a test file and list its tests."""
    tree = ast.parse(path.read_text())
    functions = [part for part in tree.body if isinstance(part, ast.FunctionDef)]
    return tree, [one for one in functions if one.name.startswith("test_")]


def test_every_test_with_a_clock_is_a_stopwatch_test() -> None:
    """Check: a new speed test cannot end up among the tests side by side."""
    clocks = ("time.perf_counter(", "time.monotonic(")
    missing, found = [], 0
    for path in TESTS_FOLDER.glob("test_*.py"):
        # Reading a file as code is slow, so only files that mention a clock are.
        if not any(clock in path.read_text() for clock in clocks):
            continue
        tree, functions = read_tests(path)
        for function in functions:
            text = ast.unparse(function)
            if path.name != Path(__file__).name and any(c in text for c in clocks):
                found += 1
                if not has_marker(tree, function, "stopwatch"):
                    missing.append(f"{path.name}::{function.name}")
    assert found > 0
    assert missing == []


def test_every_test_that_drives_chrome_is_slow() -> None:
    """Check: a new browser test cannot end up in the quick run."""
    missing = []
    for path in TESTS_FOLDER.glob("test_*_browser.py"):
        tree, functions = read_tests(path)
        for function in functions:
            for name in ("slow", "xdist_group"):
                if not has_marker(tree, function, name):
                    missing.append(f"{path.name}::{function.name} has no {name}")
    assert missing == []
    # And no other file starts a browser.
    others = [path.name for path in TESTS_FOLDER.glob("*.py")
              if "sync_playwright(" in path.read_text()
              and not path.name.endswith("_browser.py")
              and path.name != Path(__file__).name]  # fmt: skip
    assert others == []
