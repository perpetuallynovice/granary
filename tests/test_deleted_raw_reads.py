"""Every read of the raw `transactions` table, with what it does about deleted rows.

Every figure reads the view, and the view leaves deleted rows out. A few
reads use the raw table for a good reason, and each of them had to decide whether it
wants to see deleted rows. This file lists those decisions.

When a test here fails, somebody added or removed a raw read. Decide what it should do
with a deleted row, make it so, and then change the number below.
"""

import re
from pathlib import Path

import pytest

PROJECT = Path(__file__).parent.parent
RAW_TABLE = re.compile(r"\b(?:FROM|JOIN|INTO|UPDATE)\s+transactions\b", re.IGNORECASE)
# A long SQL text is written in pieces, so `FROM` can end one line and the table's name
# start the next.
BETWEEN_PIECES = re.compile(r"\"\s*\n\s*f?\"")

SEES = "sees them"
LEAVES_OUT = "leaves them out"
REFUSES = "refuses one"
IS_FEATURE = "is the deleting itself"
INVENTED = "fills an invented database"

# File in `finance/` -> number of raw reads and writes, what they do with a deleted row,
# and why.
DECISIONS = {
    "break_up.py": (1, REFUSES, "the amount of the row in the window"),
    "deleted.py": (1, IS_FEATURE, "the row about to be deleted"),
    "deleted_copies.py": (2, IS_FEATURE, "what an arriving row is compared with"),
    "deleted_list.py": (1, IS_FEATURE, "the list of what is left out"),
    "duplicate_pairs.py": (3, LEAVES_OUT, "a deleted row is no third charge"),
    "duplicates.py": (4, LEAVES_OUT, "partners and waiting pairs; decided ones say so"),
    "everybody.py": (1, SEES, "the largest number, which a deleted row keeps"),
    "flights.py": (1, REFUSES, "the ticket row about to be linked"),
    "items.py": (1, REFUSES, "the row about to be linked"),
    "linking.py": (2, REFUSES, "the row whose link window is open"),
    "manual_entries.py": (4, REFUSES, "the typed row about to be changed"),
    "map_corrections.py": (1, REFUSES, "the row whose place is chosen"),
    "queries.py": (1, SEES, "the newest day the bank reported"),
    "records.py": (2, REFUSES, "one adds a row, one reads the row to be changed"),
    "sample_data.py": (2, INVENTED, "counts for its report"),
    "sample_redesign.py": (5, INVENTED, "rows it has just made"),
    "search.py": (1, REFUSES, "the row whose link window is open"),
    "split_history.py": (1, SEES, "reached only from a row that is shown"),
    "splits.py": (2, REFUSES, "the receipt; the check of all sums sees them"),
    "sync/month_check.py": (1, SEES, "it compares the bank with the bank"),
    "sync/sign_check.py": (1, SEES, "it compares the bank with the bank"),
    "uploads.py": (4, SEES, "this is how a row that arrives again is recognised"),
}


def raw_reads(path: Path) -> int:
    """Count the places in a file that name the raw table in SQL."""
    text = BETWEEN_PIECES.sub("", path.read_text(encoding="utf-8"))
    return len(RAW_TABLE.findall(text))


def test_every_raw_read_in_finance_has_a_decision() -> None:
    """Check: the list is complete and has nothing too many."""
    folder = PROJECT / "finance"
    found = {}
    for path in sorted(folder.rglob("*.py")):
        count = raw_reads(path)
        if count:
            found[path.relative_to(folder).as_posix()] = count
    assert found == {name: decision[0] for name, decision in DECISIONS.items()}


@pytest.mark.parametrize("folder", ["app", "mcp_server"])
def test_nothing_outside_finance_reads_the_raw_table(folder: str) -> None:
    """Check: pages and Claude's rows go through `finance/`."""
    for path in sorted((PROJECT / folder).rglob("*.py")):
        assert raw_reads(path) == 0, path


def test_every_file_that_refuses_asks_the_one_guard() -> None:
    """Check: `deleted_guards` is the one place with the message."""
    for name, (_, decision, _) in DECISIONS.items():
        text = (PROJECT / "finance" / name).read_text(encoding="utf-8")
        assert ("deleted_guards." in text) >= (decision == REFUSES), name
