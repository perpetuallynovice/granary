"""Collects what the app answers about an invented household, to compare.

`test_sample_answers.py` compares the answers with saved ones. Other tests ask for the
same figures before and after a change, of the households in `HOUSEHOLDS` below, and
keep them in memory only.

Three groups of answers are collected:

- *figures*: what `finance/` works out, for everybody and for each person;
- *pages*: what every page and every chart draws, with every switch;
- *links*: the address behind every clickable part, what such an address opens, and what
  the app makes of saved settings, damaged ones too.

A long answer is kept as a *hash*: a short code worked out from the whole text, which
is different as soon as one letter of the text is. Everything here is invented.
"""

import dataclasses
import datetime
import hashlib
import itertools
import json
import re
import sqlite3
import time
import types
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

import other_households
import pandas as pd
import pytest
from household import NAMES, THREE_IDS, add_set
from plotly.utils import PlotlyJSONEncoder

from finance import (
    account_totals,
    date_choices,
    db,
    flights,
    past_values,
    people,
    places,
    queries,
    records,
    refund_choice,
    refund_links,
    refund_suggestions,
    sample_data,
    sample_redesign,
)

AS_OF = datetime.date(2026, 12, 26)

# The ids of the sample's two people, in the answers too.
IDS_IN_ANSWERS = ("p1", "p2")

PERIODS = {
    "this year": (datetime.date(2026, 1, 1), datetime.date(2026, 12, 31)),
    "last 12 months": (datetime.date(2026, 1, 1), AS_OF),
    "all dates": (datetime.date(1990, 1, 1), datetime.date(2027, 12, 31)),
}
CURRENCIES = ("USD", "EUR")

# An answer up to this many letters is kept as it is; a longer one as its hash.
LONGEST_KEPT = 400

# `page.build` gives the page a new key on every visit.
KEY_OF_A_VISIT = re.compile(r'"key": "[0-9a-f]{32}"')


# --- The household ---------------------------------------------------------------


def build_household(
    path: Path, ids: tuple[str, str] = IDS_IN_ANSWERS
) -> sqlite3.Connection:
    """Build the whole sample household, with a few rows more that name both people.

    Args:
        path: The database file to make.
        ids: The two people's ids, in their order.

    Returns:
        An open connection to it.
    """
    connection = db.connect(path)
    db.create_schema(connection)
    sample_data.create_sample_household(connection, ids)
    sample_redesign.add_redesign_layer(connection, AS_OF)
    sample_redesign.add_refund_examples(connection, AS_OF)
    sample_redesign.add_review_examples(connection, AS_OF)
    _add_shared_account(connection, ids)
    _add_shared_corrections(connection, ids)
    _add_stays_and_flights(connection, ids)
    _add_refunds_to_the_other_person(connection)
    return connection


def build_with_odd_flight(path: Path) -> sqlite3.Connection:
    """Build the sample with a flight of everybody that cannot be halved to the cent."""
    connection = build_household(path)
    _add_flight_of_everybody(connection, 10001)
    return connection


def build_with_three(path: Path) -> sqlite3.Connection:
    """Build the sample with a third person, who also shares things with the others.

    The third person is written straight into the tables, so that this household does
    not depend on the code that the tests want to check.
    """
    connection = build_household(path)
    connection.execute(
        "INSERT INTO people (person_id, name, color_family, position)"
        " VALUES (?, ?, 'green', 3)",
        (THREE_IDS[2], NAMES[2]),
    )
    pair = add_set(connection, THREE_IDS[0], THREE_IDS[2])
    everybody = add_set(connection, *THREE_IDS)
    # From the next transaction on, a cost for everybody is for all three.
    connection.execute(
        "INSERT INTO everybody_since (first_transaction_id, set_id)"
        " SELECT MAX(transaction_id) + 1, ? FROM transactions",
        (everybody,),
    )
    for number, owner in enumerate((THREE_IDS[2], pair, everybody)):
        _add_account_with_rows(connection, owner, number)
    # A hundred cannot be shared by three to the cent.
    _add_flight_of_everybody(connection, 10000)
    return connection


def build_of_size(path: Path, size: str) -> sqlite3.Connection:
    """Build a small household of one, two, three or eight, with odd costs.

    Args:
        path: The database file to make.
        size: A key of `other_households.HOUSEHOLDS`.

    Returns:
        An open connection. Somebody in the households of two and of eight moved out.
    """
    other_households.make(path, size)
    connection = db.connect(path)
    accounts = connection.execute(
        "SELECT account_id FROM accounts WHERE account_type = 'checking'"
        " ORDER BY account_id"
    ).fetchall()
    # Neither can be shared by two, three or eight to the cent.
    for number, (account_id,) in enumerate(accounts):
        for cents in (-10_001, -20_003 - number):
            row = records.add_transaction(
                connection, account_id, other_households.START, cents, "USD", "ODD SHOP"
            )
            records.set_override(connection, row, "food")
    return connection


def _add_account_with_rows(
    connection: sqlite3.Connection, owner: str, number: int
) -> None:
    """Give an owner a checking account with income, spending, a stay and a balance."""
    account_id = records.add_account(
        connection,
        f"Checking of {owner}",
        sample_data.SAMPLE_BANK,
        owner,
        "USD",
        account_type="checking",
    )
    day = datetime.date(2026, 10, 3 + number)
    for cents, text, category in (
        (200_001 + number, "SAMPLE PAY", "Salary"),
        (-3_333 - number, "SAMPLE GROCER", "Groceries"),
    ):
        row = records.add_transaction(connection, account_id, day, cents, "USD", text)
        records.set_override(connection, row, category=category)
    past_values.add_past_value(connection, account_id, AS_OF, "2000.01", AS_OF)
    place_id = places.find_place_id(connection, "Wanaka")
    places.add_stay(connection, place_id, owner, day, day)


def _add_flight_of_everybody(connection: sqlite3.Connection, cents: int) -> None:
    """Add a flight that everybody took."""
    flights.add_flight(
        connection,
        "AKL",
        "PDX",
        "one_way",
        datetime.date(2026, 10, 20),
        None,
        people.read_household(connection).everyone_id,
        cents,
        "USD",
    )


# The households whose figures are compared before and after a change to the people.
HOUSEHOLDS: dict[str, Callable[[Path], sqlite3.Connection]] = {
    "sample": build_household,
    "odd flight": build_with_odd_flight,
    "three": build_with_three,
}


def _account_id(connection: sqlite3.Connection, name: str) -> int:
    """Give the id of a sample account."""
    row = connection.execute(
        "SELECT account_id FROM accounts WHERE name = ?", (name,)
    ).fetchone()
    return row["account_id"]


def _add_shared_account(connection: sqlite3.Connection, ids: tuple[str, str]) -> None:
    """Add an account of both people, with rows and typed balances."""
    account_id = records.add_account(
        connection,
        "Shared Checking",
        sample_data.SAMPLE_BANK,
        "+".join(ids),
        "USD",
        None,
        "checking",
    )
    rows = [
        (datetime.date(2026, 3, 2), 50000, "SAMPLE SHARED INTEREST", "Salary"),
        (datetime.date(2026, 3, 9), -12345, "SAMPLE SHARED GROCER", "Groceries"),
        (datetime.date(2026, 11, 9), -6789, "SAMPLE SHARED DINER", "Eating Out"),
        (datetime.date(2026, 11, 20), 40000, "SAMPLE MONEY FROM BOTH", None),
    ]
    for day, cents, text, category in rows:
        row_id = records.add_transaction(
            connection, account_id, day, cents, "USD", text
        )
        if category is not None:
            records.set_override(connection, row_id, category=category)
    # The other half of the last row, so that money also went to a shared account.
    records.add_transaction(
        connection,
        _account_id(connection, "K Checking"),
        datetime.date(2026, 11, 19),
        -40000,
        "USD",
        "SAMPLE MONEY TO BOTH",
    )
    for day, amount in ((AS_OF.replace(month=2), "900.00"), (AS_OF, "1234.56")):
        past_values.add_past_value(connection, account_id, day, amount, AS_OF)


def _add_shared_corrections(
    connection: sqlite3.Connection, ids: tuple[str, str]
) -> None:
    """Give one row to both as payers, and one to both as those who funded it."""
    both = "+".join(ids)
    rows = connection.execute(
        "SELECT transaction_id FROM transactions WHERE description = ?"
        " AND txn_date >= '2026-08-01' ORDER BY txn_date LIMIT 2",
        ("SAMPLE GROCER",),
    ).fetchall()
    records.set_override(
        connection, rows[0]["transaction_id"], category="Groceries", paid_by=both
    )
    # No screen offers this, but old rows may hold it.
    connection.execute(
        "UPDATE overrides SET funded_by = ? WHERE transaction_id = ?",
        (both, rows[1]["transaction_id"]),
    )


def _add_stays_and_flights(
    connection: sqlite3.Connection, ids: tuple[str, str]
) -> None:
    """Add a stay and a flight for each person alone."""
    place_id = places.find_place_id(connection, "Wanaka")
    for number, person in enumerate(ids):
        day = datetime.date(2026, 9, 1 + number)
        places.add_stay(
            connection, place_id, person, day, day + datetime.timedelta(days=5)
        )
        flights.add_flight(
            connection, "AKL", "PDX", "one_way", day, None, person, 30001, "USD"
        )


def _add_refunds_to_the_other_person(connection: sqlite3.Connection) -> None:
    """Add two refunds that arrive on the other person's account, one of them linked."""
    for shop, is_linked in (
        ("SAMPLE BOOT ROOM", True),
        ("SAMPLE RUG LOFT", False),
    ):
        bought = records.add_transaction(
            connection,
            _account_id(connection, "K Card"),
            datetime.date(2026, 10, 5),
            -10001,
            "USD",
            shop,
        )
        records.set_override(connection, bought, category="Other shopping")
        back = records.add_transaction(
            connection,
            _account_id(connection, "L Checking"),
            datetime.date(2026, 11, 6),
            10001,
            "USD",
            shop,
        )
        if is_linked:
            moment = datetime.datetime(2026, 12, 26, 12, 0)
            refund_links.link_purchase(connection, (back, None), (bought, None), moment)


# --- Turning answers into plain data ---------------------------------------------


def plain(value: object) -> object:
    """Turn any answer into lists, dictionaries, text and numbers."""
    if isinstance(value, pd.DataFrame):
        rows = value.astype(object).where(value.notna(), None).to_dict("records")
        return {"columns": list(value.columns), "rows": plain(rows)}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = dataclasses.fields(value)
        return {field.name: plain(getattr(value, field.name)) for field in fields}
    if isinstance(value, sqlite3.Row):
        return {key: plain(value[key]) for key in value.keys()}
    if isinstance(value, Mapping):
        return {str(key): plain(one) for key, one in value.items()}
    if isinstance(value, set | frozenset):
        return sorted((plain(one) for one in value), key=str)
    if isinstance(value, list | tuple):
        return [plain(one) for one in value]
    if isinstance(value, datetime.date | datetime.datetime):
        return value.isoformat()
    # numpy's numbers have `item`, which gives the Python number.
    if hasattr(value, "item"):
        return plain(value.item())
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return repr(value)


def shortened(text: str) -> str:
    """Give a text as it is, or the hash of a long one."""
    if len(text) <= LONGEST_KEPT:
        return text
    code = hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
    return f"{len(text)} letters, {code}"


def as_text(value: object) -> str:
    """Write a plain answer as text, always the same way."""
    return json.dumps(plain(value), sort_keys=True, ensure_ascii=False)


def drawn_text(component: object) -> str:
    """Write a drawn page as text, without the key it gets anew on every visit.

    Args:
        component: A Dash component, or a list of them.

    Returns:
        Dash's own JSON.
    """
    text = json.dumps(component, cls=PlotlyJSONEncoder, sort_keys=True)
    return KEY_OF_A_VISIT.sub('"key": "new"', text)


# --- Today -----------------------------------------------------------------------


class _FixedMoment(datetime.datetime):
    """A moment whose "now" is always noon of the day the sample was made for."""

    @classmethod
    def now(cls, tz: datetime.tzinfo | None = None) -> datetime.datetime:
        """Give the fixed moment."""
        return cls(AS_OF.year, AS_OF.month, AS_OF.day, 12, tzinfo=tz)


def fix_date_of_figures(patch: pytest.MonkeyPatch) -> None:
    """Make `finance/` believe it is `AS_OF`, for a test that draws no page.

    `datetime.date.today()` asks `time.time()` what time it is, so one change there
    reaches every module. `datetime.datetime.now()` does not ask, so the modules that
    use it for something shown get a clock of their own.

    Args:
        patch: Undoes the change when the test is over.
    """
    noon = datetime.datetime(AS_OF.year, AS_OF.month, AS_OF.day, 12).timestamp()
    patch.setattr(time, "time", lambda: noon)
    assert datetime.date.today() == AS_OF

    from finance import attention, data_status
    from finance.sync import enable_banking, problems, simplefin

    for module in (attention, data_status, enable_banking, problems, simplefin):
        patch.setattr(module, "datetime", _fixed_clock())


def _fixed_clock() -> types.SimpleNamespace:
    """Give a stand-in for the `datetime` module whose "now" never moves."""
    clock = types.SimpleNamespace(**vars(datetime))
    clock.datetime = _FixedMoment
    return clock


def fix_today(patch: pytest.MonkeyPatch) -> None:
    """Make every module believe it is `AS_OF`, the pages too.

    Args:
        patch: Undoes the change when the test is over.
    """
    fix_date_of_figures(patch)
    patch.setattr(_page("connections"), "datetime", _fixed_clock())


def _page(name: str) -> types.ModuleType:
    """Give a page's module (the app must have been created first)."""
    import sys

    import dash

    return sys.modules[dash.page_registry[f"pages.{name}"]["module"]]


# --- Figures ---------------------------------------------------------------------


def shared_reader() -> Callable:
    """Give a reader that reads the rows for the same filters only once."""
    kept: dict[queries.Filters, list[dict]] = {}

    def read_rows(connection: sqlite3.Connection, filters: queries.Filters) -> list:
        """Give the converted rows, from memory the second time."""
        if filters not in kept:
            kept[filters] = queries.read_converted_rows(connection, filters)
        return [dict(row) for row in kept[filters]]

    return read_rows


def _filtered_figures(
    connection: sqlite3.Connection, filters: queries.Filters, read_rows: Callable
) -> dict[str, object]:
    """Collect every figure that depends on dates, person, currency and refunds."""
    given = (connection, filters)
    kept = (connection, filters, read_rows)
    money_in = dataclasses.replace(filters, show=queries.SHOW_MONEY_IN)
    group = queries.ChartTarget(queries.TARGET_SPENDING, category_group="Food")
    income = queries.get_income_by_month(*kept)
    found = {
        "rows": queries.get_transactions(*given),
        "rows by rule": queries.count_rows_decided_by_rule(*given),
        "by category": queries.get_spending_by_category(*kept),
        "by group": queries.get_spending_by_group(*kept),
        "by source": queries.get_income_by_source(*given),
        "months": queries.get_monthly_figures(*kept),
        "summary": queries.get_money_summary(*kept),
        "money in": queries.get_money_in_summary(connection, money_in),
        "income": income,
        "income by person": queries.get_income_by_person(
            income, people.read_household(connection)
        ),
        "person totals": queries.get_person_totals(*kept),
        "uncategorized income": queries.get_uncategorized_income(*kept),
        "person transfers": queries.get_person_transfers(*given),
        "part by month": queries.get_part_by_month(connection, filters, group),
        "who paid": queries.get_who_paid(*kept),
        "items": queries.get_item_summary(connection, filters, AS_OF),
    }
    for by_source, by_group in itertools.product((False, True), repeat=2):
        streams = queries.get_money_streams(
            connection, filters, by_source, by_group, read_rows
        )
        found[f"streams {by_source} {by_group}"] = streams
    for level in (queries.LEVEL_CITY, queries.LEVEL_COUNTRY):
        found[f"map {level}"] = queries.get_map_data(
            connection, filters, level, AS_OF, read_rows
        )
    return found


def _narrowed_figures(
    connection: sqlite3.Connection, base: queries.Filters, ids: tuple[str, ...]
) -> dict[str, object]:
    """Collect the lists behind the dots of Who paid and the bars of Income."""
    found = {}
    for person in (*ids, "+".join(ids)):
        paid = queries.ChartTarget(queries.TARGET_SPENDING, counted_person=person)
        filters = dataclasses.replace(base, target=paid)
        found[f"paid by {person}"] = queries.get_transactions(connection, filters)
        found[f"paid by {person}, total"] = queries.get_spending_summary(
            connection, filters
        )
        earned = queries.ChartTarget(queries.TARGET_INCOME, person=person)
        filters = dataclasses.replace(base, target=earned, show=queries.SHOW_MONEY_IN)
        found[f"income of {person}"] = queries.get_transactions(connection, filters)
        found[f"income of {person}, total"] = queries.get_money_in_summary(
            connection, filters
        )
    return found


def _balances(connection: sqlite3.Connection) -> dict[str, object]:
    """Collect balances, Account Totals and the figures of Investments."""
    year = PERIODS["last 12 months"]
    found = {
        "histories": queries.get_account_histories(connection),
        "balances on": queries.get_balances_on(connection, [AS_OF, year[0]]),
        "color accounts": queries.list_color_accounts(connection),
        "purpose": queries.get_money_purpose(connection, AS_OF),
        "values": queries.get_values_over_time(connection, *year),
        "growth": queries.get_added_or_grown(connection, *year),
        "holdings": queries.get_holdings_on(connection, *year),
        "dividends": queries.get_dividends(connection, *year),
        "added": queries.get_added_by_year(connection, *year),
    }
    sizes = (account_totals.WEEK, account_totals.MONTH, account_totals.YEAR)
    for size, with_long_term in itertools.product(sizes, (False, True)):
        totals = queries.get_account_totals(
            connection, *year, size, with_long_term, AS_OF
        )
        found[f"totals by {size}, long-term {with_long_term}"] = totals
        found[f"people by {size}, long-term {with_long_term}"] = [
            people_of(connection, bar, totals.accounts) for bar in totals.bars
        ]
    return found


def people_of(
    connection: sqlite3.Connection, bar: account_totals.Bar, accounts: tuple
) -> list:
    """Add a bar up for each person."""
    return account_totals.people_of(bar, accounts, people.read_household(connection))


def _refunds(connection: sqlite3.Connection) -> dict[str, object]:
    """Collect the suggested purchases, and what linking each would change."""
    all_rows = queries.Filters(*PERIODS["all dates"])
    rows = queries.get_transactions(connection, all_rows).to_dict("records")
    for row in rows:
        for key, value in row.items():
            row[key] = plain(None if pd.isna(value) else value)
    suggestions = refund_suggestions.find_for_rows(connection, rows)
    found: dict[str, object] = {"suggestions": suggestions}
    for refund, suggestion in suggestions.items():
        if suggestion.purchase[1] is None and not _is_broken_up(
            connection, suggestion.purchase[0]
        ):
            found[f"preview of {refund}"] = refund_links.preview_link(
                connection, refund, suggestion.purchase, "USD", AS_OF
            )
    return found


def _is_broken_up(connection: sqlite3.Connection, transaction_id: int) -> bool:
    """Say whether a row is a receipt with pieces."""
    return (
        connection.execute(
            "SELECT 1 FROM transaction_splits WHERE parent_transaction_id = ?",
            (transaction_id,),
        ).fetchone()
        is not None
    )


def _whole_household(connection: sqlite3.Connection) -> dict[str, object]:
    """Collect the lists and figures without dates."""
    return {
        "currencies": queries.list_reporting_currencies(connection),
        "years": queries.list_years(connection),
        "accounts": queries.list_accounts(connection),
        "view": queries.get_effective_transactions(connection),
        "pairs": queries.read_confirmed_pairs(connection),
        "brokerage partners": queries.read_brokerage_partners(connection),
        "review": queries.get_review_rows(connection),
        "to review": queries.read_rows_to_review(connection, True),
        "money in": queries.read_money_in(connection),
        "statuses": queries.list_account_statuses(connection),
        "flights in USD": queries.get_all_flights(connection, "USD"),
        "flights in EUR": queries.get_all_flights(connection, "EUR"),
        "flight rows": queries.get_flight_rows(connection, "USD"),
        "map years": queries.get_map_years(connection, AS_OF),
        "map categories": queries.list_map_categories(connection),
        "stays": places.list_stays(connection),
        "flights": flights.list_flights(connection),
    }


def collect_figures(
    connection: sqlite3.Connection,
    ids: tuple[str, ...] = IDS_IN_ANSWERS,
    periods: tuple[str, ...] = tuple(PERIODS),
    currencies: tuple[str, ...] = CURRENCIES,
) -> dict[str, object]:
    """Collect every figure of the household.

    Args:
        connection: The household's database.
        ids: The ids of the people to ask about, in their order.
        periods: Which of `PERIODS` to ask for; fewer take less time.
        currencies: Which reporting currencies to ask for.

    Returns:
        Each answer, whole, by a name that says what it is.
    """
    found = _whole_household(connection)
    found |= _balances(connection)
    found |= _refunds(connection)
    read_rows = shared_reader()
    for person in (queries.EVERYONE, *ids):
        for currency in currencies:
            history = queries.get_saving_history(connection, person, currency, AS_OF)
            found[f"savings, {person}, {currency}"] = history
            found[f"held items, {person}, {currency}"] = (
                queries.get_held_item_estimates(connection, person, currency)
            )
        found[f"behind, {person}"] = queries.get_accounts_behind(
            connection, person, "2026-12"
        )
    choices = itertools.product(
        (queries.EVERYONE, *ids),
        refund_choice.REFUND_CHOICES,
        periods,
        currencies,
    )
    for person, refunds, period, currency in choices:
        filters = queries.Filters(
            *PERIODS[period], person=person, currency=currency, refunds=refunds
        )
        label = f"{person}, {refunds}, {period}, {currency}"
        for name, value in _filtered_figures(connection, filters, read_rows).items():
            found[f"{name}: {label}"] = value
        if person == queries.EVERYONE:
            narrowed = _narrowed_figures(connection, filters, ids)
            for name, value in narrowed.items():
                found[f"{name}: {label}"] = value
    return found


# --- Pages -----------------------------------------------------------------------


def _accounts_opened(connection: sqlite3.Connection) -> Iterator[tuple[str, object]]:
    """Draw the Accounts page once with each account opened."""
    layout = _page("data_accounts").layout
    for row in queries.list_accounts(connection).to_dict("records"):
        yield f"account {row['name']}", layout(open=str(row["account_id"]))


def _grids(connection: sqlite3.Connection) -> Iterator[tuple[str, object]]:
    """Give what the callbacks put into the tables and windows with people in them."""
    from app import main
    from app.components import accounts, refund_window

    settings = {
        "start_date": "1990-01-01",
        "end_date": "2027-12-31",
        "person": queries.EVERYONE,
        "currency": "USD",
    }
    yield "shell", main.build_layout()
    yield "flights table", _page("locations").fill_flights_grid(settings)
    with_message = _page("locations")._refreshed(connection, "")
    yield "places and stays", with_message
    yield (
        "transactions table",
        _page("transactions").show_transactions(settings, None, "all", None),
    )
    statuses = queries.list_account_statuses(connection)
    household = people.read_household(connection)
    yield "upload choices", accounts.upload_options(statuses, household)
    for name, value in _refunds(connection).items():
        if name.startswith("preview"):
            words = refund_people_texts(connection, refund_window, value.people)
            yield f"refund window, {name}", words
    yield "owner warnings", list(_owner_warnings(connection))
    yield "transfers table", _page("transfers").layout()


def refund_people_texts(
    connection: sqlite3.Connection, window: types.ModuleType, changes: tuple
) -> list[str]:
    """Write whom a refund would count under."""
    return window.people_texts(changes, people.read_household(connection))


def _owner_warnings(connection: sqlite3.Connection) -> Iterator[object]:
    """Ask for each account what giving it to somebody else would change."""
    for row in queries.list_accounts(connection).to_dict("records"):
        for owner in (*IDS_IN_ANSWERS, "+".join(IDS_IN_ANSWERS)):
            yield records.settings_change_warnings(
                connection,
                int(row["account_id"]),
                people.read_household(connection).members[owner],
                row["account_type"],
            )


def saved_settings(connection: sqlite3.Connection, visual: object, data: object):
    """Read a chart's settings as the browser kept them."""
    from app.visuals.visual import PlaceSettings

    return PlaceSettings.from_store(visual, data, people.read_household(connection))


def _visual_settings(
    connection: sqlite3.Connection, visual: object
) -> Iterator[tuple[str, object, str]]:
    """Give every setting of a chart worth drawing: `(name, settings, refunds)`."""
    keys = [control.key for control in visual.controls]
    switches = [
        dict(zip(keys, values, strict=True))
        for values in itertools.product(*(one.values() for one in visual.controls))
    ]
    people = (queries.EVERYONE, *IDS_IN_ANSWERS) if visual.has_person else ("everyone",)
    refunds = (
        refund_choice.REFUND_CHOICES
        if visual.follows_refunds
        else (refund_choice.WITH_PURCHASE,)
    )
    dates = [one for one in visual.date_choices if one != date_choices.CUSTOM]
    wanted = [
        *itertools.product([visual.usual_dates], people, refunds, switches),
        # Every other date choice once for each person, with the usual switches.
        *itertools.product(dates, people, refunds[:1], [{}]),
    ]
    for chosen_dates, person, refund, controls in wanted:
        data = {"dates": chosen_dates, "person": person, "controls": controls}
        name = f"{chosen_dates}, {person}, {refund}, {controls}"
        yield name, saved_settings(connection, visual, data), refund


def _drawn_visuals(
    connection: sqlite3.Connection,
) -> Iterator[tuple[str, object, object, str, object]]:
    """Draw every chart of Overview and Investments with every setting.

    Yields:
        Its name, the visual, its settings, the refund choice and what was drawn.
    """
    from app.components.investment_visuals import INVESTMENT_VISUALS
    from app.components.overview_visuals import OVERVIEW_VISUALS
    from app.visuals import catalog, frame, page

    for placed in (*OVERVIEW_VISUALS, *INVESTMENT_VISUALS):
        visual = catalog.find(placed.visual)
        for name, settings, refunds in _visual_settings(connection, visual):
            drawn = page.draw_visual(visual, placed.place, settings, refunds)
            label = f"{visual.key}: {name}"
            failed = frame.STATE_FAILED == getattr(drawn, "data-state", None)
            assert not failed, f"{label} could not be drawn"
            yield label, visual, settings, refunds, drawn


# --- Links -----------------------------------------------------------------------


def _parts_in(text: str) -> list[dict]:
    """Find what every clickable part in a drawn chart stands for."""
    found: dict[str, dict] = {}

    def look(value: object) -> None:
        """Walk through the chart's JSON; a part names its kind."""
        if isinstance(value, dict):
            if isinstance(value.get("kind"), str) and set(value) <= PART_FIELDS:
                found[json.dumps(value, sort_keys=True)] = value
                return
            for one in value.values():
                look(one)
        elif isinstance(value, list):
            for one in value:
                look(one)
        elif isinstance(value, str) and value.startswith('{"kind"'):
            look(json.loads(value))

    look(json.loads(text))
    return list(found.values())


PART_FIELDS = {
    "kind",
    "category",
    "category_group",
    "month",
    "person",
    "source",
    "counted_person",
    "place_id",
    "level",
    "account_id",
}


def selected_words(
    connection: sqlite3.Connection, point: dict, visual: object, settings: object
) -> tuple[str | None, str | None]:
    """Select a part, and give its label and its address."""
    from app.visuals import selection

    household = people.read_household(connection)
    chosen = selection.Selection.from_store({"place": "x", "part": point}, household)
    name = "a name" if point.get("place_id") or point.get("account_id") else None
    return (
        selection.words(chosen.part, household, name),
        selection.address(
            chosen.part, visual, settings, refund_choice.WITH_PURCHASE, AS_OF
        ),
    )


def read_address(
    connection: sqlite3.Connection, parameters: dict[str, object]
) -> object:
    """Read a page address back."""
    from app.components import drill_down

    household = people.read_household(connection)
    return drill_down.narrowing_from_address(parameters, household)


def _opened(connection: sqlite3.Connection, address: str) -> object:
    """Open an address, and give what the Transactions page shows for it."""
    from app.components import drill_down

    parameters = dict(parse_qsl(urlparse(address).query))
    page = _page("transactions")
    narrowing = read_address(connection, parameters)
    if narrowing is None:
        return "no narrowing"
    store = narrowing.as_store()
    settings = {
        "start_date": "2026-01-01",
        "end_date": "2026-12-31",
        "person": queries.EVERYONE,
        "currency": "USD",
    }
    settings = restored_bar(connection, store, settings) or settings
    show = drill_down.show_for(narrowing, None)
    rows, _warning = page.show_transactions(settings, None, show, store)
    line, is_hidden = page.show_total_line(None, None, settings, None, show, store)
    bar = page.show_narrowing_bar(store, settings)
    return [store, settings, rows, line, is_hidden, bar]


def restored_bar(
    connection: sqlite3.Connection, store: dict, settings: dict
) -> dict | None:
    """Give the settings the filter bar takes from a narrowed address."""
    from app.components import drill_down

    household = people.read_household(connection)
    return drill_down.bar_to_restore(store, settings, household)


# What a browser could send as a person: known, unknown, or damaged.
STRANGE_PEOPLE = (
    "everyone",
    "p1",
    "p2",
    "p1+p2",
    "X",
    "",
    "q",
    None,
    3,
    ["p1"],
    "p1" * 999,
)


def _saved_choices(connection: sqlite3.Connection) -> dict[str, object]:
    """Read saved settings and addresses back, damaged ones and strangers too."""
    from app.visuals import catalog, selection

    found: dict[str, object] = {}
    visual = catalog.find("money-flow")
    for damaged in (None, [], "text", {"dates": 3}, {"controls": 7}):
        found[f"settings {damaged!r}"] = saved_settings(connection, visual, damaged)
    for person in STRANGE_PEOPLE:
        name = repr(person)[:20]
        for key in ("money-flow", "where-money-went", "who-paid"):
            one = catalog.find(key)
            found[f"{key}, saved {name}"] = saved_settings(
                connection, one, {"person": person}
            )
        for part in (
            {"kind": "income", "person": person},
            {"kind": "spending", "counted_person": person},
            {"kind": "balance", "person": person},
            {"kind": "balance", "person": person, "account_id": 1},
        ):
            stored = {"place": "x", "part": part}
            found[f"selected {sorted(part)}, {part['kind']}, {name}"] = read_selection(
                connection, selection, stored
            )
        for field in ("person", "counted_person", "who"):
            kind = "income" if field == "person" else "spending"
            parameters = {
                "kind": kind,
                "start": "2026-01-01",
                "end": "2026-12-31",
                field: person,
            }
            found[f"address {field} {name}"] = read_address(connection, parameters)
    return found


def read_selection(
    connection: sqlite3.Connection, selection: types.ModuleType, stored: dict
) -> object:
    """Read a selection as the browser kept it."""
    household = people.read_household(connection)
    return selection.Selection.from_store(stored, household)


# --- Everything together ---------------------------------------------------------


def collect_texts(connection: sqlite3.Connection) -> dict[str, dict[str, str]]:
    """Collect every answer as whole text: figures, pages and links.

    Args:
        connection: The household's database, which the app must also be using.

    Returns:
        The three groups, each answer by its name.
    """
    figures = {
        name: as_text(value) for name, value in collect_figures(connection).items()
    }

    import dash

    pages = {}
    for page in dash.page_registry.values():
        pages[f"page {page['path']}"] = drawn_text(page["layout"]())
    for name, content in (*_accounts_opened(connection), *_grids(connection)):
        pages[name] = drawn_text(content)

    links = {}
    # One address of each kind is opened: they differ only in the month otherwise.
    addresses: dict[str, str] = {}
    for name, visual, settings, _refunds_choice, drawn in _drawn_visuals(connection):
        pages[name] = drawn_text(drawn)
        behind = []
        for point in _parts_in(pages[name]):
            words, address = selected_words(connection, point, visual, settings)
            behind.append([point, words, address])
            if address is not None and "person=" in address:
                addresses.setdefault(re.sub(r"&month=[^&]*", "", address), address)
        links[f"parts of {name}"] = as_text(behind)
    for address in sorted(addresses.values()):
        links[f"opens {address}"] = as_text(_opened(connection, address))
    for name, value in _saved_choices(connection).items():
        links[name] = as_text(value)
    return {"figures": figures, "pages": pages, "links": links}
