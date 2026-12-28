"""Tests that nothing here points to a document that is not here.

The app was built in another repository, with a folder of plans for every feature. Those
plans stayed behind. A comment that says "see requirement 12 of feature 31" would send a
reader looking for something they can never find, so a comment has to give its reason in
plain words instead. This test looks for such pointers.

A *pointer* is the number of a feature, requirement, story, task or build step, or the
name of a document that stayed behind.
"""

import re
from pathlib import Path

import pytest

PROJECT_FOLDER = Path(__file__).resolve().parent.parent

# This file has to write the patterns down, so it would find itself.
THIS_FILE = "tests/test_pointers.py"

FOLDERS = ("app", "finance", "mcp_server", "tools", "tests")
KINDS = {".py", ".sql", ".js", ".css", ".md", ".txt", ".svg", ".json"}

# Every kind of pointer, as a pattern. `\b` is the edge of a word.
POINTERS = {
    "a requirement or success number": r"\b(?:FR|SC|NFR|AC)-\d",
    "a user story": r"\bUS ?\d|\b[Uu]ser [Ss]tor(?:y|ies)\b",
    "a scenario or assumption number": r"\b(?:scenario|assumption) \d",
    "a task number": r"\bT\d{3}\b",
    "a research note": r"(?<![\"'])\bR\d{1,2}\b|\bresearch(?:\.md| \d| R\d)",
    "a feature number": (
        r"\b[Ff]eatures? \d{3}\b|(?<![\"'])\bF\d{1,2}\b|\b0[0-6]\d-[a-z]"
    ),
    "a feature number in brackets": r"\(0\d\d\)",
    "a build step": r"\b[Bb]uild step",
    "a document that stayed behind": (
        r"\bspecs/\d|\bspec\b(?!-template)|REDESIGN|PROJECT_SPEC|DECISIONS\.md"
        r"|API_PLAN|QA_REPORT|\bcontracts?/|\bcontract\b|data-model|quickstart|§|\b[Mm]ockup"
        r"|\b(?:plan|tasks)\.md"
    ),
    "a numbered step that is gone": r"\b[Mm]igrations? \d",
    "a talk nobody can read": r"\bclarifications?\b",
}

# The documents may speak of specs and of the next features, which have numbers. What
# they may not name is anything that stayed behind.
DOCUMENTS = (
    "README.md",
    "CLAUDE.md",
    "CONTRIBUTING.md",
    "NOTICES.md",
    "docs/ADDING_A_VISUAL.md",
    "docs/DESIGN.md",
    "docs/PRIVACY.md",
    "docs/SETUP.md",
    ".gitignore",
    ".specify/memory/constitution.md",
    ".claude/agents/look-checker.md",
    ".claude/agents/problem-solver.md",
    ".claude/agents/reviewer.md",
    ".claude/skills/redesign-feature/SKILL.md",
)
GONE_FOR_DOCUMENTS = (
    r"\b(?:FR|SC)-\d|\bT\d{3}\b|\b[Ff]eatures? \d{3}\b|\(0\d\d\)|\b[Bb]uild step \d"
    r"|\bspecs/\d|REDESIGN|PROJECT_SPEC|DECISIONS\.md|API_PLAN|QA_REPORT|§"
    r"|\bF(?:\d|1[0-7])[A-Z]?\b|\b[Mm]igrations? \d"
)

PLANTED = [
    "whole cents only (FR-022)",
    "Check: US2.4, neither reading nor editing.",
    "see scenario 3",
    "T014 adds this",
    "why it can't be read as money in the bank (research R8)",
    "Feature 039: a refund and the purchase",
    "drawn hatched in F9",
    "Tests for the People card (049).",
    "in specs/004-dash-skeleton/data-model.md",
    "added in build step 5",
    "see PROJECT_SPEC §13",
    "refused by the database (migration 0002)",
]
HARMLESS = [
    "at least three digits, so 5 cents becomes 005",
    "Step 1: pending rows are only counted",
    "a special case, specific to one bank",
]


def pointers_in(text: str) -> list[str]:
    """Helper: every line with a pointer, with its number and what was found."""
    found = []
    for number, line in enumerate(text.splitlines(), start=1):
        for kind, pattern in POINTERS.items():
            match = re.search(pattern, line)
            if match:
                found.append(f"{number}: {match.group()!r} is {kind}")
    return found


@pytest.mark.parametrize("line", PLANTED)
def test_a_planted_pointer_is_found(line: str) -> None:
    """Check: one of every kind."""
    assert pointers_in(line)


@pytest.mark.parametrize("line", HARMLESS)
def test_plain_words_are_left_alone(line: str) -> None:
    """Check: numbers and words that only look alike."""
    assert pointers_in(line) == []


@pytest.mark.parametrize("folder", FOLDERS)
def test_no_file_points_to_a_document_that_is_not_here(folder: str) -> None:
    """Check: every file somebody writes by hand in this folder."""
    problems = []
    for path in sorted((PROJECT_FOLDER / folder).rglob("*")):
        name = path.relative_to(PROJECT_FOLDER).as_posix()
        if path.suffix not in KINDS or name == THIS_FILE or "/themes/" in name:
            continue
        found = pointers_in(path.read_text(encoding="utf-8"))
        problems.extend(f"{name}:{place}" for place in found)

    assert problems == []


@pytest.mark.parametrize("name", DOCUMENTS)
def test_no_document_names_what_stayed_behind(name: str) -> None:
    """Check: old documents, and the numbers of features that are finished."""
    text = (PROJECT_FOLDER / name).read_text(encoding="utf-8")

    assert re.findall(GONE_FOR_DOCUMENTS, text) == []
