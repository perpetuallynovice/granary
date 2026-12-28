"""Tests that the guardrails and helpers for Claude stay as agreed.

These are not tests of the app: they check the settings, agent and instruction
files, so a later edit cannot quietly remove a safety rule.
"""

import json
import re
from pathlib import Path

import pytest

from finance import app_name

PROJECT_FOLDER = Path(__file__).resolve().parent.parent


def permissions() -> dict[str, list[str]]:
    """Helper: the permission rules."""
    text = (PROJECT_FOLDER / ".claude" / "settings.json").read_text()
    return json.loads(text)["permissions"]


@pytest.mark.parametrize(
    "target",
    [
        "./data/finance.*",
        "./data/backups/**",
        "./data/bank-files/**",
        "./data/private-words.txt",
        "./data/**/*.db",
        "./data/**/*.db-*",
        f"~/{app_name.SECRETS_FOLDER_NAME}/**",
    ],
)
def test_real_data_and_secrets_are_denied(target: str) -> None:
    """Check: neither reading nor editing."""
    deny = permissions()["deny"]

    assert f"Read({target})" in deny
    assert f"Edit({target})" in deny


def test_pushing_is_denied_and_the_constitution_asks() -> None:
    """Check: pushing is denied and the constitution asks."""
    rules = permissions()

    assert "Bash(git push:*)" in rules["deny"]
    assert "Bash(sqlite3 data/finance:*)" in rules["deny"]
    assert "Edit(./.specify/memory/constitution.md)" in rules["ask"]


def test_backing_up_is_allowed_but_restoring_is_not() -> None:
    """Check: the allowed backup rule has no wildcard."""
    allowed = permissions()["allow"]
    backup_rules = [rule for rule in allowed if "finance.backup" in rule]

    assert backup_rules == ["Bash(.venv/bin/python -m finance.backup)"]
    assert (
        "Bash(.venv/bin/python -m finance.backup --restore:*)" in permissions()["ask"]
    )


@pytest.mark.parametrize("agent", ["reviewer", "look-checker", "problem-solver"])
def test_agents_can_only_read(agent: str) -> None:
    """Check: agents can only read."""
    text = (PROJECT_FOLDER / ".claude" / "agents" / f"{agent}.md").read_text()

    assert "\ntools: Read, Grep, Glob\n" in text


def test_the_instructions_name_the_design_and_the_word_check() -> None:
    """Check: every session hears of both, and of the constitution."""
    text = (PROJECT_FOLDER / "CLAUDE.md").read_text()

    assert "@.specify/memory/constitution.md" in text
    assert "docs/DESIGN.md" in text
    assert "tools/check_private_words.py" in text


@pytest.mark.parametrize(
    "name",
    [
        "CLAUDE.md",
        ".specify/memory/constitution.md",
        ".claude/agents/look-checker.md",
        ".claude/agents/problem-solver.md",
        ".claude/agents/reviewer.md",
        ".claude/skills/redesign-feature/SKILL.md",
        "docs/ADDING_A_VISUAL.md",
        "docs/DESIGN.md",
        "docs/PRIVACY.md",
        "docs/SETUP.md",
        "mcp_server/SETUP.md",
        "README.md",
        "CONTRIBUTING.md",
        "NOTICES.md",
    ],
)
def test_every_document_they_name_is_there(name: str) -> None:
    """Check: no guide sends its reader to a document that is not here."""
    text = (PROJECT_FOLDER / name).read_text()

    for document in re.findall(r"(?:docs/)?[A-Z][A-Z_]+\.md", text):
        places = (document, f"docs/{document}", f".specify/memory/{document}")
        assert any((PROJECT_FOLDER / place).is_file() for place in places), document
