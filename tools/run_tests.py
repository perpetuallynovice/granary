"""Run the tests that fit the moment, several at the same time.

    .venv/bin/python tools/run_tests.py changed
    .venv/bin/python tools/run_tests.py changed test_rules test_fx
    .venv/bin/python tools/run_tests.py quick
    .venv/bin/python tools/run_tests.py full

- `changed`, during a task: the test files you name. Without names, it picks the
  ones that import what changed since `main`, and says which and why.
- `quick`, at the end of a phase: everything except the slow and the stopwatch tests.
- `full`, when the work is done: everything.

Each prints the totals and the ten slowest tests, and ends with exit code 1 when a
test failed (an *exit code* is the number a program leaves behind; 0 means "all went
well"). Plain `pytest` still runs every test, one after the other.

Words for a beginner: a *marker* is a label on a test, written `@pytest.mark.slow`.
Two are used here, both explained in `pyproject.toml`:

- `slow`: tests that drive Chrome, and `tests/test_app_selection.py`.
- `stopwatch`: tests that fail when something takes too long. Next to other tests they
  would measure how busy the computer is, so they run alone, one at a time.

Running side by side is done by *pytest-xdist*. It starts several copies of Python,
called *workers*, and hands each one tests. Tests marked with the same `xdist_group`
go to the same worker, so that they share one browser.
"""

import argparse
import ast
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_FOLDER = Path(__file__).resolve().parent.parent
MAIN_BRANCH = "main"
CODE_FOLDERS = ("app", "finance", "mcp_server", "tools")
SHARED_FIXTURES = "tests/conftest.py"
SLOWEST_SHOWN = 10

# One worker for every two processors the computer counts: this Mac counts each of its 8
# cores twice. With 16 workers the quick tests were no faster, and the Chrome tests were
# so slow that some gave up waiting.
WORKERS = max(2, (os.cpu_count() or 2) // 2)
SIDE_BY_SIDE = ("-n", str(WORKERS), "--dist", "loadgroup")
WITHOUT_STOPWATCH = "not stopwatch"
ONLY_STOPWATCH = "stopwatch"
QUICK = "not slow and not stopwatch"

# pytest's own exit codes.
ALL_PASSED = 0
NO_TESTS_FOUND = 5

# Files that are not Python are never imported. A test that names such a file in its
# text is chosen. When none does, these tests are, by the folder the file is in.
TESTS_OF_FOLDERS = {
    "finance/migrations/": "test_layout.py",
    "app/assets/": "test_app_*_browser.py",
}
PAGE_NAME = re.compile(r"pages\.\w+")


# --- Running pytest and reading what it found --------------------------------------


@dataclass
class Totals:
    """What one or more runs of pytest found.

    Attributes:
        passed: How many tests passed.
        failed: How many failed, or broke before or after the test itself.
        skipped: How many were left out by the test's own condition.
        seconds: How long you waited for all the runs together.
        times: `(seconds, test name)` of every test.
        is_good: False as soon as one run did not end well.
    """

    passed: int = 0
    failed: int = 0
    skipped: int = 0
    seconds: float = 0.0
    times: list[tuple[float, str]] = field(default_factory=list)
    is_good: bool = True


def add_report(totals: Totals, report: Path) -> None:
    """Add the results of one run to the totals.

    Args:
        totals: Changed in place.
        report: The XML file pytest wrote (its `--junitxml` option).
    """
    suite = ElementTree.parse(report).getroot().find("testsuite")
    counts = {
        name: int(suite.get(name, 0))
        for name in ("tests", "failures", "errors", "skipped")
    }
    failed = counts["failures"] + counts["errors"]
    totals.failed += failed
    totals.skipped += counts["skipped"]
    totals.passed += counts["tests"] - failed - counts["skipped"]
    for case in suite.iter("testcase"):
        file = case.get("classname", "").replace(".", "/")
        name = f"{file}.py::{case.get('name')}"
        totals.times.append((float(case.get("time", 0)), name))


def run_pytest(totals: Totals, options: Iterable[str], may_be_empty: bool) -> None:
    """Run pytest once, show its output as it comes, and add up what it found.

    Args:
        totals: Changed in place.
        options: What to run and how.
        may_be_empty: True when finding no test at all is fine.
    """
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "report.xml"
        command = [sys.executable, "-m", "pytest", "-q", "-rfEs"]
        command += [f"--junitxml={report}", *options]
        started = time.perf_counter()
        code = subprocess.run(command, cwd=PROJECT_FOLDER).returncode
        totals.seconds += time.perf_counter() - started
        # There is no report when pytest itself could not start.
        if report.exists():
            add_report(totals, report)
    if code != ALL_PASSED and not (code == NO_TESTS_FOUND and may_be_empty):
        totals.is_good = False


def run_both_parts(files: list[str], may_be_empty: bool) -> Totals:
    """Run all but the stopwatch tests side by side, then those one at a time.

    Args:
        files: The test files to run; an empty list means all of them.
        may_be_empty: True when one of the two parts may hold no test.
    """
    totals = Totals()
    print("Side by side:", flush=True)
    options = [*SIDE_BY_SIDE, "-m", WITHOUT_STOPWATCH, *files]
    run_pytest(totals, options, may_be_empty)
    print("\nStopwatch tests, one at a time:", flush=True)
    run_pytest(totals, ["-m", ONLY_STOPWATCH, *files], may_be_empty)
    return totals


def run_quick() -> Totals:
    """Run everything except the slow and the stopwatch tests, side by side."""
    totals = Totals()
    run_pytest(totals, [*SIDE_BY_SIDE, "-m", QUICK], may_be_empty=False)
    return totals


def print_totals(totals: Totals) -> None:
    """Print the slowest tests, the totals and the verdict."""
    print(f"\nThe {SLOWEST_SHOWN} slowest tests (with preparing and tidying up):")
    for seconds, name in sorted(totals.times, reverse=True)[:SLOWEST_SHOWN]:
        print(f"  {seconds:6.2f} s  {name}")
    count = totals.passed + totals.failed + totals.skipped
    print(
        f"\n{count} tests in {totals.seconds:.0f} s: {totals.passed} passed,"
        f" {totals.failed} failed, {totals.skipped} skipped."
    )
    print("All good." if totals.is_good else "NOT GOOD: see the messages above.")


# --- Finding what changed ----------------------------------------------------------


def git_lines(*arguments: str) -> list[str]:
    """Ask git something and give the lines of its answer.

    Raises:
        subprocess.CalledProcessError: If git refuses, for example without a `main`.
    """
    answer = subprocess.run(
        ["git", *arguments],
        cwd=PROJECT_FOLDER,
        check=True,
        capture_output=True,
        text=True,
    )
    return answer.stdout.splitlines()


def changed_files() -> list[str]:
    """List the files changed since this branch left `main`, committed or not."""
    [start] = git_lines("merge-base", MAIN_BRANCH, "HEAD")
    # `core.quotePath=false` keeps names with special letters readable.
    changed = git_lines("-c", "core.quotePath=false", "diff", "--name-only", start)
    new = git_lines("ls-files", "--others", "--exclude-standard")
    return sorted({*changed, *new})


def module_name(file: str) -> str:
    """Turn `finance/sync/runner.py` into `finance.sync.runner`, as imports say it.

    Test files import each other without the folder: `tests/fake_provider.py` is
    `fake_provider`.
    """
    name = file.removesuffix(".py").removesuffix("/__init__")
    return name.removeprefix("tests/").replace("/", ".")


# --- Finding which tests use it ----------------------------------------------------


def used_modules(tree: ast.AST) -> set[str]:
    """List every module a piece of Python code imports or names as a page.

    `ast` turns Python text into a tree of its parts without running it. The app's pages
    are never imported: Dash loads them, and tests find them by names such as
    `"pages.review"`.

    Args:
        tree: A whole file, or one function.

    Returns:
        Names such as `finance.rules`. `from finance import rules` gives `finance` and
        `finance.rules`, because only the import itself knows which of them is a file.
    """
    found = set()
    for part in ast.walk(tree):
        if isinstance(part, ast.Import):
            found.update(alias.name for alias in part.names)
        elif isinstance(part, ast.ImportFrom) and part.module:
            found.add(part.module)
            found.update(f"{part.module}.{alias.name}" for alias in part.names)
        elif isinstance(part, ast.Constant) and isinstance(part.value, str):
            if PAGE_NAME.fullmatch(part.value):
                found.add(f"app.{part.value}")
    return found


def fixture_modules(conftest: ast.Module) -> dict[str, set[str]]:
    """List what each function in `conftest.py` imports or names inside itself.

    A test that asks for the fixture `dash_app` uses `app.main` without importing it.
    What `conftest.py` imports at its top is left out: every test would use that.
    """
    return {
        part.name: used_modules(part)
        for part in conftest.body
        if isinstance(part, ast.FunctionDef)
    }


def modules_of_tests(folder: Path) -> dict[str, set[str]]:
    """List which modules each test file uses, itself or through a shared fixture.

    Args:
        folder: The project folder.

    Returns:
        `{"tests/test_rules.py": {"finance.rules", ...}}`.
    """
    fixtures = fixture_modules(ast.parse((folder / SHARED_FIXTURES).read_text()))
    modules = {}
    for path in sorted((folder / "tests").glob("test_*.py")):
        tree = ast.parse(path.read_text())
        used = used_modules(tree)
        # A test asks for a fixture by naming it as an argument.
        for part in ast.walk(tree):
            if isinstance(part, ast.arg):
                used |= fixtures.get(part.arg, set())
        modules[f"tests/{path.name}"] = used
    return modules


def modules_of_code(folder: Path) -> dict[str, set[str]]:
    """List which modules each file of the app itself uses."""
    return {
        module_name(path.relative_to(folder).as_posix()): used_modules(
            ast.parse(path.read_text())
        )
        for code_folder in CODE_FOLDERS
        for path in sorted((folder / code_folder).rglob("*.py"))
    }


def tests_of_module(
    module: str, tests: dict[str, set[str]], code: dict[str, set[str]]
) -> set[str]:
    """Find the test files that import a module.

    When none does, the tests of the modules that import it are taken, and so on
    upwards. So a small helper nobody tests directly is still checked.

    Args:
        module: The changed module.
        tests: What each test file uses.
        code: What each module of the app uses.
    """
    looked_at, wanted = set(), {module}
    while wanted:
        found = {file for file, used in tests.items() if used & wanted}
        if found:
            return found
        looked_at |= wanted
        wanted = {name for name, used in code.items() if used & wanted} - looked_at
    return set()


def tests_of_other_file(file: str, folder: Path) -> set[str]:
    """Find the test files for a file that is not Python, such as a style sheet."""
    name = Path(file).name
    found = {
        f"tests/{path.name}"
        for path in (folder / "tests").glob("test_*.py")
        if name in path.read_text()
    }
    for start, pattern in TESTS_OF_FOLDERS.items():
        if not found and file.startswith(start):
            found = {f"tests/{path.name}" for path in (folder / "tests").glob(pattern)}
    return found


def tests_for(changed: list[str], folder: Path) -> dict[str, set[str]]:
    """Find the test files for each changed file.

    Args:
        changed: Paths inside the project.
        folder: The project folder.

    Returns:
        `{changed file: its test files}`. The set is empty when there is none.
    """
    tests, code = modules_of_tests(folder), modules_of_code(folder)
    chosen = {}
    for file in changed:
        if file == SHARED_FIXTURES:
            chosen[file] = set(tests)
        elif file in tests:
            # Another test file may borrow helpers from this one.
            borrowers = {
                name for name, used in tests.items() if module_name(file) in used
            }
            chosen[file] = {file} | borrowers
        elif file.startswith("tests/test_") and file.endswith(".py"):
            chosen[file] = set()  # a test file that was removed
        elif file.endswith(".py"):
            chosen[file] = tests_of_module(module_name(file), tests, code)
        else:
            chosen[file] = tests_of_other_file(file, folder)
    return chosen


# --- The command -------------------------------------------------------------------


def named_files(names: list[str]) -> list[str]:
    """Turn what was typed (`test_rules`, `tests/test_rules.py`) into paths.

    Raises:
        ValueError: If there is no such test file.
    """
    files = []
    for name in names:
        file = f"tests/{Path(name).name.removesuffix('.py')}.py"
        if not (PROJECT_FOLDER / file).is_file():
            raise ValueError(f"There is no test file {file}.")
        files.append(file)
    return files


def choose_files() -> list[str]:
    """Choose the test files for what changed since `main`, and say why."""
    reasons = tests_for(changed_files(), PROJECT_FOLDER)
    chosen = sorted(set().union(*reasons.values()))
    print(f"{len(chosen)} test files for what changed since {MAIN_BRANCH}:")
    for test_file in chosen:
        causes = [file for file, found in reasons.items() if test_file in found]
        print(f"  {test_file}  (because of {', '.join(causes)})")
    without = [file for file, found in reasons.items() if not found]
    if without:
        print(f"Changed, but no test imports or names it: {', '.join(without)}")
    print(flush=True)
    return chosen


def run_changed(names: list[str]) -> Totals:
    """Run the named test files, or those for what changed since `main`."""
    files = named_files(names) if names else choose_files()
    if not files:
        # Without a file name pytest would run everything.
        print("Nothing to run.")
        return Totals()
    if names:
        print(f"{len(files)} test files: {', '.join(files)}\n", flush=True)
    return run_both_parts(files, may_be_empty=True)


def main(arguments: list[str] | None = None) -> int:
    """Run the chosen tests.

    Args:
        arguments: The words after the file name; the real ones when left out.

    Returns:
        0 when every test passed, otherwise 1.
    """
    parser = argparse.ArgumentParser(description="Run the tests, side by side.")
    choices = parser.add_subparsers(dest="choice", required=True)
    choices.add_parser("quick", help="all but the slow and the stopwatch tests")
    choices.add_parser("full", help="every test")
    changed = choices.add_parser("changed", help="the tests of what you changed")
    changed.add_argument("files", nargs="*", help="test files, instead of choosing")
    options = parser.parse_args(arguments)

    try:
        if options.choice == "quick":
            totals = run_quick()
        elif options.choice == "full":
            totals = run_both_parts([], may_be_empty=False)
        else:
            totals = run_changed(options.files)
    except (ValueError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    print_totals(totals)
    return 0 if totals.is_good else 1


if __name__ == "__main__":
    sys.exit(main())
