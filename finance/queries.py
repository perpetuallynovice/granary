"""Reading data for display. This module only reads; it never changes data.

Every spending and income report reads `v_effective_transactions` so a split
receipt is never counted twice (see `schema.sql`).

One exception, allowed by the constitution: `get_account_status` reads the
raw `transactions` and `investment_activity` tables. It answers "how current
is this account's bank data?", which is not a spending figure, and it must
ignore manual rows (typed in by hand), which the view would include.

Concepts used here:

- A CTE ("common table expression") is a named sub-query written
  `WITH filtered AS (...)`. The rest of the query then reads `filtered` as if
  it were a table. Every query in this module starts from the same one.
- A DataFrame is pandas' table type: named columns, one row per record. The
  figure layer (`app/figures/`) expects DataFrames.
- A "chart target" (`ChartTarget`) says what one clickable part of a chart
  stands for (for example "the rent bar", "Ana's salary in April", "what Ana paid
  in March" or "the Portland bubble"). A `Filters` can carry one, and then
  every query lists only the rows that part of the chart was drawn from. A
  clicked Map bubble is narrowed by the Map's OWN rule (`_place_treatment`,
  `_counts_in_bubble`, `_matches_place`), so its list always equals its
  bubble; `get_net_summary` adds up a bubble's list in the "with income"
  view, where "net spend" is spending minus income.
- Money columns are `int64` (whole cents). Whole-number columns that can be
  missing (such as `item_id`) use pandas' nullable `Int64` (capital I),
  because plain pandas turns a column with a gap into floats, and money must
  never become a float.
"""

import dataclasses
import datetime
import json
import re
import sqlite3
from collections.abc import Callable, Collection
from dataclasses import dataclass

import pandas as pd

from finance import (
    account_splits,
    account_totals,
    balance_history,
    brokerage_marks,
    carried,
    everybody,
    fx,
    investment_figures,
    investments,
    items,
    map_flights,
    map_math,
    marked_rows,
    market_movement,
    money_purpose,
    money_streams,
    outside_estimates,
    people,
    projections,
    schwab_files,
    settings,
    sign_history,
)
from finance.categories import NO_GROUP, UNCATEGORIZED_GROUP
from finance.map_flights import FlightLine
from finance.parsers import get_format
from finance.parsers.common import ACCOUNT_TYPE_LABELS, BANK_KIND, INVESTMENT_KIND

# These names are defined once in records.py (which cannot import this module
# without a circular import) and shared from there.
from finance.records import (
    CURRENCY_PATTERN,
    INCOME,
    REFUND,
    TRANSFER_CATEGORY,
    UNCATEGORIZED_CATEGORY,
)
from finance.refund_choice import ON_ARRIVAL, REFUND_CHOICES, WITH_PURCHASE
from finance.sync import links, reasons, snapshots

# The account's export format tells us which table holds its uploaded rows.
_ACCOUNT_FORMAT_SQL = "SELECT export_format FROM accounts WHERE account_id = ?"

# The latest uploaded bank row and the time of the upload it came from. Two
# rows on the same latest date may come from different uploads; the newest
# upload wins. Manual rows (`source = 'manual'`) are left out on purpose.
_LATEST_BANK_ROW_SQL = (
    "SELECT t.txn_date AS latest_date, u.uploaded_at"
    " FROM transactions AS t"
    " JOIN uploads AS u ON u.upload_id = t.upload_id"
    " WHERE t.account_id = ? AND t.source = 'bank'"
    " ORDER BY t.txn_date DESC, u.uploaded_at DESC, u.upload_id DESC"
    " LIMIT 1"
)

# How many pending rows the account's most recent upload left out.
_LAST_UPLOAD_PENDING_SQL = (
    "SELECT pending_skipped FROM uploads"
    " WHERE account_id = ?"
    " ORDER BY uploaded_at DESC, upload_id DESC"
    " LIMIT 1"
)


# --- Shared filter settings -------------------------------------------------

EVERYONE = map_math.EVERYONE
RESALE_PROCEEDS_SOURCE = "Resale proceeds"

# The Show choice on the Transactions page. The three values are also the words
# in the page address (`/transactions?show=money-in`), so they are plain text.
SHOW_ALL = "all"
SHOW_MONEY_OUT = "money-out"
SHOW_MONEY_IN = "money-in"
SHOW_CHOICES = (SHOW_ALL, SHOW_MONEY_OUT, SHOW_MONEY_IN)

# The currency every amount is shown and added up in, unless the filter bar
# says otherwise.
DEFAULT_REPORTING_CURRENCY = "USD"

# --- Chart targets (what a clicked bar stands for) --------------------------

TARGET_SPENDING = "spending"
TARGET_INCOME = "income"

# A Map bubble in its "Avg Spend / Week with Income" view lists spending AND
# income rows, so it needs a kind of its own (a spending target lists
# spending only).
TARGET_NET = "net"
TARGET_KINDS = (TARGET_SPENDING, TARGET_INCOME, TARGET_NET)

# A Map bubble is one place grouped at one of the Map's two levels; a clicked
# bubble carries the level so the list groups rows the way the bubble did.
TARGET_LEVELS = (map_math.LEVEL_CITY, map_math.LEVEL_COUNTRY)

# A month is written `YYYY-MM`; the second check keeps the month 01 to 12.
_TARGET_MONTH_PATTERN = re.compile(r"\d{4}-(\d{2})")
_FIRST_MONTH = 1
_LAST_MONTH = 12

# The text fields of a target, in the order they are written in a point.
# `place_id` is the one number; it is written between `counted_person` and
# `level` (see `as_point`).
_TARGET_TEXT_FIELDS = (
    "kind",
    "category",
    "category_group",
    "month",
    "person",
    "source",
    "counted_person",
    "level",
)
_TARGET_POINT_ORDER = (
    "kind",
    "category",
    "category_group",
    "month",
    "person",
    "source",
    "counted_person",
    "place_id",
    "level",
)
_TARGET_FIELD_NAMES = frozenset(_TARGET_POINT_ORDER)

# The first place id a database hands out; an id below it is never real.
_FIRST_PLACE_ID = 1


@dataclass(frozen=True)
class ChartTarget:
    """What one clickable part of a chart stands for.

    Checked when created, like `Filters`. Whether a person exists is NOT checked here:
    that needs the database, so it happens where a target comes in from outside (a page
    address, a selection).

    Attributes:
        kind: `spending`, `income`, or `net` (a Map bubble that lists both
            spending and income).
        category: Only rows of this exact category (spending only; an income
            bar names a `source` instead).
        category_group: Only rows whose category is in this group (spending
            only; a group bar on the Dashboard names it).
        month: Only rows dated in this month, written `YYYY-MM`.
        person: Only rows whose `paid_by` is exactly this set of people. What several
            paid together is a set of its own here, unlike in the filter bar.
        source: Only rows whose income source is this (income only).
        counted_person: Only what this person PAID, as "Who paid" counts it: the
            spending that counts toward them (who funded it, else who paid) and,
            for a person, the counted half of each transfer they sent to or
            received from another person. A set of several people gives the shared
            money's spending (spending only; never together with `person`).
        place_id: Only rows in this Map bubble: the row's place, grouped at
            `level`, has this id (a whole number from 1 up).
        level: `city` or `country`; set together with `place_id`.
    """

    kind: str
    category: str | None = None
    category_group: str | None = None
    month: str | None = None
    person: str | None = None
    source: str | None = None
    counted_person: str | None = None
    place_id: int | None = None
    level: str | None = None

    def __post_init__(self) -> None:
        """Refuse a target that makes no sense.

        Raises:
            ValueError: Naming the field and what it may hold.
        """
        if self.kind not in TARGET_KINDS:
            allowed = ", ".join(TARGET_KINDS)
            raise ValueError(f"kind must be one of: {allowed}; got {self.kind!r}")
        if self.category is not None and self.kind != TARGET_SPENDING:
            raise ValueError("category is for a spending target only")
        if self.category_group is not None and self.kind != TARGET_SPENDING:
            raise ValueError("category_group is for a spending target only")
        if self.source is not None and self.kind != TARGET_INCOME:
            raise ValueError("source is for an income target only")
        if self.person is not None:
            _refuse_empty_person("person", self.person)
        if self.month is not None and not _is_valid_month(self.month):
            raise ValueError(f"month must look like 2026-04; got {self.month!r}")
        self._check_counted_person()
        self._check_place()

    def _check_counted_person(self) -> None:
        """Refuse a `counted_person` that does not fit the rest of the target.

        Raises:
            ValueError: If it is set on a non-spending target, is empty, or is set
                together with `person`.
        """
        if self.counted_person is None:
            return
        if self.kind != TARGET_SPENDING:
            raise ValueError("counted_person is for a spending target only")
        _refuse_empty_person("counted_person", self.counted_person)
        if self.person is not None:
            raise ValueError("counted_person cannot be used together with person")

    def _check_place(self) -> None:
        """Refuse a bubble target (`place_id` and `level`) that is half-made.

        Raises:
            ValueError: If only one of `place_id` and `level` is set, either
                is not allowed, a place target holds anything but its kind,
                place and level, or a `net` target has no place.
        """
        has_place = self.place_id is not None or self.level is not None
        if not has_place:
            if self.kind == TARGET_NET:
                raise ValueError("a net target needs a place (place_id and level)")
            return
        if self.place_id is None:
            raise ValueError("level needs a place_id")
        if self.level is None:
            raise ValueError("place_id needs a level")

        # A bool is an int in Python (True == 1), so it is refused by name.
        if type(self.place_id) is not int or self.place_id < _FIRST_PLACE_ID:
            raise ValueError(
                f"place_id must be a whole number from 1 up; got {self.place_id!r}"
            )
        if self.level not in TARGET_LEVELS:
            allowed = ", ".join(TARGET_LEVELS)
            raise ValueError(f"level must be one of: {allowed}; got {self.level!r}")
        if self.kind == TARGET_INCOME:
            raise ValueError("a place target is for spending or net, not income")
        other_fields = (
            self.category,
            self.category_group,
            self.month,
            self.person,
            self.source,
            self.counted_person,
        )
        if any(value is not None for value in other_fields):
            raise ValueError("a place target holds only kind, place_id and level")

    def as_point(self) -> dict[str, str | int]:
        """Write the target as the small dict a chart keeps in `customdata`.

        Returns:
            Only the fields that are set, for example
            `{"kind": "spending", "category": "rent"}`. `place_id` stays a
            whole number; every other value is text.
        """
        point: dict[str, str | int] = {}
        for field_name in _TARGET_POINT_ORDER:
            value = getattr(self, field_name)
            if value is not None:
                point[field_name] = value
        return point

    @classmethod
    def from_point(cls, data: object) -> ChartTarget | None:
        """Read a target back from a dict made by `as_point`.

        Args:
            data: Anything; a click on a point with no target gives None.

        Returns:
            The target, or None when `data` is not a valid target (not a dict,
            an unknown key, a value of the wrong type, or a value that fails
            the checks). Every value is text except `place_id`, which must be
            a whole number.
        """
        if not isinstance(data, dict):
            return None
        for key, value in data.items():
            if key not in _TARGET_FIELD_NAMES:
                return None
            if key in _TARGET_TEXT_FIELDS and not isinstance(value, str):
                return None
            if key == "place_id" and type(value) is not int:
                return None
        try:
            return cls(**data)
        except ValueError, TypeError:
            return None


def _refuse_empty_person(name: str, person: object) -> None:
    """Refuse a person that cannot be an id at all.

    Args:
        name: The field, for the message.
        person: What the field holds.

    Raises:
        ValueError: If it is not text, or empty.
    """
    if not isinstance(person, str) or not person:
        raise ValueError(f"{name} must be the id of a person; got {person!r}")


def _is_valid_month(month: str) -> bool:
    """Say whether text is a month written `YYYY-MM` with month 01 to 12.

    Args:
        month: The text to check.

    Returns:
        True if it is a valid month.
    """
    match = _TARGET_MONTH_PATTERN.fullmatch(month)
    if match is None:
        return False
    return _FIRST_MONTH <= int(match.group(1)) <= _LAST_MONTH


@dataclass(frozen=True)
class Filters:
    """The settings every query starts from: dates, person, and optional narrowing.

    Checked when created, so a bad range fails here with a clear message
    instead of quietly returning nothing.

    Attributes:
        start_date: First day included.
        end_date: Last day included.
        person: `everyone` or a person's id, matched on the row's `paid_by`. A row
            that several people paid together appears only under `everyone`.
            Whether the person exists is checked where the id comes in from
            outside, because that needs the database.
        account_id: Only this account, or None for all.
        category: Only this exact category, or None for all.
        category_group: Only categories in this group, or None for all.
        search: Text to find in the description, category, or notes (capitals
            ignored), or None. Empty text counts as None.
        currency: The reporting currency: every amount in a result is
            converted to it (three capital letters, default USD).
        show: `all` (nothing narrowed), `money-out` (amounts below zero), or
            `money-in` (amounts above zero). The last two never include a
            row categorized `transfer`.
        target: What a clicked chart part stands for, or None. Only rows
            from that part of the chart are kept, after conversion, so each
            kept row has the chart's own amount. A spending or net target
            needs `show` = `all`; an income target needs `show` = `money-in`.
        refunds: How a linked refund counts: `with_purchase` (in its purchase's
            month) or `on_arrival` (in its own month). See `refund_choice.py`.
    """

    start_date: datetime.date
    end_date: datetime.date
    person: str = EVERYONE
    account_id: int | None = None
    category: str | None = None
    category_group: str | None = None
    search: str | None = None
    currency: str = DEFAULT_REPORTING_CURRENCY
    show: str = SHOW_ALL
    target: ChartTarget | None = None
    refunds: str = WITH_PURCHASE

    def __post_init__(self) -> None:
        """Refuse bad settings.

        Raises:
            TypeError: If a date is not a plain `datetime.date`.
            ValueError: If the start is after the end, the person is empty, the
                currency is not three capital letters, or `show` or `refunds` is
                not one of its choices.
        """
        # `type(...) is` rather than isinstance: a datetime is also a date,
        # and a time of day here would break date comparisons.
        for name in ("start_date", "end_date"):
            value = getattr(self, name)
            if type(value) is not datetime.date:
                raise TypeError(f"{name} must be a datetime.date, got {value!r}")

        if self.start_date > self.end_date:
            raise ValueError(
                f"start_date {self.start_date} is after end_date {self.end_date}"
            )
        _refuse_empty_person("person", self.person)
        if CURRENCY_PATTERN.fullmatch(self.currency) is None:
            raise ValueError(
                f"currency must be three capital letters; got {self.currency!r}"
            )
        if self.show not in SHOW_CHOICES:
            allowed = ", ".join(SHOW_CHOICES)
            raise ValueError(f"show must be one of: {allowed}; got {self.show!r}")
        if self.refunds not in REFUND_CHOICES:
            allowed = ", ".join(REFUND_CHOICES)
            raise ValueError(f"refunds must be one of: {allowed}; got {self.refunds!r}")

        # Money out would drop the refunds that lower a spending bar (and the
        # income rows a net bubble lists), and an income bar is exactly what
        # Money in adds up, so each kind of target works with one Show choice
        # only.
        if self.target is not None:
            self._check_target_with_show(self.target)

    def _check_target_with_show(self, target: ChartTarget) -> None:
        """Refuse a target whose kind does not fit the Show choice.

        Args:
            target: The target to check.

        Raises:
            ValueError: If a spending or net target is not on `all`, or an
                income target is not on `money-in`.
        """
        needed_show = SHOW_MONEY_IN if target.kind == TARGET_INCOME else SHOW_ALL
        if self.show != needed_show:
            raise ValueError(
                f"a {target.kind} target needs show to be {needed_show!r}; "
                f"got {self.show!r}"
            )

    @classmethod
    def for_year(cls, year: int, person: str = EVERYONE) -> Filters:
        """Make filters for one calendar year.

        Args:
            year: The year, such as 2025.
            person: `everyone` or a person's id.

        Returns:
            Filters from 1 January to 31 December of that year.
        """
        return cls(datetime.date(year, 1, 1), datetime.date(year, 12, 31), person)


# The start of every query. `(? IS NULL OR column = ?)` switches a filter off
# when its value is None, so the SQL text never changes and no value is ever
# pasted into it. `instr` finds plain text with no wildcards to escape (unlike
# LIKE, where % and _ mean "anything"). SQLite's lower() only lowers A-Z,
# which is enough for bank descriptions.
#
# The last condition is the Show choice. It lives here, in the one shared
# start of every query, so the Transactions grid and the Money in total use a
# single definition of "money in" (a row that is more than zero and is not a
# transfer). A row with no category still counts as "not a transfer", which is
# why the category is wrapped in coalesce().
#
# Which date the range is about: a linked refund COUNTS on its
# purchase's date (`counts_on`) but HAPPENED on its own (`txn_date`). Every total and
# chart goes by `counts_on`; a plain list goes by the real date. For every other row
# the two dates are the same.
_FILTER_CONDITIONS = """
    WHERE (CASE WHEN ? THEN txn_date ELSE counts_on END) BETWEEN ? AND ?
      AND (? IS NULL OR paid_by = ?)
      AND (? IS NULL OR account_id = ?)
      AND (? IS NULL OR category = ?)
      AND (? IS NULL OR category_group = ?)
      AND (? IS NULL OR instr(lower(description), ?) > 0
                     OR instr(lower(category), ?) > 0
                     OR instr(lower(coalesce(notes, '')), ?) > 0
                     OR EXISTS (SELECT 1 FROM json_each(extra_categories)
                                WHERE instr(lower(value), ?) > 0))
      AND (? = 'all'
           OR (coalesce(category, '') <> ?
               AND ((? = 'money-in' AND amount_cents > 0)
                    OR (? = 'money-out' AND amount_cents < 0))))
)
"""
_FILTERED_CTE = (
    "WITH filtered AS (SELECT * FROM v_effective_transactions" + _FILTER_CONDITIONS
)
# The same start, reading the view that counts a linked refund when it arrived.
# Two fixed texts, because a view's name cannot be a `?` value.
_FILTERED_ON_ARRIVAL_CTE = (
    "WITH filtered AS (SELECT * FROM v_refunds_when_they_arrived" + _FILTER_CONDITIONS
)
_CTE_FOR_REFUNDS = {
    WITH_PURCHASE: _FILTERED_CTE,
    ON_ARRIVAL: _FILTERED_ON_ARRIVAL_CTE,
}


def _filter_parameters(
    filters: Filters, by_real_date: bool = False
) -> tuple[object, ...]:
    """List the values for the `?` marks in `_FILTERED_CTE`, in order.

    Args:
        filters: The settings to apply.
        by_real_date: True to go by the bank's own dates (a plain list), False to go
            by the dates the rows count on (every total and chart).

    Returns:
        The choice of date, the ISO dates, then person, account, category, and
        category group (each twice), then the search text (once for the NULL
        check, once per searched column), then the Show choice, the transfer
        category, and the Show choice twice more.
    """
    person = None if filters.person == EVERYONE else filters.person

    # Empty or spaces-only search text means "no search".
    search = None
    if filters.search is not None and filters.search.strip() != "":
        search = filters.search.strip().lower()

    return (
        by_real_date,
        filters.start_date.isoformat(),
        filters.end_date.isoformat(),
        person,
        person,
        filters.account_id,
        filters.account_id,
        filters.category,
        filters.category,
        filters.category_group,
        filters.category_group,
        search,
        search,
        search,
        search,
        search,
        filters.show,
        TRANSFER_CATEGORY,
        filters.show,
        filters.show,
    )


def _fits_filters(row: dict, filters: Filters) -> bool:
    """Say whether a marked brokerage row passes the filters.

    Such a row is not in the view, so `_FILTER_CONDITIONS` cannot test it. This is the
    same test in Python. Whoever changes one of them has to change the other
    (`tests/test_marked_income.py` compares them).

    Args:
        row: A row from `marked_rows.py`.
        filters: The settings to apply.

    Returns:
        True when the SQL conditions would keep it.
    """
    person = None if filters.person == EVERYONE else filters.person
    narrowed = {
        "paid_by": person,
        "account_id": filters.account_id,
        "category": filters.category,
        "category_group": filters.category_group,
    }
    for column, wanted in narrowed.items():
        if wanted is not None and row[column] != wanted:
            return False

    first, last = filters.start_date.isoformat(), filters.end_date.isoformat()
    if not first <= row["counts_on"] <= last:
        return False
    search = (filters.search or "").strip().lower()
    if search not in row["description"].lower() and search not in (
        row["category"].lower()
    ):
        return False

    if filters.show == SHOW_ALL:
        return True
    is_money_in = row["amount_cents"] > 0
    is_wanted = is_money_in == (filters.show == SHOW_MONEY_IN)
    return is_wanted and row["category"] != TRANSFER_CATEGORY


def count_rows_decided_by_rule(
    connection: sqlite3.Connection, filters: Filters
) -> dict[int, int]:
    """Count, for each rule, the rows in range whose category it decided.

    Used by `rules.list_rules`. A row corrected by hand, or paired as a
    transfer, is decided by that, not by a rule, so it is not counted.

    Args:
        connection: An open connection from `db.connect()`.
        filters: The settings to apply.

    Returns:
        A dict from `rule_id` to the number of rows; rules that decided
        nothing are missing.
    """
    sql = (
        _FILTERED_CTE
        + "SELECT rule_id, COUNT(*) AS rows_decided FROM filtered"
        + " WHERE rule_id IS NOT NULL GROUP BY rule_id"
    )
    rows = connection.execute(sql, _filter_parameters(filters)).fetchall()
    return {row["rule_id"]: row["rows_decided"] for row in rows}


def to_frame(
    rows: list[dict[str, object]], columns: list[str], dtypes: dict[str, str]
) -> pd.DataFrame:
    """Build a DataFrame with exactly these columns and explicit types.

    Naming the columns means an empty result still has every column. Setting
    the types on purpose means money can never silently become a float.
    Every `finance/` function that returns a DataFrame builds it here, so
    this safeguard lives in one place.

    Args:
        rows: One dict per row.
        columns: The column names, in order.
        dtypes: A pandas type for each column that needs one.

    Returns:
        The DataFrame.
    """
    # `dtype=object` keeps every value as Python gave it for now. Letting
    # pandas guess would turn an id column with a gap into floats first.
    frame = pd.DataFrame(rows, columns=columns, dtype=object)

    # Several queries share one dtype table, so skip entries for columns this
    # particular frame does not have.
    types_to_apply = {}
    for column, dtype in dtypes.items():
        if column in columns:
            types_to_apply[column] = dtype
    return frame.astype(types_to_apply)


# --- Rows ---------------------------------------------------------------------

# The columns of `get_transactions`, in the order a screen will show them.
TRANSACTION_COLUMNS = [
    "transaction_id",
    "split_id",
    "piece_number",
    "txn_date",
    "account_id",
    "account_name",
    "account_type",
    "amount_cents",
    "currency",
    "description",
    "category",
    # The category's group, and the Review page's flags. The two
    # flags are 0 or 1; `review_reason` is rule, monthly, none, or missing.
    "category_group",
    "is_monthly",
    "needs_review",
    "review_reason",
    "notes",
    "paid_by",
    "funded_by",
    "for_whom",
    "money_in_kind",
    "item_id",
    "item_role",
    "item_name",
    "source",
    "has_split_history",
    "original_amount_cents",
    "piece_count",
    # Where the category came from (hand, transfer, monthly, rule, remembered,
    # claude, or none), and the rule that decided it. `remembered` came from shop
    # memory; `claude` is a suggestion Claude saved for a shop it
    # knows.
    "category_source",
    "rule_id",
    "rule_pattern",
    # Which confirmed transfer pair the row is in, and the other row of it.
    "transfer_pair_id",
    "transfer_made_by",
    "transfer_partner_id",
    "partner_txn_date",
    "partner_account_name",
    # Where the row happened and how the Map treats it. The place
    # comes from a correction or a stay; `flight_id` names a flight the row
    # belongs to.
    "place_id",
    "place_name",
    "place_source",
    "omit_from_map",
    "flight_id",
    # The bank's own category text (or missing).
    "bank_category",
    # Claude's stored suggestion as saved, whatever decided the
    # row (missing when Claude made none). `claude_knows_merchant` is 1 or 0;
    # `claude_clue` is name, note, place, or surrounding_rows.
    "claude_category",
    "claude_note",
    "claude_knows_merchant",
    "claude_clue",
    "claude_saved_at",
    # How Claude decided, in its own words (missing for an older one).
    "claude_how_decided",
    # The other categories the row belongs to, as a JSON list (text;
    # `extra_categories.names_from_json` reads it), and where they come from: hand,
    # rule, or missing. No total ever uses them.
    "extra_categories",
    "extras_source",
    # The date the row counts on (a linked refund's is its purchase's),
    # the refund's link and whether it is on hold, the purchase's date, a purchase's
    # refunds, and the "No purchase" answer. `kind_is_default` is 1 when only the
    # account's type made money in a refund or income.
    "counts_on",
    "refund_link_id",
    "refund_link_on_hold",
    "purchase_txn_date",
    "refund_count",
    "latest_refund_date",
    "has_no_purchase",
    "kind_is_default",
    # The amount converted to the reporting currency, or missing ("no rate").
    "reporting_currency",
    "reporting_amount_cents",
    # In the list behind a "Who paid" dot, `sent:` or `received:` and a person's id on a
    # transfer; empty on every other row. Worked out when the list is read.
    "paid_note",
]

# What a `paid_note` starts with; the other person's id follows.
PAID_NOTE_SENT = "sent:"
PAID_NOTE_RECEIVED = "received:"
# A linked refund that arrived with somebody else. Two ids follow, such as
# `refund-sent:p1:p2`: the buyer, then who received it. "Even" is the buyer's list of a
# month that holds both the purchase and the arrival: the refund lowers what they paid
# and the sending raises it again, by the same amount.
PAID_NOTE_REFUND_SENT = "refund-sent:"
PAID_NOTE_REFUND_RECEIVED = "refund-received:"
PAID_NOTE_REFUND_EVEN = "refund-even:"

# Whole cents are int64; whole numbers that can be missing are nullable Int64.
_TRANSACTION_DTYPES = {
    "transaction_id": "int64",
    "split_id": "Int64",
    "piece_number": "Int64",
    "account_id": "int64",
    "amount_cents": "int64",
    "item_id": "Int64",
    "has_split_history": "int64",
    "is_monthly": "int64",
    "needs_review": "int64",
    "original_amount_cents": "int64",
    "piece_count": "Int64",
    "rule_id": "Int64",
    "transfer_pair_id": "Int64",
    "transfer_partner_id": "Int64",
    "place_id": "Int64",
    "omit_from_map": "int64",
    "flight_id": "Int64",
    "claude_knows_merchant": "Int64",
    "refund_link_id": "Int64",
    "refund_link_on_hold": "int64",
    "refund_count": "int64",
    "has_no_purchase": "int64",
    "kind_is_default": "Int64",
    "reporting_amount_cents": "Int64",
}

# The two reporting columns are worked out in Python (`fx.add_reporting_amounts`),
# so they are not part of the SQL.
_COMPUTED_COLUMNS = ("reporting_currency", "reporting_amount_cents", "paid_note")
_VIEW_COLUMNS = [name for name in TRANSACTION_COLUMNS if name not in _COMPUTED_COLUMNS]
_SELECT_TRANSACTION_COLUMNS = "SELECT " + ", ".join(_VIEW_COLUMNS)

# Every piece of a split receipt. Converting a receipt shares the converted total
# over ALL its pieces, so a filter that hides some pieces must not change anyone's
# share. The siblings are found by receipt, not by date: the pieces of a broken-up
# refund can count in different months.
_SELECT_PIECES_SQL = (
    "SELECT transaction_id, split_id, txn_date, currency, amount_cents,"
    " original_amount_cents FROM v_effective_transactions"
    " WHERE split_id IS NOT NULL"
)
# `json_each` turns a JSON list, given as one text value, into rows, so any number of
# receipts fits one fixed SQL text.
_PIECES_OF_RECEIPTS_SQL = (
    _SELECT_PIECES_SQL + " AND transaction_id IN (SELECT value FROM json_each(?))"
)
_PIECES_OF_RECEIPT_SQL = _SELECT_PIECES_SQL + " AND transaction_id = ?"

_TRANSACTIONS_SQL = (
    _SELECT_TRANSACTION_COLUMNS
    + " FROM filtered ORDER BY txn_date, transaction_id, piece_number"
)

# The linked refunds whose money came to other people than the buyer.
# `paid_by` and `funded_by` of a linked refund are its purchase's; the columns whose
# names start with `own_` say whom it would count for by itself. A link on hold has no
# effect, and a deleted purchase puts its link on hold.
_REFUNDS_SENT_SQL = (
    _FILTERED_CTE
    + _SELECT_TRANSACTION_COLUMNS
    + ", coalesce(own_funded_by, own_paid_by) AS arrived_with FROM filtered"
    + " WHERE refund_link_id IS NOT NULL AND refund_link_on_hold = 0"
    + " AND coalesce(own_funded_by, own_paid_by) <> coalesce(funded_by, paid_by)"
    + " ORDER BY txn_date, transaction_id, piece_number"
)

_EFFECTIVE_ROW_SQL = (
    _SELECT_TRANSACTION_COLUMNS
    # `IS ?` matches NULL as well as a number, so one SQL string covers both
    # whole rows (split_id NULL) and pieces.
    + " FROM v_effective_transactions WHERE transaction_id = ? AND split_id IS ?"
)

# The same row as the other refund choice shows it.
_ROW_ON_ARRIVAL_SQL = (
    _SELECT_TRANSACTION_COLUMNS
    + " FROM v_refunds_when_they_arrived WHERE transaction_id = ? AND split_id IS ?"
)

_ROWS_OF_TRANSACTIONS_SQL = (
    _SELECT_TRANSACTION_COLUMNS
    # Whom a cost is for is no column of the list; a trial link compares it as well.
    + ", for_people FROM v_effective_transactions"
    + " WHERE transaction_id IN (SELECT value FROM json_each(?))"
    + " ORDER BY txn_date, transaction_id, piece_number"
)

_SPLIT_ORIGINAL_SQL = (
    _SELECT_TRANSACTION_COLUMNS
    + " FROM v_effective_transactions"
    + " WHERE transaction_id = ? AND split_id IS NOT NULL"
    + " ORDER BY piece_number"
)


def _add_reporting(
    connection: sqlite3.Connection,
    rows: list[dict],
    pieces: list[dict],
    reporting_currency: str,
) -> list[dict]:
    """Add the converted amount to rows read from the view.

    Args:
        connection: An open connection from `db.connect()`.
        rows: Row dicts read from `v_effective_transactions`.
        pieces: Every piece of every split receipt among them.
        reporting_currency: The currency to convert into.

    Returns:
        Copies of the rows with `reporting_currency` and
        `reporting_amount_cents` (None when there is no rate).
    """
    currencies = {row["currency"] for row in rows} | {reporting_currency}
    rate_book = fx.load_rate_book(connection, currencies)
    converted = fx.add_reporting_amounts(rows, pieces, reporting_currency, rate_book)
    for row in converted:
        row["paid_note"] = ""
    return converted


def _pieces_of_receipts(connection: sqlite3.Connection, rows: list[dict]) -> list[dict]:
    """Read all the pieces of every broken-up receipt among some rows.

    Args:
        connection: An open connection from `db.connect()`.
        rows: Row dicts read from the view.

    Returns:
        Every piece of those receipts; empty when no row is a piece.
    """
    receipt_ids = {row["transaction_id"] for row in rows if row["split_id"] is not None}
    if not receipt_ids:
        return []
    piece_rows = connection.execute(
        _PIECES_OF_RECEIPTS_SQL, (json.dumps(sorted(receipt_ids)),)
    ).fetchall()
    return [dict(row) for row in piece_rows]


def _in_usual_order(row: dict) -> tuple[str, int, int]:
    """Give what the rows of a list are sorted by, like the SQL text does."""
    # A whole row has no piece number; 0 stands in for it, because None has no order.
    return row["txn_date"], row["transaction_id"], row["piece_number"] or 0


def _with_marks(
    connection: sqlite3.Connection, rows: list[dict], filters: Filters
) -> list[dict]:
    """Add what people said about brokerage money and gifts.

    Args:
        connection: An open connection from `db.connect()`.
        rows: The rows of the view that pass the filters; changed in place.
        filters: The same filters.

    Returns:
        The rows, with three things more. Every marked deposit is a row of its own. A
        bank row that is a gift has `gift_for`. A bank deposit that may be the other
        half of a brokerage row has `is_held_back`. While nothing is marked, the rows
        stay exactly as they were.
    """
    gifts = marked_rows.read_bank_gifts(connection)
    marks = brokerage_marks.read_marks(connection)
    for row in rows:
        if row["transaction_id"] in gifts:
            row["gift_for"] = gifts[row["transaction_id"]]
        if row["transaction_id"] in marks.held_back:
            row["is_held_back"] = True
    if not marks:
        return rows
    added = marked_rows.read_income(connection, marks, _VIEW_COLUMNS)
    found = [row for row in added if _fits_filters(row, filters)]
    return sorted([*rows, *found], key=_in_usual_order)


def _converted_rows(
    connection: sqlite3.Connection, filters: Filters, by_real_date: bool = False
) -> list[dict]:
    """Read the filtered rows and convert them to the reporting currency.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, optional narrowing, and the reporting currency.
        by_real_date: True for a plain list, which goes by the bank's own dates.
            False for every total, chart and clicked chart part: a linked refund then
            counts the way `filters.refunds` says.

    Returns:
        Row dicts (oldest first) with the view's columns plus
        `reporting_currency` and `reporting_amount_cents`.
    """
    # The People chart ignores the filter bar's person (it always shows
    # everybody), so a clicked People point must too, or its list would disagree with
    # the point. Switching the person off here, in the one shared read, means
    # every caller (the grid and the totals) gets it, and `app/` needs no rule.
    read_filters = filters
    if filters.target is not None and filters.target.counted_person is not None:
        read_filters = dataclasses.replace(filters, person=EVERYONE)

    # A plain list has no "counts as", so the refund choice says nothing about it: it
    # always shows the rows as the household filed them.
    refunds = WITH_PURCHASE if by_real_date else filters.refunds
    sql_rows = connection.execute(
        _CTE_FOR_REFUNDS[refunds] + _TRANSACTIONS_SQL,
        _filter_parameters(read_filters, by_real_date),
    ).fetchall()
    rows = _with_marks(connection, [dict(row) for row in sql_rows], read_filters)
    pieces = _pieces_of_receipts(connection, rows)
    converted_rows = _add_reporting(connection, rows, pieces, filters.currency)

    # A clicked chart part narrows the list LAST, after conversion: a split
    # piece keeps the share converted together with its siblings, and every
    # kept row carries the chart's own amount.
    if filters.target is None:
        return converted_rows
    narrowed_rows = _narrow_to_target(connection, converted_rows, filters.target)
    if filters.target.counted_person is None:
        return narrowed_rows
    with_refunds = _with_refunds_sent(connection, narrowed_rows, read_filters)
    return _with_wires_sent(connection, with_refunds, read_filters)


def read_converted_rows(connection: sqlite3.Connection, filters: Filters) -> list[dict]:
    """Read the rows every total and chart adds up.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, optional narrowing, and the reporting currency.

    Returns:
        Row dicts, oldest first, each with its converted amount.
    """
    return _converted_rows(connection, filters)


# How a query gets its rows. Usually by reading them. Overview shows
# many charts of the same rows, so it hands in a function that reads them once and
# keeps them (`finance/kept_results.py`).
RowReader = Callable[[sqlite3.Connection, Filters], list[dict]]


def _narrow_to_target(
    connection: sqlite3.Connection, rows: list[dict], target: ChartTarget
) -> list[dict]:
    """Keep only the converted rows that belong to a clicked chart part.

    Args:
        connection: An open connection from `db.connect()`.
        rows: Converted row dicts.
        target: What the clicked part of the chart stands for.

    Returns:
        The rows that pass `_matches_target` and, for a Map bubble,
        `_matches_place` too, in their original order.
    """
    # A Map bubble also needs the category settings and the places. They are
    # read once here, not once per row.
    modes: dict[str, str] = {}
    places_by_id: dict[int, dict] = {}
    if target.place_id is not None:
        modes = _read_map_modes(connection)
        places_by_id = _read_places_by_id(connection)

    # What a person paid also holds the transfers they sent or received.
    notes: dict[int, str] = {}
    household = people.read_household(connection)
    if household.is_person(target.counted_person):
        notes = _transfer_notes(connection, target.counted_person, household)

    narrowed_rows = []
    for row in rows:
        note = notes.get(row["transaction_id"])
        if note is not None:
            if target.month is None or row["counts_on"][:7] == target.month:
                row["paid_note"] = note
                narrowed_rows.append(row)
            continue
        if not _matches_target(row, target):
            continue
        if target.place_id is not None:
            if not _matches_place(row, target, modes, places_by_id):
                continue
        narrowed_rows.append(row)
    return narrowed_rows


def _transfer_notes(
    connection: sqlite3.Connection, person: str, household: people.Household
) -> dict[int, str]:
    """Find the transfers between people that move what one person paid.

    Args:
        connection: An open connection from `db.connect()`.
        person: A person's id.
        household: Says who is one single person.

    Returns:
        `{transaction_id of the counted half: note}`, where the note is
        `sent:<the receiver's id>` or `received:<the sender's id>`. These are the
        same halves, and the same pairs, that `get_person_transfers` adds up.
    """
    notes = {}
    for pair in read_confirmed_pairs(connection).values():
        if not pair.is_person_to_person(household):
            continue
        counted_id = pair.counted_half.transaction_id
        if pair.out_half.owner == person:
            notes[counted_id] = PAID_NOTE_SENT + pair.in_half.owner
        elif pair.in_half.owner == person:
            notes[counted_id] = PAID_NOTE_RECEIVED + pair.out_half.owner
    return notes


@dataclass(frozen=True)
class RefundSent:
    """A linked refund whose money arrived with somebody other than the buyer.

    Attributes:
        row: The refund's converted row. `txn_date` is the day it arrived.
        buyer: The person the purchase, and so the refund, counts for.
        receiver: The person whose account the money came to.
    """

    row: dict
    buyer: str
    receiver: str


def read_refunds_sent(
    connection: sqlite3.Connection, filters: Filters
) -> list[RefundSent]:
    """Find the refunds that count as money sent from the buyer to somebody else.

    Ana buys shoes and the refund arrives on Ben's account. The refund lowers what Ana
    paid, though Ben has the money. So the same amount counts as sent from Ana to Ben,
    on the day it arrived. When Ben gives it to Ana later, both are even again.

    Not when either side is several people, and not when refunds count when they
    arrived: then the refund lowers what Ben paid by itself.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Which rows, by the day the refund ARRIVED. The person is ignored.

    Returns:
        The refunds, oldest first, each with its amount converted.
    """
    if filters.refunds != WITH_PURCHASE:
        return []
    everyone = dataclasses.replace(filters, person=EVERYONE)
    found = connection.execute(
        _REFUNDS_SENT_SQL, _filter_parameters(everyone, by_real_date=True)
    )
    household = people.read_household(connection)
    rows = [
        row
        for row in map(dict, found)
        if counts_as_spending(row)
        and household.is_person(counted_person(row))
        and household.is_person(row["arrived_with"])
    ]
    pieces = _pieces_of_receipts(connection, rows)
    converted = _add_reporting(connection, rows, pieces, filters.currency)
    return [
        RefundSent(row, counted_person(row), row["arrived_with"]) for row in converted
    ]


def _with_refunds_sent(
    connection: sqlite3.Connection, rows: list[dict], filters: Filters
) -> list[dict]:
    """Add the refunds that arrived with somebody else to the list behind a dot.

    Without them the list would not add up to the dot. A refund stands in the list of
    its purchase's month already, as the buyer's. It is added in the month it arrived,
    for the buyer and for the person who received it.

    Args:
        connection: An open connection from `db.connect()`.
        rows: The rows of the list so far.
        filters: The list's filters, whose target has a `counted_person`.

    Returns:
        The rows with the refunds among them, in the usual order.
    """
    target = filters.target
    by_key = {(row["transaction_id"], row["split_id"]): row for row in rows}
    for refund in read_refunds_sent(connection, filters):
        row = refund.row
        if target.month is not None and row["txn_date"][:7] != target.month:
            continue
        key = (row["transaction_id"], row["split_id"])
        if target.counted_person == refund.receiver:
            start = PAID_NOTE_REFUND_RECEIVED
        elif target.counted_person != refund.buyer:
            continue
        else:
            start = PAID_NOTE_REFUND_EVEN if key in by_key else PAID_NOTE_REFUND_SENT
        row["paid_note"] = f"{start}{refund.buyer}:{refund.receiver}"
        by_key[key] = row
    return sorted(by_key.values(), key=_in_usual_order)


@dataclass(frozen=True)
class WireSent:
    """Money that one person sent from a brokerage account to somebody else's account.

    Attributes:
        row: The wire as a converted row.
        sender: The person whose brokerage account it left.
        receiver: The person who got it, on an account outside the app.
    """

    row: dict
    sender: str
    receiver: str


def read_wires_sent(connection: sqlite3.Connection, filters: Filters) -> list[WireSent]:
    """Find the marked wires that moved money between two people.

    A wire to one's own account outside the app moves nothing between people. Neither
    does one from an account of several people, like any other transfer from there.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Which wires, by their day. The person is ignored.

    Returns:
        The wires, oldest first, each with its amount converted.
    """
    marks = brokerage_marks.read_marks(connection)
    if not marks:
        return []
    everyone = dataclasses.replace(filters, person=EVERYONE)
    household = people.read_household(connection)
    rows = [
        row
        for row in marked_rows.read_sent(connection, marks, _VIEW_COLUMNS)
        if household.is_person(row["paid_by"])
        and row["paid_by"] != row["sent_to"]
        and _fits_filters(row, everyone)
    ]
    converted = _add_reporting(connection, rows, [], filters.currency)
    return [WireSent(row, row["paid_by"], row["sent_to"]) for row in converted]


def _with_wires_sent(
    connection: sqlite3.Connection, rows: list[dict], filters: Filters
) -> list[dict]:
    """Add the marked wires to the list behind a "Who paid" dot.

    Args:
        connection: An open connection from `db.connect()`.
        rows: The rows of the list so far.
        filters: The list's filters, whose target has a `counted_person`.

    Returns:
        The rows with the wires among them, in the usual order.
    """
    target = filters.target
    found = []
    for wire in read_wires_sent(connection, filters):
        if target.month is not None and wire.row["counts_on"][:7] != target.month:
            continue
        if target.counted_person == wire.sender:
            wire.row["paid_note"] = PAID_NOTE_SENT + wire.receiver
        elif target.counted_person == wire.receiver:
            wire.row["paid_note"] = PAID_NOTE_RECEIVED + wire.sender
        else:
            continue
        found.append(wire.row)
    return sorted([*rows, *found], key=_in_usual_order) if found else rows


def _transaction_frame(
    connection: sqlite3.Connection, rows: list[dict]
) -> pd.DataFrame:
    """Turn row dicts into the standard transactions DataFrame.

    Args:
        connection: An open connection from `db.connect()`; used only to name
            the brokerage half of a bank-to-brokerage transfer.
        rows: Row dicts holding exactly the `TRANSACTION_COLUMNS`.

    Returns:
        A DataFrame with every column, even when `rows` is empty.
    """
    _fill_brokerage_partner_names(connection, rows)
    return to_frame(rows, TRANSACTION_COLUMNS, _TRANSACTION_DTYPES)


def _fill_brokerage_partner_names(
    connection: sqlite3.Connection, rows: list[dict]
) -> None:
    """Name the other half of a bank-to-brokerage transfer on each paired row.

    The view leaves `partner_txn_date` and `partner_account_name` empty when a
    row's partner is a brokerage row (the view never reads brokerage history).
    This fills them in so the Transactions grid can say what the row was paired
    with. `transfer_partner_id` stays empty: it is a bank row's id. Nothing
    here adds up an amount, so no total can be affected.

    Args:
        connection: An open connection from `db.connect()`.
        rows: Row dicts; changed in place.
    """
    needs_name = [
        row
        for row in rows
        if row["transfer_pair_id"] is not None and row["transfer_partner_id"] is None
    ]
    # Most lists have no such row, so skip the extra read then.
    if not needs_name:
        return
    partners = read_brokerage_partners(connection)
    for row in needs_name:
        partner = partners.get(row["transfer_pair_id"])
        if partner is not None:
            row["partner_txn_date"] = partner.activity_date
            row["partner_account_name"] = partner.account_name


# The brokerage half of every confirmed transfer pair that has one. One fixed
# statement: `COALESCE` picks whichever of the two brokerage ids is set, and
# the inner JOIN drops pairs where both are empty (bank-to-bank pairs).
_BROKERAGE_PARTNERS_SQL = (
    "SELECT transfer_pairs.pair_id AS pair_id,"
    " investment_activity.activity_id AS activity_id,"
    " investment_activity.activity_date AS activity_date,"
    " accounts.name AS account_name,"
    " accounts.owner AS owner,"
    " investment_activity.amount_cents AS amount_cents,"
    " investment_activity.currency AS currency"
    " FROM transfer_pairs"
    " JOIN investment_activity ON investment_activity.activity_id ="
    "   COALESCE(transfer_pairs.out_activity_id, transfer_pairs.in_activity_id)"
    " JOIN accounts ON accounts.account_id = investment_activity.account_id"
    " WHERE transfer_pairs.status = 'confirmed'"
)


@dataclass(frozen=True)
class BrokeragePartner:
    """The brokerage half of a confirmed transfer pair.

    Attributes:
        activity_id: The brokerage row's id.
        activity_date: Its date, as ISO text.
        account_name: The brokerage account's name.
        amount_cents: Its cash amount in whole cents (negative is money out
            of the brokerage account).
        currency: Three capital letters.
        owner: The brokerage account's owner, a set of people. Used only
            to name the half; it is never summed (constitution).
    """

    activity_id: int
    activity_date: str
    account_name: str
    amount_cents: int
    currency: str
    owner: str


def read_brokerage_partners(
    connection: sqlite3.Connection,
) -> dict[int, BrokeragePartner]:
    """Name the brokerage half of every confirmed bank-to-brokerage pair.

    This only NAMES the other half of a bank transfer (its date and account) so
    the Transfers page and the Transactions grid can show it. It must never
    feed a total, a chart, or a count: brokerage rows are never spending or
    income.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        `{pair_id: BrokeragePartner}`; bank-to-bank and rejected pairs are
        not included.
    """
    partners = {}
    for row in connection.execute(_BROKERAGE_PARTNERS_SQL).fetchall():
        partners[row["pair_id"]] = BrokeragePartner(
            activity_id=row["activity_id"],
            activity_date=row["activity_date"],
            account_name=row["account_name"],
            amount_cents=row["amount_cents"],
            currency=row["currency"],
            owner=row["owner"],
        )
    return partners


# --- Confirmed pairs, read once for every page ------------------------------------

# Every bank row that is in a confirmed pair, with the facts a pair needs. The
# view is used (never the raw table) so a pair is read the same way as every
# other figure. A pair that has a brokerage half has only ONE row here.
_CONFIRMED_BANK_HALVES_SQL = (
    "SELECT transfer_pair_id, transaction_id, txn_date, account_name, owner,"
    " amount_cents, currency, transfer_made_by"
    " FROM v_effective_transactions WHERE transfer_pair_id IS NOT NULL"
)


@dataclass(frozen=True)
class PairHalf:
    """One side of a confirmed transfer pair.

    Attributes:
        transaction_id: The bank row's id; None for a brokerage half.
        activity_id: The brokerage row's id; None for a bank half.
        txn_date: Its date as ISO text (the activity date for a brokerage half).
        account_name: The account's name.
        owner: The account's owner: the id of a set of people.
        amount_cents: Whole cents in its own currency; negative is money out.
        currency: Three capital letters.
    """

    transaction_id: int | None
    activity_id: int | None
    txn_date: str
    account_name: str
    owner: str
    amount_cents: int
    currency: str

    @property
    def is_brokerage(self) -> bool:
        """True for a brokerage cash movement, False for a bank row."""
        return self.activity_id is not None


@dataclass(frozen=True)
class ConfirmedPair:
    """Both halves of one confirmed transfer pair.

    Attributes:
        pair_id: The pair's id in `transfer_pairs`.
        out_half: The money-out half.
        in_half: The money-in half.
        made_by: `detected` or `user`.
    """

    pair_id: int
    out_half: PairHalf
    in_half: PairHalf
    made_by: str

    @property
    def counted_half(self) -> PairHalf:
        """The half whose amount moves a person's paid total.

        This is the money-out half when it is a bank row, otherwise the
        money-in half. It is always a bank row, because two brokerage rows
        never pair, so a brokerage amount is never added to any total.
        """
        if self.out_half.is_brokerage:
            return self.in_half
        return self.out_half

    @property
    def is_cross_currency(self) -> bool:
        """True when the two halves are in different currencies."""
        return self.out_half.currency != self.in_half.currency

    def is_person_to_person(self, household: people.Household) -> bool:
        """Say whether the money went from one person's account to another person's.

        Money to or from a shared account is no such transfer: nobody can say whose
        part of it moved.

        Args:
            household: Says which owners are one single person.

        Returns:
            True when both owners are single people, and not the same one.
        """
        sender, receiver = self.out_half.owner, self.in_half.owner
        return (
            sender != receiver
            and household.is_person(sender)
            and household.is_person(receiver)
        )


def _bank_half(row: sqlite3.Row) -> PairHalf:
    """Build a pair half from a bank row of the view.

    Args:
        row: A row of `_CONFIRMED_BANK_HALVES_SQL`.

    Returns:
        The half, with no brokerage id.
    """
    return PairHalf(
        transaction_id=row["transaction_id"],
        activity_id=None,
        txn_date=row["txn_date"],
        account_name=row["account_name"],
        owner=row["owner"],
        amount_cents=row["amount_cents"],
        currency=row["currency"],
    )


def _brokerage_half(partner: BrokeragePartner) -> PairHalf:
    """Build a pair half from a brokerage cash movement.

    Args:
        partner: The brokerage half, from `read_brokerage_partners`.

    Returns:
        The half, with no bank row id.
    """
    return PairHalf(
        transaction_id=None,
        activity_id=partner.activity_id,
        txn_date=partner.activity_date,
        account_name=partner.account_name,
        owner=partner.owner,
        amount_cents=partner.amount_cents,
        currency=partner.currency,
    )


def read_confirmed_pairs(connection: sqlite3.Connection) -> dict[int, ConfirmedPair]:
    """Read both halves of every confirmed pair, bank and brokerage.

    The Transfers page and the People page both use this, so they always
    agree on what a confirmed pair is. Brokerage halves are read only to name
    them and to say who owns them; their amounts are never summed.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        `{pair_id: ConfirmedPair}`. Rejected pairs are not included.
    """
    # Gather the halves by pair, then keep only pairs that have both.
    halves: dict[int, dict] = {}
    for row in connection.execute(_CONFIRMED_BANK_HALVES_SQL).fetchall():
        side = "out" if row["amount_cents"] < 0 else "in"
        pair = halves.setdefault(row["transfer_pair_id"], {})
        pair[side] = _bank_half(row)
        pair["made_by"] = row["transfer_made_by"]

    # A brokerage half's sign says which side of the pair it is on.
    for pair_id, partner in read_brokerage_partners(connection).items():
        side = "out" if partner.amount_cents < 0 else "in"
        halves.setdefault(pair_id, {})[side] = _brokerage_half(partner)

    pairs = {}
    for pair_id, found in halves.items():
        if "out" in found and "in" in found:
            pairs[pair_id] = ConfirmedPair(
                pair_id, found["out"], found["in"], found["made_by"]
            )
    return pairs


def get_transactions(connection: sqlite3.Connection, filters: Filters) -> pd.DataFrame:
    """List the effective rows that match the filters, oldest first.

    Split receipts appear as their pieces (never the whole parent), with
    overrides applied. Transfers ARE listed here: they are real rows, and only
    the totals leave them out.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, optional account, category, and search, and
            the reporting currency.

    Returns:
        One row per effective row, with the columns in `TRANSACTION_COLUMNS`,
        ordered by date, transaction, then piece number. Amounts are whole
        cents (`int64`); `reporting_amount_cents` is missing when the row has
        no exchange rate.
    """
    # A clicked chart part must list exactly the rows it adds up, so it goes by the
    # date the rows count on. Any other list goes by the bank's dates.
    by_real_date = filters.target is None
    rows = _converted_rows(connection, filters, by_real_date)
    return _transaction_frame(connection, rows)


def get_effective_row(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    reporting_currency: str = DEFAULT_REPORTING_CURRENCY,
    refunds: str = WITH_PURCHASE,
) -> pd.DataFrame:
    """Read one effective row, for showing it again right after an edit.

    Filters are ignored on purpose: the row was just edited, so it must be
    found whatever the screen's dates are.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row.
        split_id: The piece, or None for a whole (unsplit) row.
        reporting_currency: The currency to convert the amount into.
        refunds: How the list on the screen counts linked refunds. The row must look
            the way the rest of that list does.

    Returns:
        A frame with the `TRANSACTION_COLUMNS` and the same types as
        `get_transactions`: one row, or none (with every column) when there
        is no such row, for example because it has since been split.
    """
    sql = _ROW_ON_ARRIVAL_SQL if refunds == ON_ARRIVAL else _EFFECTIVE_ROW_SQL
    sql_rows = connection.execute(sql, (transaction_id, split_id)).fetchall()
    rows = [dict(row) for row in sql_rows]
    return _transaction_frame(
        connection,
        _with_siblings(connection, rows, transaction_id, reporting_currency),
    )


def _with_siblings(
    connection: sqlite3.Connection,
    rows: list[dict],
    transaction_id: int,
    reporting_currency: str,
) -> list[dict]:
    """Convert rows of one receipt, reading all of its pieces for the sharing.

    Args:
        connection: An open connection from `db.connect()`.
        rows: Row dicts of one transaction (a whole row, or some pieces).
        transaction_id: That transaction.
        reporting_currency: The currency to convert into.

    Returns:
        The rows with the reporting columns added.
    """
    piece_rows = connection.execute(
        _PIECES_OF_RECEIPT_SQL, (transaction_id,)
    ).fetchall()
    pieces = [dict(row) for row in piece_rows]
    return _add_reporting(connection, rows, pieces, reporting_currency)


def get_split_original(
    connection: sqlite3.Connection,
    transaction_id: int,
    reporting_currency: str = DEFAULT_REPORTING_CURRENCY,
) -> pd.DataFrame:
    """Show what a split receipt was originally: all of its pieces.

    The raw bank row is never changed. Each piece carries the original's
    date, account, description, and whole amount (`original_amount_cents`),
    so a screen can show "piece 1 of 2 of a 120.00 receipt". Filters are
    ignored on purpose: a receipt is always shown whole.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row that was split.
        reporting_currency: The currency to convert the amounts into.

    Returns:
        The pieces in order, with the `TRANSACTION_COLUMNS`. Empty (but with
        every column) when the transaction is not split.
    """
    sql_rows = connection.execute(_SPLIT_ORIGINAL_SQL, (transaction_id,)).fetchall()
    rows = [dict(row) for row in sql_rows]
    return _transaction_frame(
        connection,
        _with_siblings(connection, rows, transaction_id, reporting_currency),
    )


def list_reporting_currencies(connection: sqlite3.Connection) -> list[str]:
    """List the currencies the filter bar can report in.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The currencies of the household's accounts plus `USD`, sorted, with
        no duplicates.
    """
    rows = connection.execute("SELECT DISTINCT currency FROM accounts").fetchall()
    currencies = {row["currency"] for row in rows}
    currencies.add(DEFAULT_REPORTING_CURRENCY)
    return sorted(currencies)


def list_years(connection: sqlite3.Connection) -> list[int]:
    """List the calendar years that have effective rows, newest first.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        For example `[2026, 2025]`; an empty list for an empty database.
    """
    rows = connection.execute(
        "SELECT DISTINCT CAST(substr(txn_date, 1, 4) AS INTEGER) AS year"
        " FROM v_effective_transactions"
    ).fetchall()
    years = {row["year"] for row in rows}
    # Marked money of a brokerage account counts too, maybe in a year without bank rows.
    years |= {row.day.year for row in brokerage_marks.read_marks(connection).counting}
    return sorted(years, reverse=True)


# Everything that is worth a page of charts or a list. Each line asks only whether there
# is a row, and SQLite stops at the first one. The view comes last: it is put together
# from several tables, so it is the slowest to ask.
_HAS_ANYTHING_SQL = (
    "SELECT EXISTS (SELECT 1 FROM deleted_transactions)"
    " OR EXISTS (SELECT 1 FROM balance_snapshots)"
    " OR EXISTS (SELECT 1 FROM holding_snapshots)"
    " OR EXISTS (SELECT 1 FROM past_values)"
    " OR EXISTS (SELECT 1 FROM investment_activity)"
    " OR EXISTS (SELECT 1 FROM stays)"
    " OR EXISTS (SELECT 1 FROM flights)"
    " OR EXISTS (SELECT 1 FROM v_effective_transactions)"
)


def can_show_start(connection: sqlite3.Connection) -> bool:
    """Say whether the app is still empty, so Overview shows the first steps.

    People and accounts alone draw no chart, so they do not count. A deleted
    transaction does: somebody who deleted their only row is not new here.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        True while there is no transaction, saved or typed balance, brokerage activity,
        stay or flight. Nothing is counted or added up.
    """
    [has_anything] = connection.execute(_HAS_ANYTHING_SQL).fetchone()
    return not has_anything


# --- Accounts -----------------------------------------------------------------

# Brokerage accounts are the only ones with no account type.
BROKERAGE_LABEL = "Brokerage"

_ACCOUNT_COLUMNS = [
    "account_id",
    "name",
    "bank",
    "owner",
    "currency",
    "export_format",
    "account_type",
    "account_type_label",
    "is_long_term",
]

_LIST_ACCOUNTS_SQL = (
    "SELECT account_id, name, bank, owner, currency, export_format, account_type,"
    " is_long_term FROM accounts ORDER BY owner, name"
)


def list_accounts(connection: sqlite3.Connection) -> pd.DataFrame:
    """List every account with its type and the label a screen shows.

    This reads the `accounts` table directly because an account list is not a
    spending figure.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        One row per account, ordered by owner then name. `account_type_label`
        is "Credit card", "Checking", "Savings", or "Brokerage";
        `is_long_term` is True or False.
    """
    account_rows = []
    for row in connection.execute(_LIST_ACCOUNTS_SQL).fetchall():
        account = dict(row)
        account["is_long_term"] = bool(account["is_long_term"])
        if account["account_type"] is None:
            account["account_type_label"] = BROKERAGE_LABEL
        else:
            account["account_type_label"] = ACCOUNT_TYPE_LABELS[account["account_type"]]
        account_rows.append(account)
    return to_frame(account_rows, _ACCOUNT_COLUMNS, {"account_id": "int64"})


# --- Totals -------------------------------------------------------------------
#
# Every total is worked out the same way: read the filtered rows from the view,
# convert each one to the reporting currency (`fx.add_reporting_amounts`, the
# one place conversion happens), then add them up here in plain loops. SQL
# cannot do exact decimal conversion, so the adding is done in Python. A total
# is therefore exactly the sum of its converted rows.
#
# A row with no exchange rate cannot be added. It is left out of the money
# columns and counted in `rows_left_out`, so a total is never silently short.

_SPENDING_COLUMNS = [
    "currency",
    "category",
    "category_group",
    "spent_cents",
    "rows_left_out",
]
_SPENDING_GROUP_COLUMNS = [
    "currency",
    "category_group",
    "spent_cents",
    "rows_left_out",
]
_INCOME_COLUMNS = ["currency", "source", "earned_cents", "rows_left_out"]
_MONTHLY_COLUMNS = [
    "month",
    "currency",
    "spent_cents",
    "earned_cents",
    "saved_cents",
    "rows_left_out",
]
_MONEY_DTYPES = {
    "spent_cents": "int64",
    "earned_cents": "int64",
    "saved_cents": "int64",
    "rows_left_out": "int64",
}


def counts_as_spending(row: dict) -> bool:
    """Say whether a row belongs in spending.

    Spending is money out, plus refund rows (which sit in their category and
    lower it, never counting as income). Transfers are left out.

    Args:
        row: A converted row dict.

    Returns:
        True if the row is spending.
    """
    if row["category"] == TRANSFER_CATEGORY:
        return False
    return row["amount_cents"] < 0 or row["money_in_kind"] == REFUND


def counts_as_income(row: dict) -> bool:
    """Say whether a row belongs in income.

    Income is money in that is not a refund. Transfers are left out.

    Args:
        row: A converted row dict.

    Returns:
        True if the row is income.
    """
    if row["category"] == TRANSFER_CATEGORY or _is_held_back(row):
        return False
    return row["money_in_kind"] == INCOME


def _is_held_back(row: dict) -> bool:
    """Say whether a bank deposit waits, because it may be half of a transfer.

    `_with_marks` says so. Rows that were read in another way do not have the column.
    """
    return "is_held_back" in row.keys() and row["is_held_back"]


def is_gift(row: dict) -> bool:
    """Say whether a row is income that somebody called a gift.

    A gift is income too (`counts_as_income`). The People page and "Who carried what"
    show it apart, and give it to the people it is for. What was said about a row stays
    stored when the row becomes a transfer or a refund, and has no effect then.

    Args:
        row: A converted row dict.

    Returns:
        True for a gift.
    """
    if not counts_as_income(row) or "gift_for" not in row.keys():
        return False
    return row["gift_for"] is not None


def _income_source(row: dict) -> str:
    """Name where a row of income came from.

    The source is the row's category, except that money from selling a linked
    item shows as `Resale proceeds`, and a gift as `Gift`.

    Args:
        row: A converted income row dict.

    Returns:
        The source name.
    """
    if row["item_role"] == items.SALE:
        return RESALE_PROCEEDS_SOURCE
    if is_gift(row):
        return marked_rows.GIFT_SOURCE
    return row["category"]


def _matches_target(row: dict, target: ChartTarget) -> bool:
    """Say whether a converted row belongs to a clicked part of a chart.

    Each set part of the target must hold. The tests are the charts' own
    (`counts_as_spending`, `_income_source`, the month and `paid_by` they
    group by), so a narrowed list can never disagree with its bar.

    Args:
        row: A converted row dict.
        target: What the clicked part of the chart stands for.

    Returns:
        True if the row belongs in the narrowed list.
    """
    if target.kind == TARGET_SPENDING and not counts_as_spending(row):
        return False
    if target.kind == TARGET_INCOME and _is_held_back(row):
        return False
    if target.category is not None and row["category"] != target.category:
        return False
    if target.category_group is not None:
        if row["category_group"] != target.category_group:
            return False
    if target.month is not None and row["counts_on"][:7] != target.month:
        return False
    if target.person is not None and row["paid_by"] != target.person:
        return False
    if target.source is not None and _income_source(row) != target.source:
        return False

    # The People chart counts a row toward whoever FUNDED it, else whoever
    # paid; `counted_person` is that chart's own rule, so a point's list
    # cannot disagree with the point.
    if target.counted_person is not None:
        if counted_person(row) != target.counted_person:
            return False
    return True


def _add_up(
    rows: list[dict], key_of_row: Callable[[dict], object]
) -> dict[object, list[int]]:
    """Add rows up by a key, counting the rows that have no rate.

    Args:
        rows: Converted row dicts.
        key_of_row: A function from a row to its group key.

    Returns:
        A dict from key to `[total_cents, rows_left_out]`. The total is the
        sum of `reporting_amount_cents`, with the row's own sign.
    """
    groups: dict[object, list[int]] = {}
    for row in rows:
        totals = groups.setdefault(key_of_row(row), [0, 0])
        if row["reporting_amount_cents"] is None:
            totals[1] += 1
        else:
            totals[0] += row["reporting_amount_cents"]
    return groups


def _spending_lines(
    rows: list[dict], currency: str, key_field: str = "category"
) -> list[dict]:
    """Total the spending rows in each category (or each group).

    Args:
        rows: Converted row dicts (any mix; only spending rows are used).
        currency: The reporting currency the rows were converted to.
        key_field: The row field to total by: `category` (the default) or
            `category_group`. Every row has both, so the grand total is the
            same either way.

    Returns:
        One dict per category or group (`currency`, the `key_field`,
        `spent_cents`, `rows_left_out`), largest first, ties by name.
    """
    spending_rows = []
    for row in rows:
        if counts_as_spending(row):
            spending_rows.append(row)

    groups = _add_up(spending_rows, lambda row: row[key_field])
    lines = []
    for name, (total_cents, left_out) in groups.items():
        lines.append(
            {
                "currency": currency,
                key_field: name,
                # Spending is stored as money-out (negative), so flip it.
                "spent_cents": -total_cents,
                "rows_left_out": left_out,
            }
        )
    lines.sort(key=lambda line: (-line["spent_cents"], line[key_field]))
    return lines


def get_spending_by_category(
    connection: sqlite3.Connection,
    filters: Filters,
    read_rows: RowReader = read_converted_rows,
) -> pd.DataFrame:
    """Total the spending in each category, in the reporting currency.

    Transfers are left out. Refunds sit in their category and lower it, so
    the figure can be zero or negative (a refund larger than the range's
    spending). Every amount is converted at its own date; rows with no
    exchange rate are counted in `rows_left_out` instead.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, optional narrowing, and the reporting currency.
        read_rows: How to get the rows; the usual way reads them now.

    Returns:
        Columns `currency` (always `filters.currency`), `category`,
        `category_group`, `spent_cents` (positive whole cents for spending), and
        `rows_left_out`, ordered largest first.
    """
    rows = read_rows(connection, filters)
    lines = _spending_lines(rows, filters.currency)
    # The view gives every row of a category the same group.
    groups = {row["category"]: row["category_group"] for row in rows}
    for line in lines:
        line["category_group"] = groups[line["category"]]
    return to_frame(lines, _SPENDING_COLUMNS, _MONEY_DTYPES)


@dataclass(frozen=True)
class CategoryAmounts:
    """What one category holds, as the main category and as an extra one.

    The two are never added: money under an extra already counts once, in full,
    under its main category. All amounts are whole cents of `currency`.

    Attributes:
        currency: The reporting currency.
        spent_cents: Spending whose main category this is (as on every chart).
        extra_spent_cents: Spending of other categories that also belongs here.
        earned_cents: Income whose main category this is.
        extra_earned_cents: Income of other categories that also belongs here.
        rows_left_out: Rows of either kind with no exchange rate, not in any amount.
        has_extra_rows: Whether any row of another category also belongs here.
    """

    currency: str
    spent_cents: int
    extra_spent_cents: int
    earned_cents: int
    extra_earned_cents: int
    rows_left_out: int
    has_extra_rows: bool


def _last_twelve_months(today: datetime.date) -> Filters:
    """Build the range that ends today and starts a year earlier, plus one day."""
    try:
        same_day_last_year = today.replace(year=today.year - 1)
    except ValueError:
        # 29 February has no such day a year earlier.
        same_day_last_year = today.replace(year=today.year - 1, day=28)
    return Filters(same_day_last_year + datetime.timedelta(days=1), today)


def get_category_amounts(
    connection: sqlite3.Connection, name: str, today: datetime.date
) -> CategoryAmounts:
    """Total one category over the last 12 months, extras apart.

    Rows are converted and sorted into spending and income exactly as for the
    charts, so the main amounts equal the category's bar.

    Args:
        connection: An open connection from `db.connect()`.
        name: The category.
        today: The last day counted.

    Returns:
        The amounts.
    """
    filters = _last_twelve_months(today)
    # The keys say which total a row belongs to: (is it spending, is it an extra).
    totals = {(True, False): 0, (True, True): 0, (False, False): 0, (False, True): 0}
    rows_left_out = 0
    has_extra_rows = False
    for row in _converted_rows(connection, filters):
        is_extra = name in json.loads(row["extra_categories"])
        is_spending = counts_as_spending(row)
        if not is_extra and row["category"] != name:
            continue
        if not is_spending and not counts_as_income(row):
            continue
        has_extra_rows = has_extra_rows or is_extra
        cents = row["reporting_amount_cents"]
        if cents is None:
            rows_left_out += 1
            continue
        # Money out is negative, so spending is turned round; a refund lowers it.
        totals[is_spending, is_extra] += -cents if is_spending else cents
    return CategoryAmounts(
        currency=filters.currency,
        spent_cents=totals[True, False],
        extra_spent_cents=totals[True, True],
        earned_cents=totals[False, False],
        extra_earned_cents=totals[False, True],
        rows_left_out=rows_left_out,
        has_extra_rows=has_extra_rows,
    )


def get_spending_by_group(
    connection: sqlite3.Connection,
    filters: Filters,
    read_rows: RowReader = read_converted_rows,
) -> pd.DataFrame:
    """Total the spending in each category GROUP, in the reporting currency.

    Same rows, same conversion, and the same spending test as
    `get_spending_by_category`, so the grand total is identical; each group's
    figure is the sum of its categories'. A category that is not in the list
    (an old name) counts under `No group`.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, optional narrowing, and the reporting currency.
        read_rows: How to get the rows; the usual way reads them now.

    Returns:
        Columns `currency`, `category_group`, `spent_cents`, and
        `rows_left_out`, ordered largest first.
    """
    rows = read_rows(connection, filters)
    lines = _spending_lines(rows, filters.currency, "category_group")
    return to_frame(lines, _SPENDING_GROUP_COLUMNS, _MONEY_DTYPES)


def _income_lines(rows: list[dict], currency: str) -> list[dict]:
    """Total the income rows from each source.

    Args:
        rows: Converted row dicts (any mix; only income rows are used).
        currency: The reporting currency the rows were converted to.

    Returns:
        One dict per source (`currency`, `source`, `earned_cents`,
        `rows_left_out`), largest first, ties by name.
    """
    income_rows = []
    for row in rows:
        if counts_as_income(row):
            income_rows.append(row)

    groups = _add_up(income_rows, _income_source)
    lines = []
    for source, (total_cents, left_out) in groups.items():
        lines.append(
            {
                "currency": currency,
                "source": source,
                "earned_cents": total_cents,
                "rows_left_out": left_out,
            }
        )
    lines.sort(key=lambda line: (-line["earned_cents"], line["source"]))
    return lines


def get_income_by_source(
    connection: sqlite3.Connection, filters: Filters
) -> pd.DataFrame:
    """Total the income from each source, in the reporting currency.

    The source is the row's category, except that money from selling a linked
    item shows as `Resale proceeds`. Refunds and transfers are never income.
    Rows with no exchange rate are counted in `rows_left_out`.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, optional narrowing, and the reporting currency.

    Returns:
        Columns `currency` (always `filters.currency`), `source`,
        `earned_cents` (whole cents), and `rows_left_out`, largest first.
    """
    rows = _converted_rows(connection, filters)
    lines = _income_lines(rows, filters.currency)
    return to_frame(lines, _INCOME_COLUMNS, _MONEY_DTYPES)


def _months_between(start_date: datetime.date, end_date: datetime.date) -> list[str]:
    """List every month from the start date's to the end date's, as YYYY-MM.

    Built from year and month numbers only, never by adding days, so month
    ends and 29 February cannot shift anything.

    Args:
        start_date: Any day in the first month.
        end_date: Any day in the last month.

    Returns:
        Month labels such as `["2025-11", "2025-12", "2026-01"]`.
    """
    months = []
    year, month = start_date.year, start_date.month
    while (year, month) <= (end_date.year, end_date.month):
        months.append(f"{year:04d}-{month:02d}")
        month += 1
        if month > 12:
            year += 1
            month = 1
    return months


def _monthly_lines(rows: list[dict], months: list[str], currency: str) -> list[dict]:
    """Build one line per month, with zeros for months that have no rows.

    Args:
        rows: Converted rows (transfers already removed).
        months: Every month in the range, in order.
        currency: The reporting currency.

    Returns:
        One dict per month with spent, earned, saved (earned minus spent), and
        the number of rows left out for lack of a rate.
    """
    spent_by_month = _add_up(
        [row for row in rows if counts_as_spending(row)],
        lambda row: row["counts_on"][:7],
    )
    earned_by_month = _add_up(
        [row for row in rows if counts_as_income(row)],
        lambda row: row["counts_on"][:7],
    )

    lines = []
    for month in months:
        spent, spent_left_out = spent_by_month.get(month, [0, 0])
        earned, earned_left_out = earned_by_month.get(month, [0, 0])
        lines.append(
            {
                "month": month,
                "currency": currency,
                # Spending is stored with money-out as negative, so flip it.
                "spent_cents": -spent,
                "earned_cents": earned,
                "saved_cents": earned + spent,
                "rows_left_out": spent_left_out + earned_left_out,
            }
        )
    return lines


def get_monthly_figures(
    connection: sqlite3.Connection,
    filters: Filters,
    read_rows: RowReader = read_converted_rows,
) -> pd.DataFrame:
    """Total spending, income, and savings for each month.

    Months with nothing in them are listed with zeros, not skipped. Transfers
    are left out, and refunds lower spending, as in the other totals. Every
    amount is in the reporting currency; rows with no rate are counted in
    `rows_left_out`.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, optional narrowing, and the reporting currency.
        read_rows: How to get the rows; the usual way reads them now.

    Returns:
        Columns `month` (`YYYY-MM`), `currency` (always `filters.currency`),
        `spent_cents`, `earned_cents`, `saved_cents` (earned minus spent),
        `rows_left_out`, ordered by month. Empty if no row is in range.
    """
    rows = []
    for row in read_rows(connection, filters):
        if row["category"] != TRANSFER_CATEGORY:
            rows.append(row)
    if not rows:
        return to_frame([], _MONTHLY_COLUMNS, _MONEY_DTYPES)

    months = _months_between(filters.start_date, filters.end_date)
    lines = _monthly_lines(rows, months, filters.currency)
    return to_frame(lines, _MONTHLY_COLUMNS, _MONEY_DTYPES)


@dataclass(frozen=True)
class MoneySummary:
    """What came in, what went out and what was kept, over some dates.

    Attributes:
        currency: The reporting currency (`filters.currency`).
        in_cents: Whole cents of income.
        out_cents: Whole cents of spending, positive for money out. Refunds lower it,
            so it can be below zero.
        rows_left_out: Rows with no exchange rate, in neither amount.
    """

    currency: str
    in_cents: int
    out_cents: int
    rows_left_out: int

    @property
    def kept_cents(self) -> int:
        """What is left: money in minus money out."""
        return self.in_cents - self.out_cents


def get_money_summary(
    connection: sqlite3.Connection,
    filters: Filters,
    read_rows: RowReader = read_converted_rows,
) -> MoneySummary:
    """Add up all income and all spending in the dates.

    It adds up the months of `get_monthly_figures`, so the two always agree.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, optional narrowing, and the reporting currency.
        read_rows: How to get the rows; the usual way reads them now.

    Returns:
        The two amounts; both are 0 when there is nothing in the dates.
    """
    months = get_monthly_figures(connection, filters, read_rows)
    return MoneySummary(
        currency=filters.currency,
        in_cents=int(months["earned_cents"].sum()),
        out_cents=int(months["spent_cents"].sum()),
        rows_left_out=int(months["rows_left_out"].sum()),
    )


@dataclass(frozen=True)
class MoneyInSummary:
    """The total shown above the grid when Transactions is on Money in.

    Attributes:
        currency: The reporting currency (`filters.currency`).
        income_cents: Whole cents of income in the listed rows. Refunds and
            transfers add nothing. Equals the Dashboard's income for the same
            filters.
        money_in_rows: How many rows the Money in list holds (refunds
            included), so the page can say "nothing came in" when it is 0.
        rows_left_out: Income rows with no exchange rate, left out of
            `income_cents`.
    """

    currency: str
    income_cents: int
    money_in_rows: int
    rows_left_out: int


def get_money_in_summary(
    connection: sqlite3.Connection, filters: Filters
) -> MoneyInSummary:
    """Add up the income in the Money in rows.

    The rows are the ones Money in lists (the filters' dates, person, account,
    category and search apply; `filters.show` is replaced). The adding uses
    the same two pieces as the Dashboard's income (`_converted_rows` and
    `counts_as_income`), so the two totals are equal by construction.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, optional narrowing, and the reporting currency.

    Returns:
        A `MoneyInSummary`.
    """
    money_in_filters = dataclasses.replace(filters, show=SHOW_MONEY_IN)
    # The same choice of dates as the list below the total (`get_transactions`). It
    # cannot change the income: a linked refund is never income.
    rows = _converted_rows(
        connection, money_in_filters, by_real_date=filters.target is None
    )

    income_cents = 0
    rows_left_out = 0
    for row in rows:
        if not counts_as_income(row):
            continue
        if row["reporting_amount_cents"] is None:
            rows_left_out += 1
        else:
            income_cents += row["reporting_amount_cents"]
    return MoneyInSummary(
        currency=filters.currency,
        income_cents=income_cents,
        money_in_rows=len(rows),
        rows_left_out=rows_left_out,
    )


@dataclass(frozen=True)
class SpendingSummary:
    """The total shown above a narrowed spending list.

    Attributes:
        currency: The reporting currency (`filters.currency`).
        spent_cents: Whole cents of spending in the listed rows, positive for
            money out. Refunds lower it, so it can be zero or below.
        rows: How many rows the list holds, so the page can say "nothing
            matches" when it is 0.
        rows_left_out: Spending rows with no exchange rate, left out of
            `spent_cents`.
    """

    currency: str
    spent_cents: int
    rows: int
    rows_left_out: int
    # Only the list behind a "Who paid" dot has these two: money sent to and received
    # from another person. Paid is spent + sent - received.
    sent_cents: int = 0
    received_cents: int = 0
    # The ids of the people it was sent to, and received from, in their order.
    sent_to: tuple[str, ...] = ()
    received_from: tuple[str, ...] = ()

    @property
    def paid_cents(self) -> int:
        """What the person paid: spending, plus money sent, minus money received."""
        return self.spent_cents + self.sent_cents - self.received_cents


@dataclass(frozen=True)
class _PaidNote:
    """What a row's `paid_note` says about the money.

    Attributes:
        sent_to: The person it was sent to, or None.
        received_from: The person it came from, or None.
        is_spending: True when the row also counts as spending in this list.
    """

    sent_to: str | None
    received_from: str | None
    is_spending: bool


def _read_paid_note(note: str) -> _PaidNote:
    """Read the note that `_transfer_notes` or `_with_refunds_sent` wrote."""
    if note == "":
        return _PaidNote(None, None, True)
    kind, *ids = note.split(":")
    # A transfer names the other person; a refund the buyer and then the receiver.
    first, last = ids[0], ids[-1]
    if f"{kind}:" in (PAID_NOTE_RECEIVED, PAID_NOTE_REFUND_RECEIVED):
        return _PaidNote(None, first, False)
    return _PaidNote(last, None, f"{kind}:" == PAID_NOTE_REFUND_EVEN)


def get_spending_summary(
    connection: sqlite3.Connection, filters: Filters
) -> SpendingSummary:
    """Add up the spending in the rows a spending list shows.

    It reads the same rows as the charts (`_converted_rows`) and adds them up
    with the same test (`counts_as_spending`), so a narrowed total equals the
    bar that was clicked by construction.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, optional narrowing, and the reporting currency.

    Returns:
        A `SpendingSummary`.
    """
    rows = _converted_rows(connection, filters)

    total_cents = 0
    sent_cents = 0
    received_cents = 0
    sent_to: set[str] = set()
    received_from: set[str] = set()
    rows_left_out = 0
    for row in rows:
        note = _read_paid_note(row["paid_note"])
        if not (note.sent_to or note.received_from or counts_as_spending(row)):
            continue
        cents = row["reporting_amount_cents"]
        if cents is None:
            rows_left_out += 1
            continue
        if note.sent_to:
            sent_cents += abs(cents)
            sent_to.add(note.sent_to)
        if note.received_from:
            received_cents += abs(cents)
            received_from.add(note.received_from)
        if note.is_spending:
            total_cents += cents
    place_of = people.read_household(connection).place_of
    return SpendingSummary(
        currency=filters.currency,
        # Spending is stored as money-out (negative), so flip it.
        spent_cents=-total_cents,
        rows=len(rows),
        rows_left_out=rows_left_out,
        sent_cents=sent_cents,
        received_cents=received_cents,
        sent_to=tuple(sorted(sent_to, key=place_of)),
        received_from=tuple(sorted(received_from, key=place_of)),
    )


@dataclass(frozen=True)
class NetSummary:
    """The total shown above a net-view Map bubble's list.

    "Net spend" is spending minus income. A figure below zero is a "net
    gain": more money came in than went out.

    Attributes:
        currency: The reporting currency (`filters.currency`).
        spent_cents: Whole cents of spending in the listed rows, positive for
            money out. Refunds lower it.
        income_cents: Whole cents of income in the listed rows.
        net_cents: `spent_cents - income_cents`; below zero is a net gain.
        rows: How many rows the list holds, so the page can say "nothing
            matches" when it is 0.
        rows_left_out: Rows with no exchange rate, left out of all three sums.
    """

    currency: str
    spent_cents: int
    income_cents: int
    net_cents: int
    rows: int
    rows_left_out: int


def get_net_summary(connection: sqlite3.Connection, filters: Filters) -> NetSummary:
    """Add up the spending and income in the rows a net-view list shows.

    It reads the same rows as the Map's bubble (`_converted_rows`, narrowed by
    the bubble's own rule) and adds them up with the Dashboard's own tests
    (`counts_as_spending`, `counts_as_income`), so the total equals the
    bubble's Net Spend by construction.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, a net target, and the reporting currency.

    Returns:
        A `NetSummary`.
    """
    rows = _converted_rows(connection, filters)

    spending_cents = 0
    income_cents = 0
    rows_left_out = 0
    for row in rows:
        if row["reporting_amount_cents"] is None:
            rows_left_out += 1
        elif counts_as_spending(row):
            # Spending is stored as money-out (negative), so flip it.
            spending_cents -= row["reporting_amount_cents"]
        elif counts_as_income(row):
            income_cents += row["reporting_amount_cents"]
    return NetSummary(
        currency=filters.currency,
        spent_cents=spending_cents,
        income_cents=income_cents,
        net_cents=spending_cents - income_cents,
        rows=len(rows),
        rows_left_out=rows_left_out,
    )


_INCOME_PIECE_COLUMNS = [
    "month",
    "person",
    "source",
    "source_rank",
    "source_count",
    "earned_cents",
]
_INCOME_PIECE_DTYPES = {
    "source_rank": "int64",
    "source_count": "int64",
    "earned_cents": "int64",
}


@dataclass(frozen=True)
class IncomeByMonth:
    """Income for each month, split by person and source (the Income chart).

    A dataclass is used (not one table) because the chart needs the whole
    month list, including months with no income, as well as the pieces.

    Attributes:
        currency: The reporting currency (`filters.currency`).
        months: Every `YYYY-MM` from the start month to the end month, in
            order, including months with no income.
        pieces: One row per income piece, with columns `month`, `person`
            (the row's `paid_by`), `source`, `source_rank` (0 is this
            person's biggest source over the whole range), `source_count`
            (how many sources this person has) and `earned_cents`. Ordered by
            month, person (in the household's order), then rank.
        rows_left_out: Income rows with no exchange rate (in no piece).
    """

    currency: str
    months: list[str]
    pieces: pd.DataFrame
    rows_left_out: int


def _income_totals(rows: list[dict]) -> tuple[dict[tuple[str, str, str], int], int]:
    """Add income rows up by month, person and source.

    Args:
        rows: Converted row dicts (any mix; only income rows are used).

    Returns:
        A dict from `(month, person, source)` to whole cents, and the number
        of income rows left out for lack of an exchange rate.
    """
    totals: dict[tuple[str, str, str], int] = {}
    rows_left_out = 0
    for row in rows:
        if not counts_as_income(row):
            continue
        if row["reporting_amount_cents"] is None:
            rows_left_out += 1
            continue
        key = (row["counts_on"][:7], row["paid_by"], _income_source(row))
        totals[key] = totals.get(key, 0) + row["reporting_amount_cents"]
    return totals, rows_left_out


def _source_ranks(
    totals: dict[tuple[str, str, str], int],
) -> dict[tuple[str, str], int]:
    """Rank each person's sources over the whole range, biggest first.

    Ties are decided by source name, so the order is the same on every call
    and in every month.

    Args:
        totals: From `_income_totals`.

    Returns:
        A dict from `(person, source)` to its rank (0 is the biggest).
    """
    # First add each person's source up over all months.
    range_totals: dict[tuple[str, str], int] = {}
    for (_month, person, source), cents in totals.items():
        range_totals[(person, source)] = range_totals.get((person, source), 0) + cents

    # Then number them, person by person, by (-total, name).
    ranks: dict[tuple[str, str], int] = {}
    for person in {person for person, _source in range_totals}:
        own_sources = [
            (-cents, source)
            for (owner, source), cents in range_totals.items()
            if owner == person
        ]
        for rank, (_negative_total, source) in enumerate(sorted(own_sources)):
            ranks[(person, source)] = rank
    return ranks


def _income_pieces(
    totals: dict[tuple[str, str, str], int], household: people.Household
) -> list[dict]:
    """Turn the totals into piece dicts, ordered for the chart.

    Args:
        totals: From `_income_totals`.
        household: Gives the order of the people.

    Returns:
        One dict per piece, ordered by month, person, then source rank.
    """
    ranks = _source_ranks(totals)
    source_counts: dict[str, int] = {}
    for person, _source in ranks:
        source_counts[person] = source_counts.get(person, 0) + 1

    pieces = []
    for (month, person, source), cents in totals.items():
        pieces.append(
            {
                "month": month,
                "person": person,
                "source": source,
                "source_rank": ranks[(person, source)],
                "source_count": source_counts[person],
                "earned_cents": cents,
            }
        )
    pieces.sort(
        key=lambda piece: (
            piece["month"],
            household.place_of(piece["person"]),
            piece["source_rank"],
        )
    )
    return pieces


def get_income_by_month(
    connection: sqlite3.Connection,
    filters: Filters,
    read_rows: RowReader = read_converted_rows,
) -> IncomeByMonth:
    """Total income for each month, split by person and source.

    `filters.show` is ignored (income is read from every row). Each month's
    pieces add up to that month's `earned_cents` in `get_monthly_figures`, so
    the chart and the Dashboard's numbers agree.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, optional narrowing, and the reporting currency.
        read_rows: How to get the rows; the usual way reads them now.

    Returns:
        An `IncomeByMonth`.
    """
    all_rows_filters = dataclasses.replace(filters, show=SHOW_ALL)
    rows = read_rows(connection, all_rows_filters)
    totals, rows_left_out = _income_totals(rows)
    pieces = to_frame(
        _income_pieces(totals, people.read_household(connection)),
        _INCOME_PIECE_COLUMNS,
        _INCOME_PIECE_DTYPES,
    )
    return IncomeByMonth(
        currency=filters.currency,
        months=_months_between(filters.start_date, filters.end_date),
        pieces=pieces,
        rows_left_out=rows_left_out,
    )


def get_income_by_person(
    data: IncomeByMonth, household: people.Household
) -> dict[str, list[int]]:
    """Add each person's income sources together, month by month.

    Args:
        data: From `get_income_by_month`.
        household: Gives the order of the people.

    Returns:
        For each person who has any (the people in order, then shared), one amount per
        month of `data.months`.
    """
    cents: dict[str, dict[str, int]] = {}
    for piece in data.pieces.itertuples():
        by_month = cents.setdefault(piece.person, {})
        by_month[piece.month] = by_month.get(piece.month, 0) + int(piece.earned_cents)
    return {
        person: [cents[person].get(month, 0) for month in data.months]
        for person in sorted(cents, key=household.place_of)
    }


# --- Savings projections ---------------------------------------------------------


# The first and latest row dates that count toward a person's saving history.
# `IS NOT` rather than `!=` because SQL treats a comparison with a blank (NULL) as
# "unknown", which would drop a row with no category. `get_monthly_figures` keeps
# such a row, so this query must too.
_SAVING_SPAN_SQL = (
    _FILTERED_CTE
    + "SELECT MIN(txn_date) AS first_date, MAX(txn_date) AS latest_date"
    + " FROM filtered WHERE category IS NOT ?"
)


def get_saving_history(
    connection: sqlite3.Connection,
    person: str,
    currency: str,
    today: datetime.date | None = None,
) -> pd.DataFrame:
    """List the months of history the savings projection averages.

    History runs from the month of the first row to the earlier of these two: the
    month before today's (the current month isn't finished), and the month of the
    latest row (months after the last upload aren't really zero-saving months).
    Empty months between those ends are listed with zeros. Transfers don't count
    when finding the two ends. The screen's date range is ignored on purpose.

    Why not `all_time`: `get_monthly_figures` lists every month in its range, and
    "all time" runs from year 1 to year 9999. That is about 120,000 months, nearly
    all zeros, which would quietly pull the average to almost nothing.

    Args:
        connection: An open connection from `db.connect()`.
        person: `everyone` or a person's id.
        currency: The reporting currency.
        today: The date that decides the current month. None means today.

    Returns:
        The same columns as `get_monthly_figures`, one row per month, oldest
        first. Empty, with every column, when no complete month exists.
    """
    if today is None:
        today = datetime.date.today()
    every_date = Filters(ALL_TIME_START, ALL_TIME_END, person, currency=currency)
    span = connection.execute(
        _SAVING_SPAN_SQL, (*_filter_parameters(every_date), TRANSFER_CATEGORY)
    ).fetchone()
    if span["first_date"] is None:
        return to_frame([], _MONTHLY_COLUMNS, _MONEY_DTYPES)

    # Day 1 of this month, minus one day, is the last day of the previous month.
    last_day_of_last_month = today.replace(day=1) - datetime.timedelta(days=1)
    first_date = datetime.date.fromisoformat(span["first_date"])
    latest_date = datetime.date.fromisoformat(span["latest_date"])
    end_date = min(latest_date, last_day_of_last_month)

    # All the data is in the current month. Stop here, because `Filters` refuses
    # a range that runs backwards.
    if first_date > end_date:
        return to_frame([], _MONTHLY_COLUMNS, _MONEY_DTYPES)

    span_filters = dataclasses.replace(
        every_date, start_date=first_date, end_date=end_date
    )
    return get_monthly_figures(connection, span_filters)


# --- People ---------------------------------------------------------------------

# The People page shows what each person paid and earned. A row counts toward
# the person who FUNDED it when that is set, otherwise the person who paid.

_PERSON_TOTAL_COLUMNS = [
    "person",
    "currency",
    "earned_cents",
    "gift_cents",
    "spent_cents",
    "sent_cents",
    "received_cents",
    "paid_cents",
    "rows_left_out",
    "rows_counted",
]
_PERSON_TRANSFER_COLUMNS = [
    "txn_date",
    "from_person",
    "to_person",
    "from_account_name",
    "to_account_name",
    "out_amount_cents",
    "out_currency",
    "in_amount_cents",
    "in_currency",
    "reporting_amount_cents",
    "reporting_currency",
    # The day a refund among them counts on; missing on a transfer.
    "refund_counts_on",
]
_PEOPLE_DTYPES = {
    "earned_cents": "int64",
    "gift_cents": "int64",
    "spent_cents": "int64",
    "sent_cents": "int64",
    "received_cents": "int64",
    "paid_cents": "int64",
    "rows_left_out": "int64",
    "rows_counted": "int64",
    "transfer_cents": "int64",
    "running_paid_cents": "int64",
    "out_amount_cents": "int64",
    "in_amount_cents": "int64",
    "reporting_amount_cents": "Int64",
}


def counted_person(row: dict) -> str:
    """Say which person a row counts toward.

    Args:
        row: A converted row dict.

    Returns:
        `funded_by` if it is set, otherwise `paid_by`: the id of a set of people.
    """
    if row["funded_by"] is not None:
        return row["funded_by"]
    return row["paid_by"]


def _new_person_line(person: str, currency: str) -> dict:
    """Start a person's totals at zero.

    Args:
        person: The id of a person, or of a set of several.
        currency: The reporting currency.

    Returns:
        A dict with every person-totals column set to 0.
    """
    return {
        "person": person,
        "currency": currency,
        "earned_cents": 0,
        "gift_cents": 0,
        "spent_cents": 0,
        "sent_cents": 0,
        "received_cents": 0,
        "paid_cents": 0,
        "rows_left_out": 0,
        "rows_counted": 0,
    }


def _add_row_to_person_line(line: dict, row: dict, is_spending: bool) -> None:
    """Add one spending or income row to a person's totals.

    A row with no exchange rate is counted but adds no money.

    Args:
        line: The person's totals dict, changed in place.
        row: A converted row dict.
        is_spending: True for a spending row, False for an income row.
    """
    line["rows_counted"] += 1
    cents = row["reporting_amount_cents"]
    if cents is None:
        line["rows_left_out"] += 1
        return
    if not is_spending:
        line["earned_cents"] += cents
        return

    # Spending is stored as money-out (negative), so flip it. A refund is
    # money in, so it lowers the figure.
    line["spent_cents"] -= cents


def _is_counted_already(transfer: dict, filters: Filters) -> bool:
    """Say whether a refund without a rate was left out as a purchase's row already.

    Its row is among the spending when it counts inside the dates. Then it must not be
    named a second time as money sent.
    """
    counts_on = transfer["refund_counts_on"]
    if pd.isna(counts_on):
        return False
    return filters.start_date.isoformat() <= counts_on <= filters.end_date.isoformat()


def _add_transfers_to_person_lines(
    connection: sqlite3.Connection,
    filters: Filters,
    lines: dict[str, dict],
    with_refunds_sent: bool,
) -> None:
    """Add each person-to-person transfer to the sender and the receiver.

    A transfer with an amount adds it to the sender's `sent_cents` and to the
    receiver's `received_cents`. One with no exchange rate adds no money and
    is counted in the sender's `rows_left_out` instead.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates and the reporting currency.
        lines: Each person's totals dict, changed in place.
        with_refunds_sent: See `get_person_transfers`.
    """
    transfers = get_person_transfers(connection, filters, with_refunds_sent)
    for transfer in transfers.to_dict("records"):
        sender = lines[transfer["from_person"]]
        receiver = lines[transfer["to_person"]]
        cents = transfer["reporting_amount_cents"]
        if pd.isna(cents):
            sender["rows_left_out"] += not _is_counted_already(transfer, filters)
            continue
        sender["sent_cents"] += int(cents)
        receiver["received_cents"] += int(cents)


def get_person_totals(
    connection: sqlite3.Connection,
    filters: Filters,
    read_rows: RowReader = read_converted_rows,
    with_refunds_sent: bool = True,
) -> pd.DataFrame:
    """Total what each person earned and paid, in the reporting currency.

    The person filter is ignored (replaced by `everyone`), so a caller cannot
    narrow the People page by mistake. A no-rate row is counted in
    `rows_left_out` and adds no money.

    A confirmed transfer between the accounts of two people moves money from the
    receiver's paid total to the sender's: paid is what the person spent, plus
    money sent to other people, minus money received from them. Every transfer
    adds the same amount to one person's sent and to another's received, so what
    everybody paid together still equals what they spent together.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, narrowing, and the reporting currency.
        read_rows: How to get the rows; the usual way reads them now.
        with_refunds_sent: See `get_person_transfers`.

    Returns:
        Columns `person`, `currency`, `earned_cents` (without gifts), `gift_cents`
        (their equal part of every gift for them), `spent_cents`, `sent_cents`,
        `received_cents`, `paid_cents`, `rows_left_out`, and `rows_counted`.
        Every person has a line, in their order. Each set of several people
        follows only if it has rows (its sent and received are 0).
    """
    everyone = dataclasses.replace(filters, person=EVERYONE)
    household = people.read_household(connection)
    lines = {
        person: _new_person_line(person, filters.currency)
        for person in household.person_ids
    }

    gifts: dict[str, int] = {}
    for row in read_rows(connection, everyone):
        is_spending = counts_as_spending(row)
        if not (is_spending or counts_as_income(row)):
            continue
        # A gift counts for the people it is for, not for the owner of the account.
        # Without a rate it goes on, to be counted among the rows left out.
        cents = row["reporting_amount_cents"]
        if is_gift(row) and cents is not None:
            gifts[row["gift_for"]] = gifts.get(row["gift_for"], 0) + cents
            continue
        person = counted_person(row)
        if person not in lines:
            lines[person] = _new_person_line(person, filters.currency)
        _add_row_to_person_line(lines[person], row, is_spending)

    # Added up first and divided once, like everything that several people share.
    for person, cents in carried.shares(gifts, household).items():
        lines[person]["gift_cents"] = cents

    _add_transfers_to_person_lines(connection, everyone, lines, with_refunds_sent)

    # Paid is worked out last, once every part of it is known.
    for line in lines.values():
        line["paid_cents"] = (
            line["spent_cents"] + line["sent_cents"] - line["received_cents"]
        )
    ordered = sorted(
        lines.values(), key=lambda line: household.place_of(line["person"])
    )
    return to_frame(ordered, _PERSON_TOTAL_COLUMNS, _PEOPLE_DTYPES)


_UNCATEGORIZED_INCOME_COLUMNS = [
    "person",
    "row_count",
    "amount_cents",
    "currency",
    "rows_left_out",
]
_UNCATEGORIZED_INCOME_DTYPES = {
    "row_count": "int64",
    "amount_cents": "int64",
    "rows_left_out": "int64",
}

# The only account type the People warning looks at: money into checking is
# income unless it is sorted or paired as a transfer.
_CHECKING_TYPE = "checking"


def _is_uncategorized_checking_income(row: dict) -> bool:
    """Say whether a row is money into checking that has no category yet.

    Args:
        row: A converted row dict.

    Returns:
        True when the row counts as income, is on a checking account, and is
        still `uncategorized`.
    """
    return (
        counts_as_income(row)
        and not is_gift(row)
        and row["account_type"] == _CHECKING_TYPE
        and row["category"] == UNCATEGORIZED_CATEGORY
    )


def get_uncategorized_income(
    connection: sqlite3.Connection,
    filters: Filters,
    read_rows: RowReader = read_converted_rows,
) -> pd.DataFrame:
    """Count the money coming into checking accounts that has no category.

    Such rows still count as income (they are real money in until somebody
    says otherwise), so the People page warns that the income figure is
    inflated until they are sorted on the Review page or paired as transfers. The
    person filter is ignored, like the rest of the People page.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates and the reporting currency.
        read_rows: How to get the rows; the usual way reads them now.

    Returns:
        Columns `person`, `row_count`, `amount_cents`, `currency` and
        `rows_left_out` (rows with no exchange rate: counted, but adding no
        money). One line per person who has such rows, then each set of several;
        an empty table when there are none.
    """
    everyone = dataclasses.replace(filters, person=EVERYONE)
    lines: dict[str, dict] = {}
    for row in read_rows(connection, everyone):
        if not _is_uncategorized_checking_income(row):
            continue
        person = counted_person(row)
        line = lines.setdefault(
            person,
            {
                "person": person,
                "row_count": 0,
                "amount_cents": 0,
                "currency": filters.currency,
                "rows_left_out": 0,
            },
        )
        line["row_count"] += 1
        cents = row["reporting_amount_cents"]
        if cents is None:
            line["rows_left_out"] += 1
        else:
            line["amount_cents"] += cents

    household = people.read_household(connection)
    ordered = sorted(
        lines.values(), key=lambda line: household.place_of(line["person"])
    )
    return to_frame(
        ordered, _UNCATEGORIZED_INCOME_COLUMNS, _UNCATEGORIZED_INCOME_DTYPES
    )


def _person_transfer_line(pair: ConfirmedPair) -> dict:
    """Describe one person-to-person pair for the People page.

    Args:
        pair: A confirmed pair whose halves belong to two different people.

    Returns:
        A dict with the `_PERSON_TRANSFER_COLUMNS`, except the reporting
        amount and currency, which are added after conversion.
    """
    counted = pair.counted_half
    return {
        "txn_date": counted.txn_date,
        "from_person": pair.out_half.owner,
        "to_person": pair.in_half.owner,
        "from_account_name": pair.out_half.account_name,
        "to_account_name": pair.in_half.account_name,
        # Money out is stored negative; show each amount as a positive size.
        "out_amount_cents": -pair.out_half.amount_cents,
        "out_currency": pair.out_half.currency,
        "in_amount_cents": pair.in_half.amount_cents,
        "in_currency": pair.in_half.currency,
        "refund_counts_on": None,
    }


def _refund_sent_line(refund: RefundSent) -> dict:
    """Describe a refund that arrived with somebody else, like a transfer.

    It came from a shop, so it has no account it was sent from.
    """
    row = refund.row
    return {
        "txn_date": row["txn_date"],
        "from_person": refund.buyer,
        "to_person": refund.receiver,
        "from_account_name": None,
        "to_account_name": row["account_name"],
        "out_amount_cents": row["amount_cents"],
        "out_currency": row["currency"],
        "in_amount_cents": row["amount_cents"],
        "in_currency": row["currency"],
        "reporting_amount_cents": row["reporting_amount_cents"],
        "reporting_currency": row["reporting_currency"],
        "refund_counts_on": row["counts_on"],
    }


def _wire_sent_line(wire: WireSent) -> dict:
    """Describe a marked wire like a transfer.

    Nobody knows the name of the account it went to, so that stays empty.
    """
    row = wire.row
    cents = row["reporting_amount_cents"]
    return {
        "txn_date": row["txn_date"],
        "from_person": wire.sender,
        "to_person": wire.receiver,
        "from_account_name": row["account_name"],
        "to_account_name": None,
        # Money out is stored negative; show each amount as a positive size.
        "out_amount_cents": -row["amount_cents"],
        "out_currency": row["currency"],
        "in_amount_cents": -row["amount_cents"],
        "in_currency": row["currency"],
        "reporting_amount_cents": None if cents is None else -cents,
        "reporting_currency": row["reporting_currency"],
        "refund_counts_on": None,
    }


def get_person_transfers(
    connection: sqlite3.Connection, filters: Filters, with_refunds_sent: bool = True
) -> pd.DataFrame:
    """List money moved from one person's account to another person's.

    These are the transfers that move paid figures (see `get_person_totals`).
    A pair is listed when its counted half's date is inside the filter dates,
    so a pair that crosses New Year appears in one year only. The counted
    half is the money-out half when it is a bank row, otherwise the money-in
    bank row; it is converted into the reporting currency at its own date.
    A brokerage half is read only to name it, never summed. A wire from a brokerage
    account that was marked as sent to somebody is listed too, on its own day; the
    account it went to has no name. Pairs pairing a
    person with the same person, or with a shared account, are not listed. Rows marked
    `transfer` by hand have no partner and are not listed. The person filter
    is ignored.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, the reporting currency and the refund choice.
        with_refunds_sent: False leaves out the refunds that arrived with somebody
            else (`read_refunds_sent`). Only tests say False, to compare.

    Returns:
        Columns `txn_date`, `from_person`, `to_person`, `from_account_name`,
        `to_account_name`, `out_amount_cents` and `out_currency` (the
        money-out half, as a positive size), `in_amount_cents` and
        `in_currency` (the money-in half), `reporting_amount_cents`
        (positive, or missing when there is no exchange rate),
        `reporting_currency`, and `refund_counts_on` (only on a refund, which has no
        account it was sent from). Ordered by date, then the transfers by pair id,
        then the refunds, then the marked wires.
    """
    start = filters.start_date.isoformat()
    end = filters.end_date.isoformat()
    household = people.read_household(connection)
    pairs = [
        pair
        for pair in read_confirmed_pairs(connection).values()
        if pair.is_person_to_person(household)
        and start <= pair.counted_half.txn_date <= end
    ]
    pairs.sort(key=lambda pair: (pair.counted_half.txn_date, pair.pair_id))

    # Convert each counted half at its own date, the same way every row is.
    rows_to_convert = [
        {
            "split_id": None,
            "txn_date": pair.counted_half.txn_date,
            "currency": pair.counted_half.currency,
            "amount_cents": pair.counted_half.amount_cents,
        }
        for pair in pairs
    ]
    converted = _add_reporting(connection, rows_to_convert, [], filters.currency)

    lines = []
    for pair, conversion in zip(pairs, converted, strict=True):
        line = _person_transfer_line(pair)
        cents = conversion["reporting_amount_cents"]
        line["reporting_amount_cents"] = None if cents is None else abs(cents)
        line["reporting_currency"] = conversion["reporting_currency"]
        lines.append(line)

    # Only dates, currency and refund choice, like the pairs above.
    plain = Filters(
        filters.start_date,
        filters.end_date,
        currency=filters.currency,
        refunds=filters.refunds,
    )
    if with_refunds_sent:
        refunds = read_refunds_sent(connection, plain)
        lines += [_refund_sent_line(refund) for refund in refunds]
    lines += [_wire_sent_line(wire) for wire in read_wires_sent(connection, plain)]
    # `sorted` keeps the order of lines with the same date.
    lines = sorted(lines, key=lambda line: line["txn_date"])
    return to_frame(lines, _PERSON_TRANSFER_COLUMNS, _PEOPLE_DTYPES)


def _income_streams(rows: list[dict], by_source: bool) -> list[money_streams.Stream]:
    """Add income up into the streams of the Sankey's left side.

    Args:
        rows: Converted rows; only income with an exchange rate is used.
        by_source: True for one stream per person and source, else one per person.

    Returns:
        The streams, in no particular order.
    """
    income_rows = [row for row in rows if counts_as_income(row)]
    groups = _add_up(
        income_rows,
        lambda row: (row["paid_by"], _income_source(row) if by_source else None),
    )
    streams = []
    for (person, source), (cents, _left_out) in groups.items():
        streams.append(
            money_streams.Stream(
                money_streams.SIDE_IN,
                money_streams.KIND_INCOME,
                person if source is None else source,
                cents,
                person=person,
                target=ChartTarget(TARGET_INCOME, person=person, source=source),
            )
        )
    return streams


def _spending_streams(rows: list[dict], by_group: bool) -> list[money_streams.Stream]:
    """Add spending up into the streams of the Sankey's right side.

    Args:
        rows: Converted rows; only spending with an exchange rate is used.
        by_group: True for one stream per category group, else one per category.

    Returns:
        The streams, in no particular order. A total below zero means refunds were
        larger than purchases.
    """
    spending_rows = [row for row in rows if counts_as_spending(row)]
    groups = _add_up(
        spending_rows,
        lambda row: (row["category_group"], None if by_group else row["category"]),
    )
    streams = []
    for (group, category), (cents, _left_out) in groups.items():
        streams.append(
            money_streams.Stream(
                money_streams.SIDE_OUT,
                money_streams.KIND_SPENDING,
                group if category is None else category,
                # Spending is stored as money-out (negative), so flip it.
                -cents,
                category_group=group,
                target=ChartTarget(
                    TARGET_SPENDING, category=category, category_group=group
                ),
            )
        )
    return streams


def get_money_streams(
    connection: sqlite3.Connection,
    filters: Filters,
    by_source: bool = False,
    by_group: bool = False,
    read_rows: RowReader = read_converted_rows,
) -> money_streams.Streams:
    """Say where the money came from and where it went, for the Sankey.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, currency and refund choice.
        by_source: True splits each person's income by its source.
        by_group: True joins the spending of a category group into one stream.
        read_rows: How to get the rows; the usual way reads them now.

    Returns:
        The streams; both sides add up to the same cents.
    """
    rows = read_rows(connection, filters)
    rows_left_out = sum(
        1
        for row in rows
        if row["reporting_amount_cents"] is None
        and (counts_as_income(row) or counts_as_spending(row))
    )
    return money_streams.make_streams(
        _income_streams(rows, by_source),
        _spending_streams(rows, by_group),
        rows_left_out,
        filters.currency,
        people.read_household(connection),
    )


@dataclass(frozen=True)
class PartByMonth:
    """One group's or category's spending, month by month.

    Attributes:
        currency: The reporting currency.
        months: Every `YYYY-MM` of the dates, in order.
        cents: Spending in each of those months. Refunds lower it, so it can be
            below zero.
        rows_left_out: Spending rows of the part with no exchange rate.
    """

    currency: str
    months: list[str]
    cents: list[int]
    rows_left_out: int


def get_part_by_month(
    connection: sqlite3.Connection,
    filters: Filters,
    part: ChartTarget,
    read_rows: RowReader = read_converted_rows,
) -> PartByMonth:
    """Add up one group's or category's spending for each month.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, currency and refund choice.
        part: A spending target naming a group or a category, without a month.
        read_rows: How to get the rows; the usual way reads them now.

    Returns:
        One amount per month, zero for a month without rows.
    """
    matching = [
        row for row in read_rows(connection, filters) if _matches_target(row, part)
    ]
    by_month = _add_up(matching, lambda row: row["counts_on"][:7])
    months = _months_between(filters.start_date, filters.end_date)
    return PartByMonth(
        currency=filters.currency,
        months=months,
        cents=[-by_month.get(month, [0, 0])[0] for month in months],
        rows_left_out=sum(left_out for _cents, left_out in by_month.values()),
    )


@dataclass(frozen=True)
class Move:
    """Money one person sent another in a month, added up.

    Attributes:
        month: `YYYY-MM` of the counted half of the transfers.
        sender: The person who sent it.
        receiver: The person who received it.
        cents: Whole cents in the reporting currency, above zero.
    """

    month: str
    sender: str
    receiver: str
    cents: int


@dataclass(frozen=True)
class WhoPaid:
    """What each person paid, month by month (the "Who paid" chart).

    A month's amounts over all payers add up to the month's spending: what one person
    sent another is added to the first and taken off the second.

    Attributes:
        currency: The reporting currency.
        months: Every `YYYY-MM` of the dates; empty when there is nothing to show.
        payers: The people in order, then each set of several that paid anything.
        cents: For each payer, the amount of each month. It can be below zero.
        moves: The transfers between people inside those amounts.
        rows_left_out: Spending rows and transfers with no exchange rate.
        warnings: Money sent to somebody's account outside the app, of which nobody has
            entered what was spent. Paid is lower by it.
    """

    currency: str
    months: list[str]
    payers: list[str]
    cents: dict[str, dict[str, int]]
    moves: list[Move]
    rows_left_out: int
    warnings: tuple[carried.WireWarning, ...] = ()

    def month_cents(self, month: str) -> int:
        """What everybody together paid in one month."""
        return sum(self.cents[payer][month] for payer in self.payers)

    def total_cents(self, payer: str | None = None) -> int:
        """What one payer, or everybody (None), paid in all the months."""
        if payer is None:
            return sum(self.month_cents(month) for month in self.months)
        return sum(self.cents[payer].values())


def get_who_paid(
    connection: sqlite3.Connection,
    filters: Filters,
    read_rows: RowReader = read_converted_rows,
    with_refunds_sent: bool = True,
) -> WhoPaid:
    """Say what each person paid in every month.

    Paid means the spending that counts toward the person (who funded it, else who
    paid), plus what they sent another person, minus what they received from one. The
    person filter is ignored. A person's months add up to their `paid_cents` in
    `get_person_totals` for the same filters.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, currency and refund choice.
        read_rows: How to get the rows; the usual way reads them now.
        with_refunds_sent: See `get_person_transfers`.

    Returns:
        The figures. With neither spending nor a transfer, `months` is empty.
    """
    everyone = dataclasses.replace(filters, person=EVERYONE)
    spending = [
        row for row in read_rows(connection, everyone) if counts_as_spending(row)
    ]
    transfers = get_person_transfers(connection, everyone, with_refunds_sent).to_dict(
        "records"
    )

    # Every person has a line, also with nothing paid. What several paid together
    # has one only when there is such spending.
    household = people.read_household(connection)
    paid_by_somebody = {counted_person(row) for row in spending}
    payers = sorted(
        paid_by_somebody | set(household.person_ids), key=household.place_of
    )
    months = []
    if spending or transfers:
        months = _months_between(filters.start_date, filters.end_date)
    cents = {payer: dict.fromkeys(months, 0) for payer in payers}
    rows_left_out = 0

    # Each person's own spending, month by month.
    for row in spending:
        if row["reporting_amount_cents"] is None:
            rows_left_out += 1
        else:
            cents[counted_person(row)][row["counts_on"][:7]] -= row[
                "reporting_amount_cents"
            ]

    # Then the money sent: up for the sender, down by the same cents for the receiver.
    moved: dict[tuple[str, str, str], int] = {}
    for transfer in transfers:
        amount = transfer["reporting_amount_cents"]
        if pd.isna(amount):
            rows_left_out += not _is_counted_already(transfer, filters)
            continue
        month = transfer["txn_date"][:7]
        sender, receiver = transfer["from_person"], transfer["to_person"]
        cents[sender][month] += int(amount)
        cents[receiver][month] -= int(amount)
        key = (month, sender, receiver)
        moved[key] = moved.get(key, 0) + int(amount)

    # By month, then in the order of the people.
    in_order = sorted(
        moved,
        key=lambda key: (
            key[0],
            household.place_of(key[1]),
            household.place_of(key[2]),
        ),
    )
    moves = [Move(*key, moved[key]) for key in in_order]
    warnings = find_wires_without_spending(connection, everyone)
    return WhoPaid(
        filters.currency, months, payers, cents, moves, rows_left_out, warnings
    )


def find_wires_without_spending(
    connection: sqlite3.Connection, filters: Filters
) -> tuple[carried.WireWarning, ...]:
    """Find money sent to an outside account while nothing is entered from there.

    It lowers what the receiver paid, though they may have paid for something with it.
    An estimate of theirs that ends on the day of the wire or later answers that. An
    amount that seems small does not matter: they may have kept the money.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates and currency.

    Returns:
        One warning for each sender and receiver, in the order of the people. A wire
        without an exchange rate lowers nothing, so it is not among them.
    """
    plain = Filters(filters.start_date, filters.end_date, currency=filters.currency)
    estimates = outside_estimates.list_estimates(connection)
    found: dict[tuple[str, str], int] = {}
    for wire in read_wires_sent(connection, plain):
        day = datetime.date.fromisoformat(wire.row["txn_date"])
        cents = wire.row["reporting_amount_cents"]
        if cents is None or outside_estimates.reaches(estimates, wire.receiver, day):
            continue
        key = (wire.receiver, wire.sender)
        # Money out is stored negative.
        found[key] = found.get(key, 0) - cents
    place_of = people.read_household(connection).place_of
    return tuple(
        carried.WireWarning(sender, receiver, found[receiver, sender])
        for receiver, sender in sorted(found, key=lambda key: tuple(map(place_of, key)))
    )


# --- Who carried what -----------------------------------------------------------

# Whom each cost is for, by the day it counts on, and whether those people were
# everybody when it was stored. A linked refund has both from its purchase. Two fixed
# texts, one for each way to count refunds, because a view's name cannot be a `?` value.
_FOR_COLUMNS_SQL = (
    "SELECT shown.transaction_id, shown.split_id, shown.for_people,"
    " shown.for_people = (SELECT since.set_id FROM everybody_since AS since"
    "   WHERE since.first_transaction_id"
    "     <= COALESCE(link.purchase_transaction_id, shown.transaction_id)"
    "   ORDER BY since.first_transaction_id DESC LIMIT 1) AS is_for_everybody"
)
_FOR_LINK_SQL = (
    " AS shown LEFT JOIN refund_links AS link"
    " ON link.refund_link_id = shown.refund_link_id AND shown.refund_link_on_hold = 0"
    " WHERE shown.counts_on BETWEEN ? AND ?"
)
_WHOM_COSTS_ARE_FOR_SQL = {
    WITH_PURCHASE: _FOR_COLUMNS_SQL + " FROM v_effective_transactions" + _FOR_LINK_SQL,
    ON_ARRIVAL: _FOR_COLUMNS_SQL + " FROM v_refunds_when_they_arrived" + _FOR_LINK_SQL,
}


def _carried_sums(
    connection: sqlite3.Connection, filters: Filters, read_rows: RowReader
) -> tuple[carried.Sums, int, int]:
    """Add up the rows for `get_who_carried_what`.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, currency and refund choice.
        read_rows: How to get the rows.

    Returns:
        The sums, how many costs have no exchange rate, and how many other amounts.
    """
    days = (filters.start_date.isoformat(), filters.end_date.isoformat())
    for_people = {
        (row["transaction_id"], row["split_id"]): row
        for row in connection.execute(_WHOM_COSTS_ARE_FOR_SQL[filters.refunds], days)
    }
    spending_cents = costs_left_out = 0
    cost_by_set: dict[str, int] = {}
    everybody_by_set: dict[str, int] = {}
    for row in read_rows(connection, filters):
        if not counts_as_spending(row):
            continue
        if row["reporting_amount_cents"] is None:
            costs_left_out += 1
            continue
        # Spending is stored as money out (negative), so flip it.
        cents = -row["reporting_amount_cents"]
        spending_cents += cents
        whom = for_people[row["transaction_id"], row["split_id"]]
        set_id = whom["for_people"]
        cost_by_set[set_id] = cost_by_set.get(set_id, 0) + cents
        if whom["is_for_everybody"]:
            everybody_by_set[set_id] = everybody_by_set.get(set_id, 0) + cents

    # What was typed about accounts outside the app counts here and nowhere else.
    counted = outside_estimates.read_counted(
        connection, filters.start_date, filters.end_date, filters.currency
    )
    costs_without_rate = costs_left_out + sum(1 for one in counted if one.cents is None)

    # Who paid, who sent and whose income: exactly what the People page says.
    totals = get_person_totals(connection, filters, read_rows).to_dict("records")
    sums = carried.Sums(
        spending_cents=spending_cents,
        cost_by_set=cost_by_set,
        everybody_by_set=everybody_by_set,
        paid_by_set={line["person"]: line["spent_cents"] for line in totals},
        moved={
            line["person"]: line["sent_cents"] - line["received_cents"]
            for line in totals
            if line["sent_cents"] or line["received_cents"]
        },
        income_by_set={line["person"]: line["earned_cents"] for line in totals},
        gifts={line["person"]: line["gift_cents"] for line in totals},
        estimates=[
            carried.EstimatePart(
                one.estimate.person_id, one.estimate.for_people, one.cents
            )
            for one in counted
            if one.cents is not None
        ],
    )
    all_left_out = sum(line["rows_left_out"] for line in totals)
    return sums, costs_without_rate, all_left_out - costs_left_out


_BANK_DAY_SQL = "SELECT txn_date FROM v_effective_transactions WHERE transaction_id = ?"
_NEWEST_BANK_DAY_SQL = "SELECT MAX(txn_date) FROM v_effective_transactions"

# Brokerage files are loaded by hand, so they are nearly always a few days older than
# the bank rows. The view only says so when they end more than this many days earlier.
FILES_END_EARLY_DAYS = 7


def _files_that_end(
    connection: sqlite3.Connection, marks: brokerage_marks.Marks, filters: Filters
) -> tuple[carried.FilesEnd, ...]:
    """Find accounts with counted deposits whose files end long before the bank rows.

    Money that was counted as income there may have moved to a bank account since. Until
    the next file is loaded, the app cannot know that, and would count it again.

    Args:
        connection: An open connection from `db.connect()`.
        marks: The marked brokerage rows.
        filters: Only deposits since its first day matter.

    Returns:
        The accounts whose files end more than `FILES_END_EARLY_DAYS` days before the
        newest bank row, by name.
    """
    newest_text = connection.execute(_NEWEST_BANK_DAY_SQL).fetchone()[0]
    if newest_text is None:
        return ()
    # Files that end on this day or later are new enough.
    oldest_fine_day = datetime.date.fromisoformat(newest_text) - datetime.timedelta(
        days=FILES_END_EARLY_DAYS
    )
    accounts = {
        row.account_id: row.account_name
        for row in marks.counting
        if row.kind != brokerage_marks.SENT and row.day >= filters.start_date
    }
    found = []
    for account_id, name in accounts.items():
        last_day = schwab_files.known_up_to(connection, account_id)
        if last_day is not None and last_day < oldest_fine_day:
            found.append(carried.FilesEnd(name, last_day))
    return tuple(sorted(found, key=lambda one: one.account_name))


def _count_waiting(
    connection: sqlite3.Connection, marks: brokerage_marks.Marks, filters: Filters
) -> int:
    """Count the amounts of some days that count nowhere until somebody decides.

    A marked row and the bank deposit that may be its other half wait for one decision,
    so together they are one.
    """
    first, last = filters.start_date, filters.end_date
    count = sum(1 for row in marks.resting if first <= row.day <= last)
    for transaction_id in marks.held_back - marks.halves_of_marked:
        found = connection.execute(_BANK_DAY_SQL, (transaction_id,)).fetchone()
        if first.isoformat() <= found["txn_date"] <= last.isoformat():
            count += 1
    return count


def _read_outside(connection: sqlite3.Connection, filters: Filters) -> carried.Outside:
    """Read what "Who carried what" has to say about money outside the bank accounts.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates and currency.

    Returns:
        The warnings and notes; everything is empty while nothing is marked or typed.
    """
    marks = brokerage_marks.read_marks(connection)
    return carried.Outside(
        warnings=find_wires_without_spending(connection, filters),
        has_wire=any(
            row.kind == brokerage_marks.SENT
            and filters.start_date <= row.day <= filters.end_date
            for row in marks.counting
        ),
        waiting=_count_waiting(connection, marks, filters),
        files_end=_files_that_end(connection, marks, filters),
        overlaps=tuple(
            (one.estimate.account_name, one.account_name)
            for one in outside_estimates.find_overlaps(connection)
        ),
    )


def get_who_carried_what(
    connection: sqlite3.Connection,
    currency: str,
    refunds: str,
    today: datetime.date,
    read_rows: RowReader = read_converted_rows,
) -> carried.Carried | None:
    """Say what each person paid, whose cost it was, and their income.

    Args:
        connection: An open connection from `db.connect()`.
        currency: The reporting currency.
        refunds: The page's refund choice.
        today: The last day that counts.
        read_rows: How to get the rows; the usual way reads them now.

    Returns:
        The figures since the starting day, or None while no day is set.

    Raises:
        carried.CarriedError: If they do not add up.
    """
    first_day = settings.read_starting_day(connection)
    if first_day is None:
        return None
    # The computer's clock may have been set back since the day was chosen.
    filters = Filters(min(first_day, today), today, currency=currency, refunds=refunds)
    household = people.read_household(connection)
    sums, costs_left_out, others_left_out = _carried_sums(
        connection, filters, read_rows
    )
    _number, everybody_now = everybody.read_everybodies(connection)[-1]
    deposits, wires = brokerage_marks.count_unexplained(connection, first_day, today)
    return carried.Carried(
        first_day=first_day,
        currency=currency,
        lines=carried.add_up(sums, household),
        costs=carried.in_order(sums, household, everybody_now),
        everybody_now=everybody_now,
        has_joint_costs=any(
            cents and not household.is_person(set_id)
            for set_id, cents in sums.paid_by_set.items()
        ),
        costs_left_out=costs_left_out,
        others_left_out=others_left_out,
        deposits=deposits,
        wires=wires,
        outside=_read_outside(connection, filters),
    )


# --- Items --------------------------------------------------------------------

# "All time" for the item summary. ISO date text still sorts correctly at
# these extremes, so they work in the same BETWEEN as any other range.
ALL_TIME_START = datetime.date.min
ALL_TIME_END = datetime.date.max

_ITEM_COLUMNS = [
    "item_id",
    "name",
    "status",
    "notes",
    "currency",
    "cost_cents",
    "proceeds_cents",
    "net_cents",
    "rows_left_out",
    "linked_rows",
    "first_purchase_date",
    "last_sale_date",
    "bought_at",
    "sold_at",
    "days_held",
    "sale_before_purchase",
    "estimated_resale_cents",
    "estimated_resale_currency",
]

_ITEM_DTYPES = {
    "item_id": "int64",
    "cost_cents": "int64",
    "proceeds_cents": "int64",
    "net_cents": "int64",
    "rows_left_out": "int64",
    "linked_rows": "int64",
    "days_held": "Int64",
    "sale_before_purchase": "bool",
    "estimated_resale_cents": "Int64",
}

# Every item with its estimate, and what the item's rows say about WHEN things
# happened, over all dates and everyone (the first purchase, the last sale, the
# first sale, and how many rows are linked at all). `LEFT JOIN` keeps items
# that have no linked rows. It goes by `counts_on`, so a linked refund can never pass
# for the first purchase.
_ITEM_FACTS_SQL = (
    "SELECT i.item_id, i.name, i.status, i.notes, i.estimated_resale_cents,"
    " i.estimated_resale_currency,"
    " COUNT(v.item_id) AS linked_rows,"
    " MIN(CASE WHEN v.item_role = ? THEN v.counts_on END) AS first_purchase_date,"
    " MAX(CASE WHEN v.item_role = ? THEN v.counts_on END) AS last_sale_date,"
    " MIN(CASE WHEN v.item_role = ? THEN v.counts_on END) AS first_sale_date"
    " FROM items AS i LEFT JOIN v_effective_transactions AS v"
    " ON v.item_id = i.item_id GROUP BY i.item_id ORDER BY lower(i.name), i.item_id"
)

# The place of every purchase and sale row linked to an item, oldest first.
# This is a separate read from `_converted_rows` because that one follows the
# date and person filters, and "where was it bought" must not change with them.
_ITEM_PLACES_SQL = (
    "SELECT item_id, item_role, place_name FROM v_effective_transactions"
    " WHERE item_id IS NOT NULL AND item_role IN (?, ?) AND place_name IS NOT NULL"
    " ORDER BY counts_on, transaction_id, piece_number"
)
PLACE_NAME_SEPARATOR = ", "

_ITEM_ROWS_SQL = (
    _SELECT_TRANSACTION_COLUMNS
    + " FROM v_effective_transactions WHERE item_id = ?"
    + " ORDER BY txn_date, transaction_id, piece_number"
)


def all_time(filters: Filters) -> Filters:
    """Widen filters to every date, keeping person, currency, and narrowing.

    Args:
        filters: The screen's filters.

    Returns:
        A copy that covers all dates.
    """
    return dataclasses.replace(
        filters, start_date=ALL_TIME_START, end_date=ALL_TIME_END
    )


def _days_held(
    status: str,
    first_purchase_date: str | None,
    last_sale_date: str | None,
    today: datetime.date,
) -> int | None:
    """Count the calendar days an item was (or has been) held.

    A sold item counts from first purchase to last sale; a held item counts
    from first purchase to today. Subtracting two dates counts real calendar
    days, so leap days are included.

    Args:
        status: `held` or `sold`.
        first_purchase_date: ISO date text, or None.
        last_sale_date: ISO date text, or None.
        today: The date to count up to for a held item.

    Returns:
        The number of days, or None when a needed date is missing.
    """
    if first_purchase_date is None:
        return None
    start = datetime.date.fromisoformat(first_purchase_date)

    if status == items.SOLD:
        if last_sale_date is None:
            return None
        return (datetime.date.fromisoformat(last_sale_date) - start).days
    return (today - start).days


def _item_money(rows: list[dict]) -> dict[int, dict[str, int]]:
    """Add up each item's counted rows, in the reporting currency.

    Args:
        rows: Converted rows (from `_converted_rows`). Only rows linked to an
            item matter.

    Returns:
        `{item_id: {"cost": ..., "proceeds": ..., "left_out": ...,
        "counted": ...}}`. Cost is positive. A row with no exchange rate is
        counted in `left_out` and adds nothing to the sums.
    """
    money: dict[int, dict[str, int]] = {}
    for row in rows:
        if row["item_id"] is None:
            continue
        sums = money.setdefault(
            row["item_id"], {"cost": 0, "proceeds": 0, "left_out": 0, "counted": 0}
        )
        sums["counted"] += 1
        amount = row["reporting_amount_cents"]
        if amount is None:
            sums["left_out"] += 1
        elif row["item_role"] == items.SALE:
            sums["proceeds"] += amount
        else:
            sums["cost"] -= amount
    return money


def _item_places(
    connection: sqlite3.Connection,
) -> dict[tuple[int, str], str]:
    """Say where each item was bought and where it was sold.

    Uses ALL of an item's rows, whatever the filters. A row with no place adds
    nothing. Each place name is listed once, in the date order it first
    appears, and the names are joined by `PLACE_NAME_SEPARATOR`.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        `{(item_id, role): "Paris, Rome"}` for the roles `purchase` and
        `sale`. A pair with no place is missing from the dict.
    """
    names_by_key: dict[tuple[int, str], list[str]] = {}
    sql_rows = connection.execute(
        _ITEM_PLACES_SQL, (items.PURCHASE, items.SALE)
    ).fetchall()
    for row in sql_rows:
        names = names_by_key.setdefault((row["item_id"], row["item_role"]), [])
        # Keep the first appearance only, so the order stays by date.
        if row["place_name"] not in names:
            names.append(row["place_name"])
    return {
        key: PLACE_NAME_SEPARATOR.join(names) for key, names in names_by_key.items()
    }


def _item_summary_row(
    facts: sqlite3.Row,
    sums: dict[str, int],
    currency: str,
    today: datetime.date,
    places_by_role: dict[tuple[int, str], str],
) -> dict[str, object]:
    """Make one item's summary row.

    Args:
        facts: The item's row from `_ITEM_FACTS_SQL`.
        sums: The item's sums from `_item_money`.
        currency: The reporting currency.
        today: The date to count up to for a held item.
        places_by_role: From `_item_places`.

    Returns:
        A dict with every column in `_ITEM_COLUMNS`.
    """
    purchase = facts["first_purchase_date"]
    first_sale = facts["first_sale_date"]
    return {
        "item_id": facts["item_id"],
        "name": facts["name"],
        "status": facts["status"],
        "notes": facts["notes"],
        "currency": currency,
        "cost_cents": sums["cost"],
        "proceeds_cents": sums["proceeds"],
        "net_cents": sums["proceeds"] - sums["cost"],
        "rows_left_out": sums["left_out"],
        "linked_rows": facts["linked_rows"],
        "first_purchase_date": purchase,
        "last_sale_date": facts["last_sale_date"],
        "bought_at": places_by_role.get((facts["item_id"], items.PURCHASE), ""),
        "sold_at": places_by_role.get((facts["item_id"], items.SALE), ""),
        "days_held": _days_held(
            facts["status"], purchase, facts["last_sale_date"], today
        ),
        # A sale dated before the purchase is odd but reported as it is.
        "sale_before_purchase": (
            purchase is not None and first_sale is not None and first_sale < purchase
        ),
        "estimated_resale_cents": facts["estimated_resale_cents"],
        "estimated_resale_currency": facts["estimated_resale_currency"],
    }


def get_item_summary(
    connection: sqlite3.Connection,
    filters: Filters | None = None,
    today: datetime.date | None = None,
) -> pd.DataFrame:
    """Summarize each item: cost, proceeds, net, dates, and days held.

    Every linked row is converted to the reporting currency at its OWN date,
    the same way every other total is, so an item that spans two years never
    moves either year's totals. First purchase, last sale, and days held use
    ALL of an item's rows, whatever the filters; only cost, proceeds, and net
    follow them.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Which linked rows to count. None means all time, everyone,
            and the default reporting currency.
        today: The date a held item is counted up to. None means today.

    Returns:
        One row per item, ordered by name, with the columns `_ITEM_COLUMNS`.
        An item with no linked rows at all is listed with zeros. An item that
        has linked rows but none of them counted under the filters is left
        out. Money is whole cents in the reporting currency.
    """
    if filters is None:
        filters = Filters(ALL_TIME_START, ALL_TIME_END)
    if today is None:
        today = datetime.date.today()

    money = _item_money(_converted_rows(connection, filters))
    facts_rows = connection.execute(
        _ITEM_FACTS_SQL, (items.PURCHASE, items.SALE, items.SALE)
    ).fetchall()

    places_by_role = _item_places(connection)
    summary_rows = []
    for facts in facts_rows:
        sums = money.get(
            facts["item_id"], {"cost": 0, "proceeds": 0, "left_out": 0, "counted": 0}
        )
        # Hidden: it has linked rows, but none are counted under the filters.
        if facts["linked_rows"] > 0 and sums["counted"] == 0:
            continue
        summary_rows.append(
            _item_summary_row(facts, sums, filters.currency, today, places_by_role)
        )
    return to_frame(summary_rows, _ITEM_COLUMNS, _ITEM_DTYPES)


_HELD_ESTIMATE_COLUMNS = [
    "item_id",
    "name",
    "currency",
    "estimate_cents",
    "estimate_note",
]
_HELD_ESTIMATE_DTYPES = {"item_id": "int64", "estimate_cents": "Int64"}


def _held_item_estimate(
    connection: sqlite3.Connection, item: dict, currency: str
) -> tuple[int | None, str]:
    """Work out one held item's estimate in the reporting currency.

    Args:
        connection: An open connection from `db.connect()`.
        item: The item's row from `get_item_summary`.
        currency: The reporting currency.

    Returns:
        `(cents, ESTIMATED)`, or `(None, NO_ESTIMATE)` when none is set, or
        `(None, NO_RATE)` when it can't be converted.
    """
    if pd.isna(item["estimated_resale_cents"]):
        return None, projections.NO_ESTIMATE

    # `int()` because a value read from a DataFrame isn't a plain Python int.
    converted_cents = fx.convert_at_latest_rate(
        connection,
        int(item["estimated_resale_cents"]),
        item["estimated_resale_currency"],
        currency,
    )
    if converted_cents is None:
        return None, projections.NO_RATE
    return converted_cents, projections.ESTIMATED


def get_held_item_estimates(
    connection: sqlite3.Connection, person: str, currency: str
) -> pd.DataFrame:
    """List the items still held, and what each is expected to sell for.

    Built on `get_item_summary`, which already hides an item whose linked rows
    belong only to someone else and keeps one with no linked rows for everyone.
    `all_time` is safe here because this path has no list of months. Sold items are
    left out: their real proceeds are already in history.

    Args:
        connection: An open connection from `db.connect()`.
        person: `everyone` or a person's id.
        currency: The reporting currency.

    Returns:
        Columns `item_id`, `name`, `currency`, `estimate_cents` (nullable `Int64`),
        and `estimate_note`, ordered by name. Empty, with every column, when no
        item is held.
    """
    filters = Filters(ALL_TIME_START, ALL_TIME_END, person, currency=currency)
    summary = get_item_summary(connection, filters)

    rows = []
    for item in summary.to_dict("records"):
        if item["status"] != items.HELD:
            continue
        estimate_cents, note = _held_item_estimate(connection, item, currency)
        rows.append(
            {
                "item_id": item["item_id"],
                "name": item["name"],
                "currency": currency,
                "estimate_cents": estimate_cents,
                "estimate_note": note,
            }
        )
    return to_frame(rows, _HELD_ESTIMATE_COLUMNS, _HELD_ESTIMATE_DTYPES)


def get_item_totals(
    summary: pd.DataFrame, currency: str = DEFAULT_REPORTING_CURRENCY
) -> dict[str, object]:
    """Add up the listed items for the totals line.

    Args:
        summary: From `get_item_summary`.
        currency: The reporting currency, used when the table is empty.

    Returns:
        A dict with `currency`, `cost_cents`, `proceeds_cents`, `net_cents`,
        and `rows_left_out`.
    """
    if not summary.empty:
        currency = str(summary["currency"].iloc[0])
    return {
        "currency": currency,
        "cost_cents": int(summary["cost_cents"].sum()),
        "proceeds_cents": int(summary["proceeds_cents"].sum()),
        "net_cents": int(summary["net_cents"].sum()),
        "rows_left_out": int(summary["rows_left_out"].sum()),
    }


def get_item_rows(
    connection: sqlite3.Connection,
    item_id: int,
    reporting_currency: str = DEFAULT_REPORTING_CURRENCY,
) -> pd.DataFrame:
    """List every row and piece linked to one item, oldest first.

    Args:
        connection: An open connection from `db.connect()`.
        item_id: The item.
        reporting_currency: The currency to convert the amounts into.

    Returns:
        The `TRANSACTION_COLUMNS` for every linked row or piece, over all
        dates and everyone.
    """
    rows = [dict(r) for r in connection.execute(_ITEM_ROWS_SQL, (item_id,))]

    # Converting a piece needs all of its receipt's pieces.
    receipt_ids = {row["transaction_id"] for row in rows if row["split_id"]}
    pieces: list[dict] = []
    for receipt_id in sorted(receipt_ids):
        piece_rows = connection.execute(_PIECES_OF_RECEIPT_SQL, (receipt_id,))
        pieces.extend(dict(piece) for piece in piece_rows)
    return _transaction_frame(
        connection, _add_reporting(connection, rows, pieces, reporting_currency)
    )


def get_rows_of(
    connection: sqlite3.Connection, transaction_ids: list[int], currency: str
) -> list[dict]:
    """Read a few transactions, whole or in pieces, converted like the charts do.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_ids: The bank rows.
        currency: The reporting currency.

    Returns:
        Row dicts with the view's columns plus `reporting_currency` and
        `reporting_amount_cents` (None without an exchange rate).
    """
    sql_rows = connection.execute(
        _ROWS_OF_TRANSACTIONS_SQL, (json.dumps(transaction_ids),)
    ).fetchall()
    rows = [dict(row) for row in sql_rows]
    pieces = _pieces_of_receipts(connection, rows)
    return _add_reporting(connection, rows, pieces, currency)


def get_effective_transactions(
    connection: sqlite3.Connection,
) -> list[dict[str, object]]:
    """List every effective transaction row, oldest first.

    Unsplit transactions appear once; split transactions appear as their
    pieces. Overrides and defaults are already applied.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        One dict per row, ordered by date, transaction, then piece number.
    """
    rows = connection.execute(
        "SELECT * FROM v_effective_transactions"
        " ORDER BY txn_date, transaction_id, piece_number"
    ).fetchall()
    return [dict(row) for row in rows]


# --- The Review list ----------------------------------------------------------

# Why a row waits on the Review page, in plain words. The view gives the
# reason as a short code; screens show the label.
REVIEW_REASON_LABELS = {
    "rule": "rule asks for review",
    "monthly": "monthly charge, no rule",
    "none": "no category",
}

REVIEW_COLUMNS = [
    "transaction_id",
    "split_id",
    "piece_number",
    "txn_date",
    "account_name",
    "amount_cents",
    "currency",
    "description",
    "suggested_category",
    "suggested_group",
    "review_reason",
    "rule_pattern",
    # Claude's stored suggestion for the row (all missing when
    # Claude made none). `claude_knows_merchant` is 1 or 0; `claude_clue` is
    # name, note, place, or surrounding_rows.
    "claude_category",
    "claude_note",
    "claude_knows_merchant",
    "claude_clue",
    # The row's extra categories, as a JSON list (text).
    "extra_categories",
]
_REVIEW_DTYPES = {
    "transaction_id": "int64",
    "split_id": "Int64",
    "piece_number": "Int64",
    "amount_cents": "int64",
    "claude_knows_merchant": "Int64",
}

# `needs_review` is worked out by the view, so a hand choice can never be
# listed here. `uncategorized` means nothing suggested a category (also for a monthly
# charge, whose default starts as that), so the suggestion is left blank. Otherwise
# "Accept suggestion" would store "uncategorized" as a hand choice, and the row would
# leave the list for good without ever getting a category.
# The columns and tables both Review lists read (without the word SELECT, so
# the Claude list below can put its three extra columns in front).
_REVIEW_FIELDS_SQL = (
    "v.transaction_id, v.split_id, v.piece_number, v.txn_date,"
    " v.account_name, v.amount_cents, v.currency, v.description,"
    " CASE v.category WHEN 'uncategorized' THEN NULL ELSE v.category END"
    " AS suggested_category,"
    " CASE v.category WHEN 'uncategorized' THEN NULL ELSE v.category_group END"
    " AS suggested_group,"
    " v.review_reason, v.rule_pattern,"
    " v.claude_category, v.claude_note, v.claude_knows_merchant, v.claude_clue,"
    " v.extra_categories"
    " FROM v_effective_transactions AS v"
)
# Newest first. `claude_suggestions` lists rows for Claude in this same order,
# so Claude sees them as the user does.
REVIEW_ORDER_SQL = " ORDER BY v.txn_date DESC, v.transaction_id, v.piece_number"
_REVIEW_ROWS_SQL = (
    "SELECT " + _REVIEW_FIELDS_SQL + " WHERE v.needs_review = 1" + REVIEW_ORDER_SQL
)


# The rows of the Review page, with every column of the list.
_WAITING_SQL = (
    _SELECT_TRANSACTION_COLUMNS
    + " FROM v_effective_transactions AS v WHERE v.needs_review = 1"
)
_WAITING_OR_CLAUDE_SQL = _WAITING_SQL + " OR v.category_source = 'claude'"
_MONEY_IN_SQL = (
    _SELECT_TRANSACTION_COLUMNS
    + " FROM v_effective_transactions AS v WHERE v.amount_cents > 0"
)


def read_rows_to_review(connection: sqlite3.Connection, with_own: bool) -> list[dict]:
    """Read every row that waits for a category, whatever its date or person.

    Args:
        connection: An open connection from `db.connect()`.
        with_own: True to add the rows Claude decided by itself.

    Returns:
        Newest first, with the `TRANSACTION_COLUMNS`. The converted amount is in the
        default currency, because the page has no currency choice.
    """
    return _read_newest_first(
        connection, _WAITING_OR_CLAUDE_SQL if with_own else _WAITING_SQL
    )


def read_money_in(connection: sqlite3.Connection) -> list[dict]:
    """Read every row with money coming in, to look for refunds among them.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        As `read_rows_to_review`.
    """
    return _read_newest_first(connection, _MONEY_IN_SQL)


def _read_newest_first(connection: sqlite3.Connection, sql: str) -> list[dict]:
    """Run one of the fixed texts above and add the converted amounts.

    Args:
        connection: An open connection from `db.connect()`.
        sql: `_WAITING_SQL`, `_WAITING_OR_CLAUDE_SQL` or `_MONEY_IN_SQL`.

    Returns:
        Row dicts, newest first.
    """
    found = connection.execute(sql + REVIEW_ORDER_SQL).fetchall()
    rows = [dict(row) for row in found]
    pieces = _pieces_of_receipts(connection, rows)
    return _add_reporting(connection, rows, pieces, DEFAULT_REPORTING_CURRENCY)


def list_special_groups_in_use(connection: sqlite3.Connection) -> list[str]:
    """List the two built-in groups that some row currently falls in.

    The Transactions page's Group drop-down offers `Uncategorized` and
    `No group` only when there is something to show under them.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        A subset of `Uncategorized` and `No group`, in that order.
    """
    # One pass over the view finds both groups (two separate queries would
    # each read every row when the group is missing).
    rows = connection.execute(
        "SELECT DISTINCT category_group FROM v_effective_transactions"
        " WHERE category_group IN (?, ?)",
        (UNCATEGORIZED_GROUP, NO_GROUP),
    ).fetchall()
    present = {row["category_group"] for row in rows}

    # Keep the fixed order: Uncategorized first, then No group.
    found = []
    for group in (UNCATEGORIZED_GROUP, NO_GROUP):
        if group in present:
            found.append(group)
    return found


def get_review_rows(connection: sqlite3.Connection) -> pd.DataFrame:
    """List every row that waits for a category decision.

    The Review page shows this list. It ignores dates, person, and currency
    on purpose: a waiting row must never be hidden by a filter. Money
    is in each row's own currency.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        One row per waiting row, newest first, with the `REVIEW_COLUMNS`.
        `suggested_category` is the category the view gives the row (None when
        that is `uncategorized`), and `review_reason` is `rule`, `monthly`, or `none`
        (see `REVIEW_REASON_LABELS`).
    """
    rows = connection.execute(_REVIEW_ROWS_SQL).fetchall()
    return to_frame([dict(row) for row in rows], REVIEW_COLUMNS, _REVIEW_DTYPES)


def count_review_rows(connection: sqlite3.Connection) -> int:
    """Count the rows that wait for a category decision.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        How many rows `get_review_rows` would list.
    """
    row = connection.execute(
        "SELECT COUNT(*) AS waiting FROM v_effective_transactions"
        " WHERE needs_review = 1"
    ).fetchone()
    return int(row["waiting"])


# A Schwab file whose rows are all from the day it was loaded: that day may not have
# been complete, so the file covers none (see `finance/schwab_files.py`).
NO_COMPLETE_DAY_TEXT = "loaded, but no complete day known yet"


@dataclass(frozen=True)
class AccountStatus:
    """How current one account's uploaded data is.

    `frozen=True` makes the value read-only once created, so a status cannot
    be changed by accident after it is read.

    Attributes:
        account_id: The account this status describes.
        current_through: The date of the latest uploaded row, or None when
            the account has no uploaded rows yet.
        uploaded_at: When the upload that brought that latest row happened
            (ISO text), or None when there is no data.
        pending_skipped: How many pending rows the most recent upload left
            out. Non-zero means the data is current only through the last
            posted transaction.
        has_files: True for a brokerage account with at least one Schwab file.
            Together with `current_through=None` it means that no file covers a
            complete day.
    """

    account_id: int
    current_through: datetime.date | None
    uploaded_at: str | None
    pending_skipped: int
    has_files: bool = False

    def describe(self) -> str:
        """Give the one-line status text the upload page will show.

        Returns:
            "no data yet", "current through YYYY-MM-DD", or the same with a
            note about pending rows, for example "current through 2026-03-18
            (last posted transaction; 2 pending not loaded)".
        """
        if self.current_through is None:
            return NO_COMPLETE_DAY_TEXT if self.has_files else "no data yet"

        text = f"current through {self.current_through.isoformat()}"
        if self.pending_skipped > 0:
            text += (
                f" (last posted transaction; {self.pending_skipped} pending not loaded)"
            )
        return text


def _account_kind(connection: sqlite3.Connection, account_id: int) -> str:
    """Find whether an account holds bank rows or brokerage activity.

    An account with no export format (manual-only) or an unknown account is
    treated as a bank account; it simply has no uploaded rows.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account to look up.

    Returns:
        `BANK_KIND` or `INVESTMENT_KIND`.
    """
    row = connection.execute(_ACCOUNT_FORMAT_SQL, (account_id,)).fetchone()
    if row is None or row["export_format"] is None:
        return BANK_KIND
    return get_format(row["export_format"]).kind


def _latest_pending_skipped(connection: sqlite3.Connection, account_id: int) -> int:
    """Read the pending count of the account's most recent upload.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account to look up.

    Returns:
        The count, or 0 when the account has never had an upload.
    """
    row = connection.execute(_LAST_UPLOAD_PENDING_SQL, (account_id,)).fetchone()
    if row is None:
        return 0
    return row["pending_skipped"]


def _brokerage_status(connection: sqlite3.Connection, account_id: int) -> AccountStatus:
    """Work out how far a brokerage account's Schwab files reach.

    A quiet account may have no row for weeks, so the day its files run through
    counts, not the last row's date (`finance/schwab_files.py`).

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The brokerage account.

    Returns:
        The status. `uploaded_at` is when the newest file that reaches that far was
        loaded. Brokerage rows are never pending.
    """
    files = schwab_files.list_files(connection, account_id)
    known_up_to = schwab_files.known_up_to(connection, account_id)
    if known_up_to is None:
        return AccountStatus(account_id, None, None, 0, has_files=bool(files))
    uploaded_at = next(
        file.uploaded_at for file in files if file.runs_through == known_up_to
    )
    return AccountStatus(account_id, known_up_to, uploaded_at, 0, has_files=True)


def get_account_status(
    connection: sqlite3.Connection, account_id: int
) -> AccountStatus:
    """Work out how current one account's uploaded data is.

    Only rows that came from a bank file count; manual entries are ignored
    because the question is "when did I last download from the bank?".

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account to describe.

    Returns:
        The account's status. An account with no uploaded rows gets
        `current_through=None` ("no data yet"); this never raises for it.
    """
    if _account_kind(connection, account_id) == INVESTMENT_KIND:
        return _brokerage_status(connection, account_id)

    latest_row = connection.execute(_LATEST_BANK_ROW_SQL, (account_id,)).fetchone()
    pending_skipped = _latest_pending_skipped(connection, account_id)

    if latest_row is None:
        return AccountStatus(account_id, None, None, pending_skipped)

    return AccountStatus(
        account_id=account_id,
        current_through=datetime.date.fromisoformat(latest_row["latest_date"]),
        uploaded_at=latest_row["uploaded_at"],
        pending_skipped=pending_skipped,
    )


_ACCOUNT_STATUS_COLUMNS = [
    *_ACCOUNT_COLUMNS,
    "status_text",
    "uploaded_at",
    "latest_balance_text",
]


def list_account_statuses(connection: sqlite3.Connection) -> pd.DataFrame:
    """List every account with a one-line status, for the upload page.

    Same order as `list_accounts` (owner, then name). It ignores the screen's
    date and person filters. It reads `accounts` and, through
    `get_account_status`, the raw tables, which the constitution allows for
    account freshness.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The `list_accounts` columns plus `status_text` (for example
        "current through 2026-03-18"), `uploaded_at` (ISO text, or None) and
        `latest_balance_text`: the newest balance a bank sync saved, with its
        day and, when its signs are not proven, the mark saying so (`""` when
        none was saved).
        Empty, with every column, for an empty database.
    """
    accounts = list_accounts(connection)
    balances = snapshots.latest_balances(connection)

    rows = []
    for account in accounts.to_dict("records"):
        balance = balances.get(account["account_id"])
        account["latest_balance_text"] = (
            snapshots.describe_balance(balance) if balance is not None else ""
        )
        status = get_account_status(connection, int(account["account_id"]))
        account["status_text"] = status.describe()
        account["uploaded_at"] = status.uploaded_at
        rows.append(account)
    return to_frame(rows, _ACCOUNT_STATUS_COLUMNS, {"account_id": "int64"})


_ACCOUNTS_BEHIND_COLUMNS = ["name", "current_through"]


def get_accounts_behind(
    connection: sqlite3.Connection, person: str, last_month: str | None
) -> pd.DataFrame:
    """List the bank accounts whose data stops before the last month used.

    Why it matters: if one card's upload is 3 months behind, those months show
    income without that card's spending, so an average comes out too high with no
    sign on the page. Brokerage accounts are skipped because their rows aren't in
    the average, and so are accounts with no uploaded rows. Accounts have no
    "closed" setting, so a closed card stays listed.

    This reads through `get_account_status`, which the constitution allows to read
    the raw tables for account freshness.

    Args:
        connection: An open connection from `db.connect()`.
        person: `everyone` checks all accounts; a person's id checks the accounts
            that are theirs, alone or together with somebody.
        last_month: The last month used (`YYYY-MM`), or None with no history.

    Returns:
        Columns `name` and `current_through` (ISO date text), in `list_accounts`
        order. Empty, with every column, when nothing is behind.
    """
    rows: list[dict[str, object]] = []
    if last_month is None:
        return to_frame(rows, _ACCOUNTS_BEHIND_COLUMNS, {})

    household = people.read_household(connection)
    for account in list_accounts(connection).to_dict("records"):
        if person != EVERYONE and person not in household.members_of(account["owner"]):
            continue
        account_id = int(account["account_id"])
        if _account_kind(connection, account_id) == INVESTMENT_KIND:
            continue
        current_through = get_account_status(connection, account_id).current_through
        if current_through is None:
            continue

        # `YYYY-MM` text sorts in date order, so `<` compares months correctly.
        through_text = current_through.isoformat()
        if through_text[:7] < last_month:
            rows.append({"name": account["name"], "current_through": through_text})
    return to_frame(rows, _ACCOUNTS_BEHIND_COLUMNS, {})


# --- The Map -----------------------------------------------------------------
#
# `get_map_data` gives the Map page everything in one read: a bubble for each
# place, the notices about rows the bubbles leave out, and (later) the flights.
# Every row gets exactly ONE treatment, so a row can never be in two buckets
# and the bubbles plus the notices always add up to the Dashboard's total.

LEVEL_CITY = map_math.LEVEL_CITY
LEVEL_COUNTRY = map_math.LEVEL_COUNTRY

# The reasons a row is left out of the bubbles, in the order they are checked.
REASON_NO_RATE = "no_rate"
REASON_FLIGHT = "flight"
REASON_OMITTED = "omitted"
REASON_NEVER = "never"
REASON_NO_PLACE = "no_place"
REASON_NET_ONLY = "net_only"
MAP_LEFT_OUT_REASONS = [
    REASON_NO_RATE,
    REASON_FLIGHT,
    REASON_OMITTED,
    REASON_NEVER,
    REASON_NO_PLACE,
    REASON_NET_ONLY,
]

# Two more answers `_map_treatment` can give. A transfer (or a row that is
# neither spending nor income) is not on the Map and not in any notice.
TREATMENT_NOT_ON_MAP = "not_on_map"
TREATMENT_COUNTED = "counted"

# A category's setting on the Map. A category with no stored setting is `always`.
MAP_MODE_ALWAYS = "always"
MAP_MODE_NET_ONLY = "net_only"
MAP_MODE_NEVER = "never"

_MAP_BUBBLE_COLUMNS = [
    "place_id",
    "place_name",
    "latitude",
    "longitude",
    "days",
    "spend_cents",
    "gross_spend_cents",
    "income_cents",
    "net_cents",
    "weekly_average_cents",
]
_MAP_BUBBLE_DTYPES = {
    "place_id": "int64",
    "latitude": "float64",
    "longitude": "float64",
    "days": "int64",
    "spend_cents": "int64",
    "gross_spend_cents": "int64",
    "income_cents": "int64",
    "net_cents": "int64",
    "weekly_average_cents": "Int64",
}
_MAP_LEFT_OUT_COLUMNS = ["reason", "rows", "spending_cents", "income_cents"]
_MAP_LEFT_OUT_DTYPES = {
    "rows": "int64",
    "spending_cents": "int64",
    "income_cents": "int64",
}
MAP_FLIGHT_COLUMNS = [
    "flight_id",
    "origin_code",
    "origin_name",
    "origin_latitude",
    "origin_longitude",
    "destination_code",
    "destination_name",
    "destination_latitude",
    "destination_longitude",
    "kind",
    "depart_date",
    "return_date",
    "travelers",
    "whole_cost_cents",
    "shown_cost_cents",
    "cost_source",
    "rows_left_out",
]
_MAP_FLIGHT_DTYPES = {
    "flight_id": "int64",
    "origin_latitude": "float64",
    "origin_longitude": "float64",
    "destination_latitude": "float64",
    "destination_longitude": "float64",
    "whole_cost_cents": "Int64",
    "shown_cost_cents": "Int64",
    "rows_left_out": "int64",
}


@dataclass(frozen=True)
class MapAirport:
    """Where an airport is, for the ends of the Map's flight lines.

    Attributes:
        name: The airport's name.
        latitude: Degrees north.
        longitude: Degrees east.
    """

    name: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class MapData:
    """Everything the Map page draws, from one read.

    Attributes:
        places_exist: True when at least one place exists, so the page can
            tell "no places yet" from "nothing in this range".
        currency: The reporting currency every amount is in.
        bubbles: One row per place with days or counted rows, largest weekly
            average first. Columns are `_MAP_BUBBLE_COLUMNS`.
        left_out: One row per reason that has rows, in the order of
            `MAP_LEFT_OUT_REASONS`.
        flights: One row per flight shown, oldest departure first. Columns
            are `MAP_FLIGHT_COLUMNS`.
        lines: One `FlightLine` per direction that shows, by day.
        airports: Every airport a line starts or ends at, by its code.
        flight_rows_left_out: Linked rows with no exchange rate behind the prices
            that the lines carry.
        years: The years the Map's menu offers, newest first.
    """

    places_exist: bool
    currency: str
    bubbles: pd.DataFrame
    left_out: pd.DataFrame
    flights: pd.DataFrame
    lines: tuple[FlightLine, ...]
    airports: dict[str, MapAirport]
    flight_rows_left_out: int
    years: tuple[int, ...]


def _read_map_modes(connection: sqlite3.Connection) -> dict[str, str]:
    """Read every category's Map setting once.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        A dict from the category's exact text to its map mode. A category
        missing from the dict is `always`.
    """
    rows = connection.execute(
        "SELECT category, map_mode FROM category_map_settings"
    ).fetchall()
    return {row["category"]: row["map_mode"] for row in rows}


def _read_places_by_id(connection: sqlite3.Connection) -> dict[int, dict]:
    """Read all places with plain SQL.

    Places are not spending or income, so they do not come from the view (see
    the constitution's MONEY AND DATA INTEGRITY rule).

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        A dict from `place_id` to the place's row (as a dict).
    """
    place_rows = connection.execute(
        "SELECT place_id, name, latitude, longitude, parent_id FROM places"
    ).fetchall()
    return {row["place_id"]: dict(row) for row in place_rows}


def get_place_name(connection: sqlite3.Connection, place_id: int) -> str | None:
    """Look up a place's current name.

    Places are not spending or income, so reading the `places` table directly
    fits the constitution (like `_read_places_by_id`).

    Args:
        connection: An open connection from `db.connect()`.
        place_id: The place's id.

    Returns:
        The name, or None when there is no such place (for example it was
        deleted after a bubble was clicked).
    """
    row = connection.execute(
        "SELECT name FROM places WHERE place_id = ?", (place_id,)
    ).fetchone()
    if row is None:
        return None
    return row["name"]


def _read_places_and_stays(
    connection: sqlite3.Connection,
) -> tuple[dict[int, dict], list[tuple[int, map_math.StayPeriod]]]:
    """Read all places and stays with plain SQL.

    Places and stays are not spending or income, so they do not come from
    the view (see the constitution's MONEY AND DATA INTEGRITY rule).

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        A dict from `place_id` to the place's row (as a dict), and a list of
        `(place_id, StayPeriod)` pairs.
    """
    places_by_id = _read_places_by_id(connection)

    stays = []
    stay_rows = connection.execute(
        "SELECT place_id, person, start_date, end_date FROM stays"
    ).fetchall()
    for row in stay_rows:
        end_text = row["end_date"]
        end_date = None if end_text is None else datetime.date.fromisoformat(end_text)
        period = map_math.StayPeriod(
            row["person"], datetime.date.fromisoformat(row["start_date"]), end_date
        )
        stays.append((row["place_id"], period))
    return places_by_id, stays


def _map_treatment(row: dict, modes: dict[str, str]) -> str:
    """Decide the ONE treatment a row gets on the Map.

    The tests run in this order and the first that applies wins, which is
    what lets the bubbles and notices reconcile with the Dashboard. The
    first two tests are here; the rest are in `_place_treatment`.

    Args:
        row: A converted row dict (from `_converted_rows`).
        modes: Category to map mode, from `_read_map_modes`.

    Returns:
        `TREATMENT_NOT_ON_MAP`, one of `MAP_LEFT_OUT_REASONS`, or
        `TREATMENT_COUNTED`.
    """
    # The Dashboard leaves out transfers and zero-amount rows, so the Map does too.
    if not (counts_as_spending(row) or counts_as_income(row)):
        return TREATMENT_NOT_ON_MAP
    if row["reporting_amount_cents"] is None:
        return REASON_NO_RATE
    return _place_treatment(row, modes)


def _place_treatment(row: dict, modes: dict[str, str]) -> str:
    """Decide what the Map does with a row once it is known to be on the Map.

    These are the tests `_map_treatment` runs after its "on the Map?" and "has
    a rate?" checks, in the same order. It skips those two checks ON PURPOSE:
    a clicked bubble lists a row that has no exchange rate (so you can see it
    and fix it), as long as the row would otherwise have been counted there.

    Args:
        row: A converted row dict that is spending or income.
        modes: Category to map mode, from `_read_map_modes`.

    Returns:
        One of `REASON_FLIGHT`, `REASON_OMITTED`, `REASON_NEVER`,
        `REASON_NO_PLACE`, `REASON_NET_ONLY` or `TREATMENT_COUNTED`.
    """
    if row["flight_id"] is not None:
        return REASON_FLIGHT
    if row["omit_from_map"] == 1:
        return REASON_OMITTED

    mode = modes.get(row["category"], MAP_MODE_ALWAYS)
    if mode == MAP_MODE_NEVER:
        return REASON_NEVER
    if row["place_id"] is None:
        return REASON_NO_PLACE
    if mode == MAP_MODE_NET_ONLY:
        return REASON_NET_ONLY
    return TREATMENT_COUNTED


def _map_group_id(place: dict, level: str) -> int:
    """Find which bubble a place belongs to at the chosen level.

    Args:
        place: The place's row dict.
        level: `LEVEL_CITY` or `LEVEL_COUNTRY`.

    Returns:
        The place's own id at city level. At country level, its parent's id,
        or its own id when it has no parent (it is its own group).
    """
    if level == LEVEL_COUNTRY and place["parent_id"] is not None:
        return place["parent_id"]
    return place["place_id"]


def _new_bubble_totals() -> dict[str, int]:
    """Start a bubble's running totals at zero."""
    return {"spend": 0, "gross": 0, "income": 0}


def _counts_in_bubble(row: dict, treatment: str, kind: str) -> bool:
    """Say whether a row adds to a bubble's figure in one of the Map's views.

    This is the ONE test both the bubble's totals and a clicked bubble's list
    use, so the two can never disagree.

    Args:
        row: A converted row dict.
        treatment: The row's answer from `_place_treatment` (or
            `_map_treatment`).
        kind: `TARGET_SPENDING` for the "Avg Spend / Week" view (counted
            spending only) or `TARGET_NET` for the "with Income" view (counted
            and net-only rows, spending and income).

    Returns:
        True if the row is part of the bubble's figure in that view.
    """
    if kind == TARGET_SPENDING:
        return treatment == TREATMENT_COUNTED and counts_as_spending(row)
    if kind == TARGET_NET:
        return treatment in (TREATMENT_COUNTED, REASON_NET_ONLY)
    return False


def _matches_place(
    row: dict, target: ChartTarget, modes: dict[str, str], places_by_id: dict[int, dict]
) -> bool:
    """Say whether a converted row is one a clicked Map bubble counts.

    It asks the Map's own questions in the Map's own order: is the row
    spending or income, what does the Map do with it (`_place_treatment`),
    does that reach this bubble's view (`_counts_in_bubble`), and does its
    place group into this bubble at this level (`_map_group_id`). Because the
    bubbles use the same functions, a list can never disagree with its bubble.

    `_place_treatment` is used, not `_map_treatment`, on purpose: a row with no
    exchange rate that would otherwise be counted is still LISTED (so you can
    see and fix it), and the total skips it through `rows_left_out`.

    Args:
        row: A converted row dict.
        target: A target that names a place (`place_id` and `level`).
        modes: Category to map mode, from `_read_map_modes`.
        places_by_id: All places by id.

    Returns:
        True if the row belongs in the clicked bubble's list.
    """
    if not (counts_as_spending(row) or counts_as_income(row)):
        return False
    treatment = _place_treatment(row, modes)
    if not _counts_in_bubble(row, treatment, target.kind):
        return False

    # A row that reaches a bubble always has a place (`no_place` is left out).
    place = places_by_id[row["place_id"]]
    return _map_group_id(place, target.level) == target.place_id


def _add_row_to_bubble(totals: dict[str, int], row: dict, treatment: str) -> None:
    """Add one counted or net-only row into a bubble's totals.

    Args:
        totals: The bubble's running totals (changed in place).
        row: A converted row dict.
        treatment: `TREATMENT_COUNTED` or `REASON_NET_ONLY`.
    """
    cents = row["reporting_amount_cents"]
    if not counts_as_spending(row):
        totals["income"] += cents
        return

    # Spending is stored as money out (negative), so flip it. Net-only rows
    # are in the gross figure but never in `spend` (`_counts_in_bubble` says
    # which rows are in `spend`).
    totals["gross"] += -cents
    if _counts_in_bubble(row, treatment, TARGET_SPENDING):
        totals["spend"] += -cents


def _bubble_rows(
    rows_with_treatments: list[tuple[dict, str]],
    places_by_id: dict[int, dict],
    stays: list[tuple[int, map_math.StayPeriod]],
    filters: Filters,
    level: str,
    today: datetime.date,
    household: people.Household,
) -> list[dict]:
    """Add rows and days up by bubble.

    Args:
        rows_with_treatments: Each row with its treatment.
        places_by_id: All places by id.
        stays: All stays as `(place_id, StayPeriod)`.
        filters: Dates and person (they decide which days count).
        level: `LEVEL_CITY` or `LEVEL_COUNTRY`.
        today: Today's date, for open stays.
        household: Says whose stay counts for the chosen person.

    Returns:
        One dict per bubble, with the columns of `_MAP_BUBBLE_COLUMNS`,
        largest weekly average first (a missing average last).
    """
    # Money first: only counted and net-only rows reach a bubble. Only counted
    # spending (or a stay) puts a place on the Map; the others just join it.
    totals_by_group: dict[int, dict[str, int]] = {}
    groups_with_spending: set[int] = set()
    for row, treatment in rows_with_treatments:
        if not _counts_in_bubble(row, treatment, TARGET_NET):
            continue
        place = places_by_id[row["place_id"]]
        group_id = _map_group_id(place, level)
        totals = totals_by_group.setdefault(group_id, _new_bubble_totals())
        _add_row_to_bubble(totals, row, treatment)
        if _counts_in_bubble(row, treatment, TARGET_SPENDING):
            groups_with_spending.add(group_id)

    # Then days: gather each group's stays so a shared date is counted once.
    stays_by_group: dict[int, list[map_math.StayPeriod]] = {}
    for place_id, period in stays:
        group_id = _map_group_id(places_by_id[place_id], level)
        stays_by_group.setdefault(group_id, []).append(period)

    bubbles = []
    for group_id in sorted(groups_with_spending | set(stays_by_group)):
        dates = map_math.days_at_place(
            stays_by_group.get(group_id, []),
            filters.start_date,
            filters.end_date,
            filters.person,
            today,
            household,
        )

        # A place the chosen person never visited, with no spending, has no bubble.
        if not dates and group_id not in groups_with_spending:
            continue
        totals = totals_by_group.get(group_id, _new_bubble_totals())
        bubbles.append(_bubble_row(places_by_id[group_id], totals, len(dates)))

    bubbles.sort(key=_bubble_sort_key)
    return bubbles


def _bubble_row(place: dict, totals: dict[str, int], days: int) -> dict:
    """Build one bubble's row from its totals.

    Args:
        place: The place the bubble sits on.
        totals: Its `spend`, `gross`, and `income` cents.
        days: The number of days counted there.

    Returns:
        A dict with the columns of `_MAP_BUBBLE_COLUMNS`.
    """
    return {
        "place_id": place["place_id"],
        "place_name": place["name"],
        "latitude": place["latitude"],
        "longitude": place["longitude"],
        "days": days,
        "spend_cents": totals["spend"],
        "gross_spend_cents": totals["gross"],
        "income_cents": totals["income"],
        "net_cents": totals["gross"] - totals["income"],
        "weekly_average_cents": map_math.weekly_average_cents(totals["spend"], days),
    }


def _bubble_sort_key(bubble_row: dict) -> tuple[bool, int, str]:
    """Order bubbles: largest weekly average first, missing averages last."""
    weekly = bubble_row["weekly_average_cents"]
    if weekly is None:
        return (True, 0, bubble_row["place_name"])
    return (False, -weekly, bubble_row["place_name"])


def _left_out_rows(rows_with_treatments: list[tuple[dict, str]]) -> list[dict]:
    """Add up the notices: one line per reason that has rows.

    Args:
        rows_with_treatments: Each row with its treatment.

    Returns:
        Dicts with `reason`, `rows`, `spending_cents`, `income_cents`, in the
        order of `MAP_LEFT_OUT_REASONS`. A `no_rate` line has zero amounts,
        because those rows have no converted amount.
    """
    lines = {}
    for reason in MAP_LEFT_OUT_REASONS:
        lines[reason] = {
            "reason": reason,
            "rows": 0,
            "spending_cents": 0,
            "income_cents": 0,
        }

    for row, treatment in rows_with_treatments:
        if treatment not in lines:
            continue
        line = lines[treatment]
        line["rows"] += 1
        cents = row["reporting_amount_cents"]
        if cents is None:
            continue
        if counts_as_spending(row):
            line["spending_cents"] += -cents
        else:
            line["income_cents"] += cents

    return [lines[reason] for reason in MAP_LEFT_OUT_REASONS if lines[reason]["rows"]]


# --- Flights on the Map ------------------------------------------------------
#
# A flight's cost is never stored. It is worked out here from the rows linked
# to it, reading ALL dates and BOTH people: tickets are often bought in a
# different year, or on the other person's card, than the flight itself.

# Which cost a flight shows: from its linked rows, from a typed-in manual
# cost, or none at all.
COST_SOURCE_ROWS = "rows"
COST_SOURCE_MANUAL = "manual"
COST_SOURCE_NONE = "none"

_FLIGHT_ROWS_SQL = (
    _SELECT_TRANSACTION_COLUMNS
    + " FROM v_effective_transactions WHERE flight_id IS NOT NULL"
)
_FLIGHT_ROWS_ONE_SQL = _FLIGHT_ROWS_SQL + " AND flight_id = ?"

_FLIGHTS_SQL = (
    "SELECT f.flight_id, f.origin_code, origin.name AS origin_name,"
    " origin.latitude AS origin_latitude, origin.longitude AS origin_longitude,"
    " f.destination_code, destination.name AS destination_name,"
    " destination.latitude AS destination_latitude,"
    " destination.longitude AS destination_longitude,"
    " f.kind, f.depart_date, f.return_date, f.travelers,"
    " f.manual_cost_cents, f.manual_cost_currency"
    " FROM flights AS f"
    " JOIN airports AS origin ON origin.code = f.origin_code"
    " JOIN airports AS destination ON destination.code = f.destination_code"
    " ORDER BY f.depart_date, f.flight_id"
)


def _read_flight_rows(
    connection: sqlite3.Connection, currency: str, flight_id: int | None = None
) -> list[dict]:
    """Read the rows linked to flights, converted to the reporting currency.

    Dates and people are deliberately NOT filtered (see the note above). A
    piece's converted share needs ALL its siblings, including ones that are
    not on a flight, so every piece of those receipts is read too.

    Args:
        connection: An open connection from `db.connect()`.
        currency: The reporting currency.
        flight_id: One flight, or None for every flight.

    Returns:
        Row dicts with the view's columns plus the two reporting columns.
    """
    if flight_id is None:
        sql_rows = connection.execute(_FLIGHT_ROWS_SQL).fetchall()
    else:
        sql_rows = connection.execute(_FLIGHT_ROWS_ONE_SQL, (flight_id,)).fetchall()
    rows = [dict(row) for row in sql_rows]

    # Gather every piece of each receipt that has a linked piece.
    pieces = _pieces_of_receipts(connection, rows)
    return _add_reporting(connection, rows, pieces, currency)


def get_flight_rows(
    connection: sqlite3.Connection, currency: str, flight_id: int | None = None
) -> pd.DataFrame:
    """List the rows linked to flights, from all dates and everyone.

    Args:
        connection: An open connection from `db.connect()`.
        currency: The reporting currency.
        flight_id: One flight, or None for every flight.

    Returns:
        A frame with the `TRANSACTION_COLUMNS`, oldest first; the reporting
        amount is missing for a row with no exchange rate.
    """
    rows = _read_flight_rows(connection, currency, flight_id)
    rows.sort(key=lambda row: (row["txn_date"], row["transaction_id"]))
    return _transaction_frame(connection, rows)


def _cost_from_rows(flight_rows: list[dict]) -> tuple[int | None, int, bool]:
    """Add up the converted rows linked to one flight.

    A ticket is money out (negative), so the cost is the sum flipped. A linked
    refund (money in) lowers it. A row that has since become a transfer is
    left out.

    Args:
        flight_rows: The converted rows linked to ONE flight.

    Returns:
        `(cost_cents, rows_left_out, has_rows)`. `cost_cents` is None when
        every row lacks a rate. `rows_left_out` counts rows with no rate.
    """
    total_cents = 0
    rated_rows = 0
    rows_left_out = 0
    has_rows = False
    for row in flight_rows:
        if row["category"] == TRANSFER_CATEGORY:
            continue
        has_rows = True
        if row["reporting_amount_cents"] is None:
            rows_left_out += 1
            continue
        total_cents += -row["reporting_amount_cents"]
        rated_rows += 1
    cost_cents = total_cents if rated_rows > 0 else None
    return cost_cents, rows_left_out, has_rows


def _flight_cost(
    connection: sqlite3.Connection,
    flight: dict,
    flight_rows: list[dict],
    currency: str,
) -> tuple[int | None, str, int]:
    """Work out one flight's whole cost and where it came from.

    Linked rows win over a manual cost, so nothing is counted twice.

    Args:
        connection: An open connection from `db.connect()`.
        flight: The flight's row dict (with its manual cost fields).
        flight_rows: The converted rows linked to this flight.
        currency: The reporting currency.

    Returns:
        `(whole_cost_cents, cost_source, rows_left_out)`.
    """
    cost_cents, rows_left_out, has_rows = _cost_from_rows(flight_rows)
    if has_rows:
        return cost_cents, COST_SOURCE_ROWS, rows_left_out
    if flight["manual_cost_cents"] is None:
        return None, COST_SOURCE_NONE, 0

    # The manual cost is converted on the departure date. No rate means the
    # flight is drawn with no amount, and the notice counts it.
    converted = fx.convert_on_date(
        connection,
        flight["manual_cost_cents"],
        flight["manual_cost_currency"],
        datetime.date.fromisoformat(flight["depart_date"]),
        currency,
    )
    return converted, COST_SOURCE_MANUAL, 1 if converted is None else 0


def _flight_line(
    connection: sqlite3.Connection,
    flight: dict,
    flight_rows: list[dict],
    currency: str,
    person: str,
    household: people.Household,
) -> dict:
    """Build one row of the flights frame.

    Args:
        connection: An open connection from `db.connect()`.
        flight: The flight's row dict from `_FLIGHTS_SQL`.
        flight_rows: The converted rows linked to this flight.
        currency: The reporting currency.
        person: `EVERYONE` or a person's id; it decides the share shown.
        household: Who is in which set.

    Returns:
        A dict with the columns of `MAP_FLIGHT_COLUMNS`.
    """
    whole_cost, cost_source, rows_left_out = _flight_cost(
        connection, flight, flight_rows, currency
    )
    line = {name: flight.get(name) for name in MAP_FLIGHT_COLUMNS}
    line["whole_cost_cents"] = whole_cost
    line["shown_cost_cents"] = map_math.person_share_cents(
        whole_cost, flight["travelers"], person, household
    )
    line["cost_source"] = cost_source
    line["rows_left_out"] = rows_left_out
    return line


def _flight_lines(
    connection: sqlite3.Connection,
    currency: str,
    person: str,
    keep: Callable[[dict], bool],
) -> list[dict]:
    """Build the flights frame's rows for the flights `keep` accepts.

    Args:
        connection: An open connection from `db.connect()`.
        currency: The reporting currency.
        person: `EVERYONE` or a person's id.
        keep: Says whether a flight (as a dict) should be included.

    Returns:
        Row dicts, oldest departure first.
    """
    rows_by_flight: dict[int, list[dict]] = {}
    for row in _read_flight_rows(connection, currency):
        rows_by_flight.setdefault(row["flight_id"], []).append(row)

    household = people.read_household(connection)
    lines = []
    for sql_row in connection.execute(_FLIGHTS_SQL).fetchall():
        flight = dict(sql_row)
        if not keep(flight):
            continue
        linked = rows_by_flight.get(flight["flight_id"], [])
        lines.append(
            _flight_line(connection, flight, linked, currency, person, household)
        )
    return lines


def _flight_is_in_view(
    flight: dict, filters: Filters, household: people.Household
) -> bool:
    """Say whether the Map shows a flight for the current filters.

    Only the DEPARTURE date decides (a round trip is shown once, with its
    whole price), and a flight the chosen person was not on is hidden.

    Args:
        flight: The flight's row dict.
        filters: Dates and person.
        household: Who is in which set.

    Returns:
        True when the flight is drawn.
    """
    departs = datetime.date.fromisoformat(flight["depart_date"])
    if not filters.start_date <= departs <= filters.end_date:
        return False
    return _flight_is_for(flight, filters.person, household)


def _flight_is_for(flight: dict, person: str, household: people.Household) -> bool:
    """Say whether the chosen person was on the flight (everyone always is)."""
    if person == EVERYONE:
        return True
    return person in household.members_of(flight["travelers"])


def get_all_flights(connection: sqlite3.Connection, currency: str) -> pd.DataFrame:
    """List every flight with its worked-out cost, for the Locations page.

    Dates and person are ignored, so the page always lists everything.

    Args:
        connection: An open connection from `db.connect()`.
        currency: The reporting currency.

    Returns:
        A frame with the `MAP_FLIGHT_COLUMNS`, oldest departure first. The
        shown cost equals the whole cost.
    """
    lines = _flight_lines(connection, currency, EVERYONE, lambda flight: True)
    return to_frame(lines, MAP_FLIGHT_COLUMNS, _MAP_FLIGHT_DTYPES)


def get_map_data(
    connection: sqlite3.Connection,
    filters: Filters,
    level: str = LEVEL_CITY,
    today: datetime.date | None = None,
    read_rows: RowReader = read_converted_rows,
) -> MapData:
    """Work out the Map's bubbles and notices for the current filters.

    Reads the converted rows once, gives each row one treatment, then adds
    rows and days up by place (or by country). Every figure is a sum of
    whole cents, so city totals add up exactly to the country total.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates, person, and reporting currency.
        level: `LEVEL_CITY` or `LEVEL_COUNTRY`.
        today: Today's date, used for open stays. None means the real date;
            tests pass a fixed one.
        read_rows: How to get the rows; the usual way reads them now.

    Returns:
        A `MapData`. Every frame keeps its columns even when empty.
    """
    if today is None:
        today = datetime.date.today()

    household = people.read_household(connection)
    places_by_id, stays = _read_places_and_stays(connection)
    modes = _read_map_modes(connection)

    rows_with_treatments = []
    for row in read_rows(connection, filters):
        rows_with_treatments.append((row, _map_treatment(row, modes)))

    bubbles = _bubble_rows(
        rows_with_treatments, places_by_id, stays, filters, level, today, household
    )
    left_out = _left_out_rows(rows_with_treatments)

    # Every flight of the chosen person, read once. The table holds those leaving in
    # the dates; the lines also show what is still to come.
    all_flights = _flight_lines(
        connection,
        filters.currency,
        filters.person,
        lambda flight: _flight_is_for(flight, filters.person, household),
    )
    in_dates = [f for f in all_flights if _flight_is_in_view(f, filters, household)]
    lines = map_flights.lines_to_draw(
        all_flights, filters.start_date, filters.end_date, today
    )
    return MapData(
        places_exist=len(places_by_id) > 0,
        currency=filters.currency,
        bubbles=to_frame(bubbles, _MAP_BUBBLE_COLUMNS, _MAP_BUBBLE_DTYPES),
        left_out=to_frame(left_out, _MAP_LEFT_OUT_COLUMNS, _MAP_LEFT_OUT_DTYPES),
        flights=to_frame(in_dates, MAP_FLIGHT_COLUMNS, _MAP_FLIGHT_DTYPES),
        lines=tuple(lines),
        airports=_airports_of(all_flights, lines),
        flight_rows_left_out=_rows_missing_from_prices(all_flights, lines),
        years=tuple(get_map_years(connection, today)),
    )


def _airports_of(
    all_flights: list[dict], lines: list[map_flights.FlightLine]
) -> dict[str, MapAirport]:
    """Gather the airports the drawn lines start or end at.

    Args:
        all_flights: Flight rows with both airports' names and positions.
        lines: The lines that are drawn.

    Returns:
        A dict from airport code to where it is.
    """
    drawn = {line.flight_id for line in lines}
    airports = {}
    for flight in all_flights:
        if flight["flight_id"] not in drawn:
            continue
        for end in ("origin", "destination"):
            airports[flight[f"{end}_code"]] = MapAirport(
                flight[f"{end}_name"],
                flight[f"{end}_latitude"],
                flight[f"{end}_longitude"],
            )
    return airports


def _rows_missing_from_prices(
    all_flights: list[dict], lines: list[map_flights.FlightLine]
) -> int:
    """Count the linked rows without a rate behind the prices that are shown.

    A flight's price is on the card of each of its lines, the return's too. So a
    flight with any line drawn counts, once.
    """
    priced = {line.flight_id for line in lines}
    return sum(f["rows_left_out"] for f in all_flights if f["flight_id"] in priced)


def get_map_years(connection: sqlite3.Connection, today: datetime.date) -> list[int]:
    """List the years the Map's menu offers.

    Args:
        connection: An open connection from `db.connect()`.
        today: Today's date.

    Returns:
        Every year from the earliest stay, flight or row with a place through this
        year, newest first and without gaps. Only this year when there is nothing
        earlier.
    """
    row = connection.execute(
        "SELECT MIN(day) AS first_day FROM ("
        " SELECT MIN(start_date) AS day FROM stays"
        " UNION ALL SELECT MIN(depart_date) FROM flights"
        " UNION ALL SELECT MIN(txn_date) FROM v_effective_transactions"
        " WHERE place_id IS NOT NULL)"
    ).fetchone()
    first_year = today.year
    if row["first_day"] is not None:
        first_year = min(int(row["first_day"][:4]), today.year)
    return list(range(today.year, first_year - 1, -1))


_MAP_CATEGORY_COLUMNS = ["category", "map_mode"]
_MAP_CATEGORY_DTYPES: dict[str, str] = {}


def list_map_categories(connection: sqlite3.Connection) -> pd.DataFrame:
    """List the categories in use, with how the Map treats each one.

    A category counts as in use when some effective row has it. `transfer` is
    left out because the Map never counts transfers, and `uncategorized` is
    included because those rows can be set to `never` too. A setting stays
    saved when its category falls out of use; it just is not listed.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        A table with `category` and `map_mode` (`always`, `net_only`, or
        `never`; `always` when nothing was saved), sorted by category.
    """
    rows = connection.execute(
        "SELECT DISTINCT category FROM v_effective_transactions"
        " WHERE category <> ? ORDER BY category",
        (TRANSFER_CATEGORY,),
    ).fetchall()
    modes = _read_map_modes(connection)
    listed = [
        {
            "category": row["category"],
            "map_mode": modes.get(row["category"], MAP_MODE_ALWAYS),
        }
        for row in rows
    ]
    return to_frame(listed, _MAP_CATEGORY_COLUMNS, _MAP_CATEGORY_DTYPES)


# --- Balance history -----------------------------------------------------------
#
# What each account held on past days, for the Accounts page now and the Overview
# and Investments charts later. The math is in
# `finance/balance_history.py`; these readers only gather its inputs:
#
# * saved balances from `balance_snapshots` and typed values from `past_values`
#   (both the app's own tables, never spending or income);
# * for bank accounts, each day's sum of `v_effective_transactions`, so a
#   hidden possible duplicate is not counted and a broken-up receipt counts
#   once (its pieces add up to the whole). In an account that has bank rows,
#   cash entries typed by hand are left out (see `_DAILY_ROWS_SQL`);
# * for brokerage accounts, the "Money in or out" rows of `investment_activity`,
#   which the constitution allows to be read directly.
#
# Nothing is stored: the history is worked out on every read.

# Every saved balance, in the order they were fetched, so that for two on one
# day the later fetch comes last (and wins). One in another currency than its
# account's is left out in Python, and counted.
_SAVED_BALANCES_SQL = (
    "SELECT s.snapshot_id, s.account_id, s.as_of_date, s.fetched_at, s.service,"
    " s.balance_cents, s.currency, s.signs_proven,"
    " a.currency AS account_currency, a.account_type, a.export_format"
    " FROM balance_snapshots AS s"
    " JOIN accounts AS a ON a.account_id = s.account_id"
    " ORDER BY s.account_id, s.as_of_date, s.fetched_at, s.snapshot_id"
)

# What `sign_history` needs to know about the accounts' links and their past refusals.
_LINKS_NOW_SQL = "SELECT account_id, service, linked_at, sign_status FROM account_links"
_REFUSALS_SQL = "SELECT account_id, recorded_at FROM sync_run_accounts WHERE reason = ?"

# Every typed value (its currency is the account's; `past_values.py` checks).
_TYPED_VALUES_SQL = (
    "SELECT p.account_id, p.value_date, p.value_cents, p.currency"
    " FROM past_values AS p"
    " JOIN accounts AS a ON a.account_id = p.account_id"
    " WHERE p.currency = a.currency"
    " ORDER BY p.account_id, p.value_date"
)

# Each bank account's transactions summed by day, in one pass over the view.
# `SUM(condition)` counts the rows where the condition is true (true is 1).
#
# The rows are summed in two piles: bank rows (`source = 'bank'`, from a CSV
# file or a bank sync) and rows typed by hand (`source = 'manual'`, such as a
# cash entry). The user decided (2026-12-22): in an account that has bank rows, the
# rows typed by hand are left out of its balances, because that money never went
# through the bank. In an account with only rows typed by hand ("Manual entries
# only"), they are its whole history and count. `bank_rows_any_currency` lets
# Python tell the two kinds of account apart.
#
# A row in another currency than its account's is left out of both piles and
# counted instead: it cannot be added to a balance in the account's currency.
_DAILY_ROWS_SQL = (
    "SELECT v.account_id, v.txn_date,"
    " SUM(CASE WHEN v.currency = a.currency AND v.source = 'bank'"
    "   THEN v.amount_cents ELSE 0 END) AS bank_cents,"
    " SUM(v.currency = a.currency AND v.source = 'bank') AS bank_rows,"
    " SUM(CASE WHEN v.currency = a.currency AND v.source = 'manual'"
    "   THEN v.amount_cents ELSE 0 END) AS hand_cents,"
    " SUM(v.currency = a.currency AND v.source = 'manual') AS hand_rows,"
    " SUM(v.source = 'bank') AS bank_rows_any_currency,"
    " SUM(v.currency <> a.currency) AS rows_left_out"
    " FROM v_effective_transactions AS v"
    " JOIN accounts AS a ON a.account_id = v.account_id"
    " WHERE a.account_type IS NOT NULL"
    " GROUP BY v.account_id, v.txn_date"
)

# Every brokerage row. Which of them is money moved in or out is decided in
# Python by `investments.action_group`, the same rule the Investments page uses.
_BROKERAGE_ROWS_SQL = (
    "SELECT i.account_id, i.activity_date, i.action, i.symbol,"
    " i.quantity_ten_thousandths, i.amount_cents, i.currency,"
    " a.currency AS account_currency"
    " FROM investment_activity AS i"
    " JOIN accounts AS a ON a.account_id = i.account_id"
    " WHERE a.account_type IS NULL"
    " ORDER BY i.account_id, i.activity_date, i.activity_id"
)

_HISTORY_ACCOUNTS_SQL = "SELECT account_id, currency, account_type FROM accounts"


@dataclass(frozen=True)
class HistoryReading:
    """Everything read for the balance history, in one go.

    Attributes:
        histories: Account id -> its history. An account with no saved or
            typed value is not in it (it has no history).
        left_out: Account id -> rows that could not be used: a bank row or a
            saved balance in another currency than its account's, or a
            brokerage "Money in or out" row with no amount or in another
            currency. Accounts with none are not in it.
        cash_left_out: Account id -> rows typed by hand (cash entries) left
            out of the balances because the account also has bank rows.
            Accounts with none are not in it.
    """

    histories: dict[int, balance_history.AccountHistory]
    left_out: dict[int, int]
    cash_left_out: dict[int, int]


def _proven_balances(
    connection: sqlite3.Connection, saved_rows: list[sqlite3.Row]
) -> set[int]:
    """Find the saved balances that need no star (rule: `finance/sign_history.py`).

    Args:
        connection: An open connection from `db.connect()`.
        saved_rows: The rows of `_SAVED_BALANCES_SQL`.

    Returns:
        The `snapshot_id` of each balance that counts as proven.
    """
    balances = [
        sign_history.SavedBalance(
            snapshot_id=row["snapshot_id"],
            account_id=row["account_id"],
            account_type=row["account_type"],
            is_brokerage=links.is_brokerage_format(row["export_format"]),
            service=row["service"],
            fetched_at=row["fetched_at"],
            balance_cents=row["balance_cents"],
            signs_proven=bool(row["signs_proven"]),
        )
        for row in saved_rows
    ]
    links_now = {
        row["account_id"]: sign_history.LinkNow(
            row["service"], row["linked_at"], row["sign_status"] == links.SIGN_REFUSED
        )
        for row in connection.execute(_LINKS_NOW_SQL)
    }
    refusals: dict[int, list[str]] = {}
    for row in connection.execute(_REFUSALS_SQL, (reasons.REASON_SIGN_MISMATCH,)):
        refusals.setdefault(row["account_id"], []).append(row["recorded_at"])
    return sign_history.proven_balances(balances, links_now, refusals)


def _known_values_by_account(
    connection: sqlite3.Connection, left_out: dict[int, int]
) -> dict[int, list[balance_history.KnownValue]]:
    """Read every saved balance and typed value, one known value per day.

    Args:
        connection: An open connection from `db.connect()`.
        left_out: Filled in: account id -> saved balances in another currency.

    Returns:
        Account id -> its known values, oldest first (a saved balance beats a
        typed value on the same day).
    """
    saved: dict[int, list[balance_history.KnownValue]] = {}
    saved_rows = connection.execute(_SAVED_BALANCES_SQL).fetchall()
    proven = _proven_balances(connection, saved_rows)
    for row in saved_rows:
        account_id = row["account_id"]
        if row["currency"] != row["account_currency"]:
            left_out[account_id] = left_out.get(account_id, 0) + 1
            continue
        saved.setdefault(account_id, []).append(
            balance_history.KnownValue(
                day=datetime.date.fromisoformat(row["as_of_date"]),
                balance_cents=row["balance_cents"],
                currency=row["currency"],
                how=balance_history.HOW_SAVED,
                signs_proven=row["snapshot_id"] in proven,
            )
        )

    typed: dict[int, list[balance_history.KnownValue]] = {}
    for row in connection.execute(_TYPED_VALUES_SQL):
        typed.setdefault(row["account_id"], []).append(
            balance_history.KnownValue(
                day=datetime.date.fromisoformat(row["value_date"]),
                balance_cents=row["value_cents"],
                currency=row["currency"],
                how=balance_history.HOW_TYPED,
                signs_proven=True,
            )
        )

    known = {}
    for account_id in saved.keys() | typed.keys():
        known[account_id] = balance_history.pick_known_values(
            saved.get(account_id, []), typed.get(account_id, [])
        )
    return known


def _bank_changes(
    connection: sqlite3.Connection,
    left_out: dict[int, int],
    cash_left_out: dict[int, int],
) -> dict[int, dict[datetime.date, int]]:
    """Read each bank account's transactions, summed by day, from the view.

    In an account with at least one bank row (from a CSV or a sync), only bank
    rows count; its rows typed by hand are left out and counted. In an account
    with no bank row at all, the rows typed by hand are its history.

    Args:
        connection: An open connection from `db.connect()`.
        left_out: Filled in: account id -> rows in another currency.
        cash_left_out: Filled in: account id -> rows typed by hand that were
            left out because the account has bank rows.

    Returns:
        Account id -> {day: cents}. A day with no counted row is not listed,
        so the history starts on the oldest row that counts.
    """
    day_rows = connection.execute(_DAILY_ROWS_SQL).fetchall()

    # First, which accounts have a bank row at all (in any currency).
    has_bank_rows = set()
    for row in day_rows:
        if row["bank_rows_any_currency"]:
            has_bank_rows.add(row["account_id"])

    changes: dict[int, dict[datetime.date, int]] = {}
    for row in day_rows:
        account_id = row["account_id"]
        if row["rows_left_out"]:
            left_out[account_id] = left_out.get(account_id, 0) + row["rows_left_out"]

        # Which pile counts depends on the kind of account (see the SQL above).
        if account_id in has_bank_rows:
            day_cents, rows_counted = row["bank_cents"], row["bank_rows"]
            if row["hand_rows"]:
                cash_left_out[account_id] = (
                    cash_left_out.get(account_id, 0) + row["hand_rows"]
                )
        else:
            day_cents = row["bank_cents"] + row["hand_cents"]
            rows_counted = row["bank_rows"] + row["hand_rows"]

        if rows_counted:
            day = datetime.date.fromisoformat(row["txn_date"])
            changes.setdefault(account_id, {})[day] = day_cents
    return changes


def _brokerage_changes(
    connection: sqlite3.Connection, left_out: dict[int, int]
) -> dict[int, dict[datetime.date, int]]:
    """Read each brokerage account's money moved in or out, summed by day.

    A Buy, a Sell, a dividend or shares moved in without cash are not money
    moved: they change what the account holds, not how much was put in, so
    they count as market movement.

    Args:
        connection: An open connection from `db.connect()`.
        left_out: Filled in: account id -> money rows with no amount or in
            another currency.

    Returns:
        Account id -> {day: cents moved in (positive) or out (negative)}.
    """
    changes: dict[int, dict[datetime.date, int]] = {}
    for row in connection.execute(_BROKERAGE_ROWS_SQL):
        group = investments.action_group(
            row["action"],
            row["symbol"],
            row["quantity_ten_thousandths"],
            row["amount_cents"],
        )
        if group != investments.GROUP_MONEY:
            continue

        account_id = row["account_id"]
        usable = (
            row["amount_cents"] is not None
            and row["currency"] == row["account_currency"]
        )
        if not usable:
            left_out[account_id] = left_out.get(account_id, 0) + 1
            continue

        day = datetime.date.fromisoformat(row["activity_date"])
        days = changes.setdefault(account_id, {})
        days[day] = days.get(day, 0) + row["amount_cents"]
    return changes


def read_balance_history(connection: sqlite3.Connection) -> HistoryReading:
    """Read every account's balance history, and what had to be left out.

    Args:
        connection: An open connection (read-only is enough).

    Returns:
        The histories, the counts of rows left out, and of cash entries left
        out of accounts that have bank rows.
    """
    left_out: dict[int, int] = {}
    cash_left_out: dict[int, int] = {}
    known = _known_values_by_account(connection, left_out)
    bank_changes = _bank_changes(connection, left_out, cash_left_out)
    brokerage_changes = _brokerage_changes(connection, left_out)

    histories = {}
    for row in connection.execute(_HISTORY_ACCOUNTS_SQL):
        account_id = row["account_id"]
        is_brokerage = row["account_type"] is None
        changes = brokerage_changes if is_brokerage else bank_changes
        history = balance_history.make_history(
            account_id,
            row["currency"],
            is_brokerage,
            known.get(account_id, []),
            changes.get(account_id, {}),
        )
        if history is not None:
            histories[account_id] = history
    return HistoryReading(
        histories=histories, left_out=left_out, cash_left_out=cash_left_out
    )


def get_account_histories(
    connection: sqlite3.Connection,
) -> dict[int, balance_history.AccountHistory]:
    """Read every account's balance history.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Account id -> history. Accounts with no saved or typed value are
        left out.
    """
    return read_balance_history(connection).histories


def get_balances_on(
    connection: sqlite3.Connection, days: list[datetime.date]
) -> list[balance_history.DailyBalance]:
    """Give every account's balance on each of the given days, for Overview.

    Each balance keeps its own account's currency; converting is the chart's
    job. A balance whose `signs_proven` is False must be shown with "sign not
    proven", and so must any total that adds it up.

    Args:
        connection: An open connection from `db.connect()`.
        days: The days wanted, such as the last day of each month.

    Returns:
        One balance per account and day that has one, by account then in the
        order of `days`. A day outside an account's history is simply missing.
    """
    balances = []
    for history in get_account_histories(connection).values():
        for day in days:
            found = balance_history.balance_on(history, day)
            if found is not None:
                balances.append(found)
    return balances


def get_brokerage_stretches(
    connection: sqlite3.Connection, account_id: int
) -> list[balance_history.Stretch]:
    """Give a brokerage account's stretches between known values, for Investments.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The brokerage account.

    Returns:
        Its stretches, oldest first: each with money moved and market
        movement. Empty for a bank account or one with fewer than two known
        values.
    """
    history = get_account_histories(connection).get(account_id)
    if history is None or not history.is_brokerage:
        return []
    return balance_history.brokerage_stretches(history)


def month_end_balances(
    history: balance_history.AccountHistory,
) -> list[balance_history.DailyBalance]:
    """Work out one history's month-end balances, newest first.

    Args:
        history: An account's history.

    Returns:
        The balance on the last day of each month of the history (the last,
        unfinished month: its last day with data), newest first.
    """
    balances = []
    for day in balance_history.month_ends(history.first_day, history.last_day):
        found = balance_history.balance_on(history, day)
        if found is not None:
            balances.append(found)
    balances.reverse()
    return balances


def get_month_end_balances(
    connection: sqlite3.Connection, account_id: int
) -> list[balance_history.DailyBalance]:
    """Give one account's month-end balances, newest first (Accounts page, report).

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.

    Returns:
        As `month_end_balances`; empty for an account with no history.
    """
    history = get_account_histories(connection).get(account_id)
    if history is None:
        return []
    return month_end_balances(history)


# --- Account Totals ---------------------------------------------------------------
#
# Balances, not spending or income: they come from the balance history above and are
# never stored. `finance/account_totals.py` does the adding up.

# Credit cards are left out: they are money owed, not money held.
_CASH_ACCOUNTS_SQL = (
    "SELECT account_id, name, owner, currency, account_type, is_long_term"
    " FROM accounts WHERE account_type IS NULL"
    " OR account_type IN ('checking', 'savings') ORDER BY account_id"
)

# Whether any cash account has a saved or a typed balance.
# A balance in another currency than its account's is left out of the history.
_HAS_SAVED_BALANCE_SQL = (
    "SELECT 1 FROM balance_snapshots AS b JOIN accounts AS a USING (account_id)"
    " WHERE (a.account_type IS NULL OR a.account_type IN ('checking', 'savings'))"
    " AND b.currency = a.currency LIMIT 1"
)
_HAS_TYPED_VALUE_SQL = (
    "SELECT 1 FROM past_values AS p JOIN accounts AS a USING (account_id)"
    " WHERE a.account_type IS NULL OR a.account_type IN ('checking', 'savings')"
    " LIMIT 1"
)

# The order in which one owner's accounts stand in a bar.
_CASH_KIND_ORDER = ("checking", "savings", "brokerage", "long_term")


def _cash_account(row: sqlite3.Row) -> account_totals.CashAccount:
    """Turn a row of the accounts table into what the chart needs."""
    if row["is_long_term"]:
        kind = "long_term"
    else:
        # A brokerage account is the one without an account type.
        kind = row["account_type"] or "brokerage"
    return account_totals.CashAccount(
        row["account_id"], row["name"], row["owner"], kind
    )


def _bar_order(
    account: account_totals.CashAccount, household: people.Household
) -> tuple[tuple[int, ...], int, int]:
    """Sort key: by owner, then by kind, then the older account first."""
    return (
        household.place_of(account.owner),
        _CASH_KIND_ORDER.index(account.kind),
        account.account_id,
    )


def get_account_totals(
    connection: sqlite3.Connection,
    start: datetime.date,
    end: datetime.date,
    size: str,
    with_long_term: bool,
    today: datetime.date,
) -> account_totals.AccountTotals:
    """Give what the cash accounts held at the end of each week, month or year.

    Args:
        connection: An open connection from `db.connect()`.
        start: The first day of the range.
        end: The last day of the range.
        size: The size of a bar asked for: `week`, `month` or `year`.
        with_long_term: True to count money meant for later.
        today: Today's date. Nothing is drawn for the future.

    Returns:
        The accounts, the bars newest first, and what is missing from them.
    """
    days = account_totals.bar_days(start, end, size, today)
    rows = connection.execute(_CASH_ACCOUNTS_SQL).fetchall()
    histories = get_account_histories(connection)
    currencies = {row["currency"] for row in rows}
    rate_book = fx.load_rate_book(
        connection, currencies | {account_totals.CHART_CURRENCY}
    )

    household = people.read_household(connection)
    every = sorted(
        (_cash_account(row) for row in rows), key=lambda one: _bar_order(one, household)
    )
    wanted = [one for one in every if with_long_term or one.kind != "long_term"]
    shown = [one for one in wanted if one.account_id in histories]
    bars = account_totals.make_bars(shown, histories, days.days, rate_book)
    return account_totals.AccountTotals(
        accounts=tuple(shown),
        all_accounts=tuple(one for one in every if one.account_id in histories),
        without_balance=tuple(
            one.name for one in wanted if one.account_id not in histories
        ),
        late_starts=tuple(
            account_totals.late_starts(bars, shown, histories, household)
        ),
        first_days={
            one.account_id: histories[one.account_id].first_day for one in shown
        },
        days=days,
        bars=tuple(bars),
    )


def can_show_account_totals(connection: sqlite3.Connection) -> bool:
    """Say whether the Account Totals chart has anything to show at all.

    It is asked when a page is built, so it only looks for one saved or typed
    balance and does not work out any history.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        True when a checking, savings or brokerage account has a known balance.
    """
    for sql in (_HAS_SAVED_BALANCE_SQL, _HAS_TYPED_VALUE_SQL):
        if connection.execute(sql).fetchone() is not None:
            return True
    return False


def get_account_name(connection: sqlite3.Connection, account_id: int) -> str | None:
    """Give an account's name, or None when there is no such account."""
    row = connection.execute(
        "SELECT name FROM accounts WHERE account_id = ?", (account_id,)
    ).fetchone()
    return None if row is None else row["name"]


# --- Investments --------------------------------------------------------------------
#
# What the four visuals of the Investments page show. These are balances and brokerage
# rows, never spending or income. They read `investment_activity`, the saved balances
# and holdings, the typed values and `uploads`, which the constitution allows. The math
# is in `market_movement.py`, `money_purpose.py` and `investment_figures.py`; these
# readers gather the inputs and turn them into US dollars, each at its own day's rate.

_FIRST_HOLDINGS_DAY_SQL = "SELECT MIN(as_of_date) AS first_day FROM holding_snapshots"
_LAST_HOLDINGS_IN_DATES_SQL = (
    "SELECT as_of_date, fetched_at, service, balance_cents, signs_proven"
    " FROM balance_snapshots WHERE account_id = ? AND currency = ?"
    " AND holding_count IS NOT NULL AND as_of_date BETWEEN ? AND ?"
    " ORDER BY as_of_date DESC, fetched_at DESC, snapshot_id DESC LIMIT 1"
)
_FIRST_SAVED_DAYS_SQL = (
    "SELECT b.account_id, MIN(b.as_of_date) AS first_day FROM balance_snapshots AS b"
    " JOIN accounts AS a USING (account_id) WHERE b.currency = a.currency"
    " GROUP BY b.account_id"
)
# Every cash account with a usable saved or typed balance. The same accounts have a
# balance history, but this is read without working any history out.
_ACCOUNTS_WITH_A_BALANCE_SQL = (
    "SELECT account_id FROM balance_snapshots"
    " JOIN accounts USING (account_id, currency)"
    " UNION SELECT account_id FROM past_values"
    " JOIN accounts USING (account_id, currency)"
)
_BROKERAGE_FORMATS_SQL = "SELECT DISTINCT export_format FROM accounts"
_BROKERAGE_ACCOUNTS_SQL = "SELECT account_id, currency, export_format FROM accounts"


class _MissingRateError(Exception):
    """An amount cannot be converted: its day has no exchange rate."""


def can_show_investments(connection: sqlite3.Connection) -> bool:
    """Say whether there is a brokerage account at all.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        True with at least one. Whether it has a value yet does not matter here.
    """
    return any(
        links.is_brokerage_format(row["export_format"])
        for row in connection.execute(_BROKERAGE_FORMATS_SQL)
    )


def _cash_accounts(connection: sqlite3.Connection) -> list[account_totals.CashAccount]:
    """List every cash account, in the order they stand in a bar."""
    household = people.read_household(connection)
    rows = connection.execute(_CASH_ACCOUNTS_SQL).fetchall()
    return sorted(
        (_cash_account(row) for row in rows), key=lambda one: _bar_order(one, household)
    )


def list_color_accounts(
    connection: sqlite3.Connection,
) -> tuple[account_totals.CashAccount, ...]:
    """List the cash accounts from which `theme.account_colors` chooses the shades.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The same accounts, in the same order, as `all_accounts` of Account Totals, so
        that an account has one color everywhere.
    """
    rows = connection.execute(_ACCOUNTS_WITH_A_BALANCE_SQL)
    with_balance = {row["account_id"] for row in rows}
    return tuple(
        one for one in _cash_accounts(connection) if one.account_id in with_balance
    )


def _investment_accounts(
    connection: sqlite3.Connection,
) -> list[tuple[account_totals.CashAccount, str]]:
    """List the brokerage accounts in the order they are shown, with currencies."""
    currencies = {
        row["account_id"]: row["currency"]
        for row in connection.execute(_BROKERAGE_ACCOUNTS_SQL)
        if links.is_brokerage_format(row["export_format"])
    }
    return [
        (one, currencies[one.account_id])
        for one in _cash_accounts(connection)
        if one.account_id in currencies
    ]


def _to_dollars(
    cents: int, currency: str, day: datetime.date, rate_book: fx.RateBook
) -> int:
    """Convert an amount at its own day's rate.

    Raises:
        _MissingRateError: If there is no rate for that day.
    """
    converted = fx.convert_with_book(
        cents, currency, day, account_totals.CHART_CURRENCY, rate_book
    )
    if converted is None:
        raise _MissingRateError
    return converted


def _investment_rates(connection: sqlite3.Connection) -> fx.RateBook:
    """Load the exchange rates of every currency a brokerage account has."""
    currencies = {currency for _one, currency in _investment_accounts(connection)}
    return fx.load_rate_book(connection, currencies | {account_totals.CHART_CURRENCY})


def _known_values_in_dollars(
    values: list[balance_history.KnownValue], rate_book: fx.RateBook
) -> list[balance_history.KnownValue]:
    """Convert known values, each at its own day's rate."""
    return [
        dataclasses.replace(
            value,
            balance_cents=_to_dollars(
                value.balance_cents, value.currency, value.day, rate_book
            ),
            currency=account_totals.CHART_CURRENCY,
        )
        for value in values
    ]


def _activity_of(
    row: sqlite3.Row, rate_book: fx.RateBook, counted_groups: Collection[str]
) -> market_movement.Activity:
    """Turn a brokerage row into what the math needs, in US dollars.

    The group is decided from the row as the bank wrote it. An amount in another
    currency than the account's cannot be used, so it counts as missing. The amount of a
    row outside `counted_groups` (a purchase, say) is left out: nothing adds it up, so a
    missing exchange rate for it must not matter.
    """
    day = datetime.date.fromisoformat(row["activity_date"])
    group = investments.action_group(
        row["action"],
        row["symbol"],
        row["quantity_ten_thousandths"],
        row["amount_cents"],
    )
    cents = row["amount_cents"]
    if row["currency"] != row["account_currency"] or group not in counted_groups:
        cents = None
    if cents is not None:
        cents = _to_dollars(cents, row["currency"], day, rate_book)
    return market_movement.Activity(
        day=day,
        action=row["action"],
        group=group,
        symbol=row["symbol"],
        quantity=row["quantity_ten_thousandths"],
        amount_cents=cents,
    )


def _file_activities(
    connection: sqlite3.Connection,
    start: datetime.date,
    end: datetime.date,
    counted_groups: Collection[str],
) -> tuple[list[investment_figures.FileActivity], list[str]]:
    """Read each brokerage account's rows and the days its Schwab files cover.

    Args:
        connection: An open connection from `db.connect()`.
        start: The first day whose rows are needed.
        end: The last one.
        counted_groups: The groups of rows whose amounts are needed. Only these rows
            can lack an exchange rate.

    Returns:
        The accounts, and the names of those left out for a missing exchange rate.
    """
    rate_book = _investment_rates(connection)
    rows_by_account: dict[int, list[sqlite3.Row]] = {}
    for row in connection.execute(_BROKERAGE_ROWS_SQL):
        # Days are stored as "2026-12-25", so they can be compared as text.
        if start.isoformat() <= row["activity_date"] <= end.isoformat():
            rows_by_account.setdefault(row["account_id"], []).append(row)

    found, without_rate = [], []
    for account, _currency in _investment_accounts(connection):
        files = schwab_files.list_files(connection, account.account_id)
        own_rows = rows_by_account.get(account.account_id, [])
        try:
            rows = tuple(
                _activity_of(row, rate_book, counted_groups) for row in own_rows
            )
        except _MissingRateError:
            without_rate.append(account.name)
            continue
        known = tuple(schwab_files.known_days(files))
        found.append(investment_figures.FileActivity(account, rows, known, bool(files)))
    return found, without_rate


def _unmarked_names(account: account_splits.DividedAccount) -> tuple[str, ...]:
    """Name the holdings that still need a mark. Only marks can miss one."""
    is_by_marks = account.method == money_purpose.METHOD_HOLDINGS
    if not is_by_marks or account.is_long_term or account.holdings_day is None:
        return ()
    names = [
        holding.name for holding in account.holdings if holding.key not in account.marks
    ]
    cash = money_purpose.cash_not_listed(account.holdings_day.cents, account.holdings)
    if cash > 0 and money_purpose.CASH_KEY not in account.marks:
        names.append(money_purpose.CASH_NOT_LISTED)
    return tuple(names)


def _purpose_of(
    account: account_splits.DividedAccount,
    shown: account_totals.CashAccount,
    rate_book: fx.RateBook,
    today: datetime.date,
) -> investment_figures.AccountPurpose:
    """Divide one account that has a value, and say from which day that is."""
    parts = account_splits.divide(account)
    if account.currency != account_totals.CHART_CURRENCY:
        parts = investment_figures.convert_parts(
            parts,
            lambda cents: _to_dollars(cents, account.currency, parts.as_of, rate_book),
        )
    is_old = (today - parts.as_of).days > account_totals.OLD_FIGURE_DAYS
    is_earlier_day = parts.as_of < account.newest.day
    is_divided = parts.not_divided == 0
    return investment_figures.AccountPurpose(
        account=shown,
        parts=parts,
        method=account.method,
        savings_percent=account.savings_percent,
        can_be_divided=account_splits.can_divide(account),
        as_of=parts.as_of if is_old or is_earlier_day else None,
        unmarked=_unmarked_names(account) if is_divided else (),
    )


def get_money_purpose(
    connection: sqlite3.Connection, today: datetime.date
) -> investment_figures.MoneyPurpose:
    """Give what the money of all brokerage accounts is for, on the newest day.

    Args:
        connection: An open connection from `db.connect()`.
        today: Today's date; an older balance is shown with its day.

    Returns:
        Each account with its parts, and the accounts that have to be named instead.
    """
    rate_book = _investment_rates(connection)
    divided = {one.account_id: one for one in account_splits.read_accounts(connection)}
    found, without_value, without_rate = [], [], []
    for shown, _currency in _investment_accounts(connection):
        account = divided[shown.account_id]
        if account.newest is None:
            without_value.append(shown.name)
            continue
        try:
            found.append(_purpose_of(account, shown, rate_book, today))
        except _MissingRateError:
            without_rate.append(shown.name)
    return investment_figures.MoneyPurpose(
        accounts=tuple(found),
        color_accounts=list_color_accounts(connection),
        without_value=tuple(without_value),
        without_rate=tuple(without_rate),
    )


def get_values_over_time(
    connection: sqlite3.Connection, start: datetime.date, end: datetime.date
) -> investment_figures.ValuesOverTime:
    """Give the known values of each brokerage account in some dates.

    Args:
        connection: An open connection from `db.connect()`.
        start: The first day.
        end: The last day.

    Returns:
        Saved and typed values only. Nothing is worked out between them.
    """
    rate_book = _investment_rates(connection)
    known = _known_values_by_account(connection, {})
    first_saved = {
        row["account_id"]: datetime.date.fromisoformat(row["first_day"])
        for row in connection.execute(_FIRST_SAVED_DAYS_SQL)
    }
    found, without_rate = [], []
    for account, _currency in _investment_accounts(connection):
        values = known.get(account.account_id, [])
        inside = [value for value in values if start <= value.day <= end]
        if not inside:
            continue
        try:
            values = _known_values_in_dollars(inside, rate_book)
        except _MissingRateError:
            without_rate.append(account.name)
            continue
        points = tuple(
            investment_figures.ValuePoint(
                value.day,
                value.balance_cents,
                value.how == balance_history.HOW_TYPED,
                value.signs_proven,
            )
            for value in values
        )
        found.append(
            investment_figures.AccountValues(
                account, points, first_saved.get(account.account_id)
            )
        )
    return investment_figures.ValuesOverTime(
        tuple(found), list_color_accounts(connection), tuple(without_rate)
    )


def get_added_or_grown(
    connection: sqlite3.Connection, start: datetime.date, end: datetime.date
) -> investment_figures.AddedOrGrown:
    """Tell for each brokerage account what was added and what it grew by.

    Args:
        connection: An open connection from `db.connect()`.
        start: The first day.
        end: The last day.

    Returns:
        One entry per account that has a known value at all.
    """
    rate_book = _investment_rates(connection)
    known = _known_values_by_account(connection, {})
    activities, without_rate = _file_activities(
        connection, start, end, market_movement.COUNTED_GROUPS
    )
    currencies = {
        one.account_id: currency for one, currency in _investment_accounts(connection)
    }
    found = []
    for activity in activities:
        account = activity.account
        values = known.get(account.account_id, [])
        if not values:
            continue
        # Only the values in the dates are needed, so only their rates can be missing.
        inside = [value for value in values if start <= value.day <= end]
        try:
            in_dollars = _known_values_in_dollars(inside, rate_book)
        except _MissingRateError:
            without_rate.append(account.name)
            continue
        is_foreign = currencies[account.account_id] != account_totals.CHART_CURRENCY
        found.append(
            investment_figures.growth_of(activity, in_dollars, start, end, is_foreign)
        )
    return investment_figures.AddedOrGrown(
        tuple(found), list_color_accounts(connection), tuple(without_rate)
    )


def _holdings_in_dollars(
    holdings: list[money_purpose.Holding],
    currency: str,
    day: datetime.date,
    rate_book: fx.RateBook,
) -> tuple[money_purpose.Holding, ...]:
    """Convert holdings at their day's rate, the largest first."""
    converted = []
    for holding in holdings:
        cost = holding.cost_cents
        if cost is not None:
            cost = _to_dollars(cost, currency, day, rate_book)
        value = _to_dollars(holding.value_cents, currency, day, rate_book)
        converted.append(
            dataclasses.replace(holding, value_cents=value, cost_cents=cost)
        )
    return investment_figures.sort_holdings(converted)


def get_holdings_on(
    connection: sqlite3.Connection, start: datetime.date, end: datetime.date
) -> investment_figures.HoldingsOn:
    """Give what each brokerage account held on its last saved day in some dates.

    Args:
        connection: An open connection from `db.connect()`.
        start: The first day.
        end: The last day.

    Returns:
        The holdings, and the first day any were saved.
    """
    rate_book = _investment_rates(connection)
    first_row = connection.execute(_FIRST_HOLDINGS_DAY_SQL).fetchone()
    first_text = first_row["first_day"]
    found, without_rate, other_currency = [], [], []
    for account, currency in _investment_accounts(connection):
        dates = (start.isoformat(), end.isoformat())
        row = connection.execute(
            _LAST_HOLDINGS_IN_DATES_SQL, (account.account_id, currency, *dates)
        ).fetchone()
        if row is None:
            continue
        holdings = account_splits.read_holdings(
            connection, account.account_id, currency, row
        )
        # An empty list is news too: everything was sold. A holding in another currency
        # cannot be shown beside the balance.
        if holdings is None:
            other_currency.append(account.name)
            continue
        day = datetime.date.fromisoformat(row["as_of_date"])
        try:
            shown = _holdings_in_dollars(holdings, currency, day, rate_book)
        except _MissingRateError:
            without_rate.append(account.name)
            continue
        found.append(
            investment_figures.AccountHoldings(
                account, day, shown, bool(row["signs_proven"])
            )
        )
    return investment_figures.HoldingsOn(
        accounts=tuple(found),
        first_day=datetime.date.fromisoformat(first_text) if first_text else None,
        color_accounts=list_color_accounts(connection),
        without_rate=tuple(without_rate),
        other_currency=tuple(other_currency),
    )


def get_dividends(
    connection: sqlite3.Connection, start: datetime.date, end: datetime.date
) -> investment_figures.Dividends:
    """Give the dividends and interest per month (or year) and account.

    Args:
        connection: An open connection from `db.connect()`.
        start: The first day.
        end: The last day.

    Returns:
        The amounts, as far as the Schwab files reach.
    """
    activities, without_rate = _file_activities(
        connection, start, end, (investments.GROUP_INCOME,)
    )
    return dataclasses.replace(
        investment_figures.dividends_of(activities, start, end),
        color_accounts=list_color_accounts(connection),
        without_rate=tuple(without_rate),
    )


def get_added_by_year(
    connection: sqlite3.Connection, start: datetime.date, end: datetime.date
) -> investment_figures.AddedByYear:
    """Give the money added and taken out per year, for each account by itself.

    Args:
        connection: An open connection from `db.connect()`.
        start: The first day.
        end: The last day.

    Returns:
        The amounts, as far as the Schwab files reach.
    """
    activities, without_rate = _file_activities(
        connection, start, end, (investments.GROUP_MONEY,)
    )
    return dataclasses.replace(
        investment_figures.added_by_year_of(activities, start, end),
        color_accounts=list_color_accounts(connection),
        without_rate=tuple(without_rate),
    )
