"""Tests that the app still gives every answer it gave about two invented households.

`sample_answers.json` is a *golden file*: a saved, known-good answer that today's answer
is compared with. It was written once, before a large clean-up of the code. If a test
here fails, the code changed an answer; the file is not what needs editing.

It holds, for the big sample household:

- `figures`: what `finance/` works out, for everybody and for each person, in both
  currencies, with both ways of counting refunds;
- `pages`: what every page and every chart draws, with every switch;
- `links`: the address behind every clickable part, and what it opens;
- `months`: each month's income and spending once more, as plain numbers, so that a
  difference can be read without any tool;

for the small household with one row of every kind, its figures; and `category totals`,
which `test_settings.py` compares with.

A long answer is kept as a *hash*: a short code worked out from the whole text. A hash
cannot be read, so when it differs, write both whole texts into a folder and compare
them there:

    .venv/bin/python tests/test_sample_answers.py --whole FOLDER
"""

import argparse
import datetime
import json
import sqlite3
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

# Lets this file also run by itself, for the command in the docstring above.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import everything_before  # noqa: E402
import whole_answers  # noqa: E402
from conftest import seed_test_categories  # noqa: E402
from household import PERSON_CHOICES, start_people  # noqa: E402

from finance import (  # noqa: E402
    db,
    outside_estimates,
    queries,
    refund_choice,
    settings,
)

ANSWERS_FILE = Path(__file__).parent / "sample_answers.json"
AS_OF = whole_answers.AS_OF

SAMPLE = "sample household"
EVERY_KIND = "a row of every kind"
MONTHS = "months of the sample household"
# Written with the file, and read by `test_settings.py`.
CATEGORY_TOTALS = "category totals"

# From this day on "Who carried what" adds up what each person paid.
STARTING_DAY = datetime.date(2026, 1, 1)
CARRIED_VISUAL = "who-carried-what"

Answers = dict[str, dict[str, str]]

# One group stays on one test worker, so that the answers are collected only once.
pytestmark = pytest.mark.xdist_group("sample_answers")


# --- Collecting ------------------------------------------------------------------


def _start_who_carried_what(connection: sqlite3.Connection) -> None:
    """Choose a starting day and type one estimate, so that the figure has both."""
    settings.set_starting_day(connection, STARTING_DAY, AS_OF)
    person = whole_answers.IDS_IN_ANSWERS[1]
    typed = outside_estimates.Typed(
        person, "Old Bank", STARTING_DAY, AS_OF, 123_457, "USD", [person]
    )
    outside_estimates.save(connection, typed, AS_OF)


def _carried(connection: sqlite3.Connection, currencies: tuple[str, ...]) -> dict:
    """Ask who carried what, with both ways of counting refunds."""
    return {
        f"carried, {refunds}, {currency}": whole_answers.as_text(
            queries.get_who_carried_what(connection, currency, refunds, AS_OF)
        )
        for refunds in refund_choice.REFUND_CHOICES
        for currency in currencies
    }


def _drawn_who_carried_what(connection: sqlite3.Connection) -> dict[str, str]:
    """Draw that chart with every setting, now that it has something to show."""
    return {
        f"started, {name}": whole_answers.drawn_text(drawn)
        for name, visual, _settings, _refunds, drawn in whole_answers._drawn_visuals(
            connection
        )
        if visual.key == CARRIED_VISUAL
    }


def _months(connection: sqlite3.Connection) -> dict[str, str]:
    """Give `[spent, earned, rows left out]` of each month, in cents."""
    found = {}
    for person in PERSON_CHOICES:
        for currency in whole_answers.CURRENCIES:
            filters = queries.Filters(
                *whole_answers.PERIODS["all dates"], person=person, currency=currency
            )
            frame = queries.get_monthly_figures(connection, filters)
            for row in frame.itertuples():
                numbers = f"{row.spent_cents} {row.earned_cents} {row.rows_left_out}"
                # A month without anything is left out. If one gets a figure later, it
                # is a new answer, which the comparison names too.
                if numbers != "0 0 0":
                    found[f"{person}, {currency}, {row.month}"] = numbers
    return found


def collect_sample(folder: Path, patch: pytest.MonkeyPatch) -> Answers:
    """Build the sample household and collect every answer about it.

    Args:
        folder: Where the database goes. The app must have been created already.
        patch: Points the app at that database and at a fixed day.

    Returns:
        The groups of answers, whole.
    """
    from app import database
    from finance import credentials
    from finance.sync import daily_job

    path = folder / "sample.db"
    connection = whole_answers.build_household(path)
    patch.setattr(database, "_database_path", path)
    patch.setattr(credentials, "SECRETS_FOLDER", folder / "secrets")
    patch.setattr(daily_job, "is_installed", lambda: False)
    found = whole_answers.collect_texts(connection)
    lists = everything_before._lists(connection)
    found["figures"] |= {
        name: whole_answers.as_text(value) for name, value in lists.items()
    }
    months = _months(connection)
    _start_who_carried_what(connection)
    found["figures"] |= _carried(connection, whole_answers.CURRENCIES)
    found["pages"] |= _drawn_who_carried_what(connection)
    connection.close()
    groups = {f"{SAMPLE}: {group}": answers for group, answers in found.items()}
    return {**groups, MONTHS: months}


def collect_every_kind(folder: Path) -> Answers:
    """Build the small household with a row of every kind, and collect its figures."""
    connection = db.connect(folder / "every_kind.db")
    db.create_schema(connection)
    start_people(connection)
    seed_test_categories(connection)
    everything_before.build_every_kind(connection)
    figures = everything_before.main_figures(connection)
    _start_who_carried_what(connection)
    figures |= _carried(connection, ("USD",))
    connection.close()
    return {EVERY_KIND: figures}


def collect_all(folder: Path, patch: pytest.MonkeyPatch) -> Answers:
    """Collect everything about both households, on a day that never changes."""
    # The day comes first: building a household stores the moment of some choices.
    whole_answers.fix_today(patch)
    patch.setattr(db, "datetime", whole_answers._fixed_clock())
    return collect_sample(folder, patch) | collect_every_kind(folder)


def shortened(answers: Answers) -> Answers:
    """Put a hash in place of every long answer."""
    return {
        group: {name: whole_answers.shortened(text) for name, text in found.items()}
        for group, found in answers.items()
    }


# --- Comparing -------------------------------------------------------------------


@pytest.fixture(scope="module")
def answers(
    dash_app: object, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Answers]:
    """Every answer of today's code, in the form of the file."""
    with pytest.MonkeyPatch.context() as patch:
        yield shortened(collect_all(tmp_path_factory.mktemp("answers"), patch))


def differences(before: dict[str, str], now: dict[str, str]) -> list[str]:
    """Name the answers that differ, are missing or are new."""
    names = sorted(set(before) | set(now))
    return [name for name in names if before.get(name) != now.get(name)]


def saved_answers() -> dict:
    """Read the golden file."""
    return json.loads(ANSWERS_FILE.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "group",
    [
        MONTHS,
        f"{SAMPLE}: figures",
        f"{SAMPLE}: pages",
        f"{SAMPLE}: links",
        EVERY_KIND,
    ],
)
def test_every_answer_is_the_saved_one(answers: Answers, group: str) -> None:
    """Each group by itself, so that a failure says where to look first."""
    saved = saved_answers()[group]

    assert len(saved) > 0
    assert differences(saved, answers[group]) == []


def test_no_group_is_forgotten(answers: Answers) -> None:
    """The file and the collectors know the same groups."""
    assert set(saved_answers()) == {*answers, CATEGORY_TOTALS}


# --- Writing ---------------------------------------------------------------------


def _category_totals(folder: Path) -> dict:
    """Collect what `test_settings.py` compares with: months and their categories."""
    from sample_totals import AS_OF as SAMPLE_DAY
    from sample_totals import all_totals
    from test_settings import add_rows_the_settings_decide

    from finance import sample_data, sample_redesign

    connection = db.connect(folder / "settings.db")
    db.create_schema(connection)
    sample_data.create_sample_household(connection, whole_answers.IDS_IN_ANSWERS)
    sample_redesign.add_redesign_layer(connection, SAMPLE_DAY)
    add_rows_the_settings_decide(connection)
    totals = all_totals(connection)
    connection.close()
    return totals


def main() -> None:
    """Write the golden file once, or today's whole answers into a folder."""
    from app import main as app_main

    parser = argparse.ArgumentParser(description="Collect the sample's answers.")
    parser.add_argument("--whole", type=Path, metavar="FOLDER")
    arguments = parser.parse_args()
    if arguments.whole is None and ANSWERS_FILE.exists():
        raise SystemExit("The file exists, and it is never written again.")

    with tempfile.TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as patch:
        app_main.create_app(Path(folder) / "app.db")
        found = collect_all(Path(folder), patch)
        if arguments.whole is not None:
            arguments.whole.mkdir(parents=True, exist_ok=True)
            target = arguments.whole / "whole_answers.json"
            kept = found
        else:
            target = ANSWERS_FILE
            kept = {**shortened(found), CATEGORY_TOTALS: _category_totals(Path(folder))}
    text = json.dumps(kept, indent=1, sort_keys=True, ensure_ascii=False)
    target.write_text(text + "\n", encoding="utf-8")
    print(f"Written to {target}")


if __name__ == "__main__":
    main()
