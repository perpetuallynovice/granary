"""Drill-down: from a clicked chart part to the transactions behind it.

How it fits the app: on Overview a part of a chart can be selected, and its label links
to the Transactions page, narrowed to the rows that part was drawn from. This file holds
the pure helpers that make that work, with no database and no callbacks, so each one is
easy to test. `app/visuals/selection.py` writes the addresses with them and
`app/pages/transactions.py` reads them. The rule that decides which rows belong to a
part is `finance/queries.py` (`_matches_target`, `_matches_place`).

Words a beginner needs:

- `customdata` is a Plotly feature: every bar, point or bubble can carry a
  small piece of hidden data. Each clickable part carries its `ChartTarget` as
  a dict (`ChartTarget.as_point()`). Nothing is drawn from it.
- A *narrowing* is a target plus what its chart was drawn with: the dates, the person
  (`who`), the currency and the refund choice. They travel in the page address
  (`/transactions?kind=spending&category=rent&start=2026-01-01&end=2026-12-31`), so a
  reload or the Back button shows the same view and can put the filter bar back on them.
"""

import datetime
from dataclasses import dataclass
from urllib.parse import urlencode

from dash import dcc

from app.components.map_view import net_text
from app.components.transactions_grid import (
    SHOW_OPTIONS,
    TRANSACTIONS_ADDRESS,
    left_out_message,
    money_in_line,
    show_from_address,
    without_person_choice,
)
from finance.categories import UNCATEGORIZED_GROUP, UNCATEGORIZED_NAME
from finance.money import format_money
from finance.people import Household, can_compare_people, join_names
from finance.queries import (
    CURRENCY_PATTERN,
    EVERYONE,
    LEVEL_COUNTRY,
    SHOW_ALL,
    SHOW_MONEY_IN,
    TARGET_INCOME,
    TARGET_NET,
    TARGET_SPENDING,
    ChartTarget,
    Filters,
    MoneyInSummary,
    NetSummary,
    SpendingSummary,
)
from finance.records import is_whole_number_text
from finance.refund_choice import REFUND_CHOICES, WITH_PURCHASE

# Wording, in one place so a test and the page always agree.
NARROWING_LINE = "Showing: {what}, {period}"
ON_ARRIVAL_ENDING = ", refunds when they arrived"
SHOW_EVERYTHING_LABEL = "Show everything"
NOTHING_MATCHES_MESSAGE = (
    "Nothing matches the bar you clicked for these dates and person."
)

# What was clicked, so the "nothing matches" message names the right thing. A
# People point ignores the filter bar's person, so its message does not
# mention one.
CLICKED_BAR = "bar"
CLICKED_POINT = "point"
CLICKED_BUBBLE = "bubble"
NOTHING_MATCHES_MESSAGES = {
    CLICKED_BAR: NOTHING_MATCHES_MESSAGE,
    CLICKED_POINT: "Nothing matches the point you clicked for these dates.",
    CLICKED_BUBBLE: (
        "Nothing matches the bubble you clicked for these dates and person."
    ),
}
PAID_BY_TEXT = "paid by {person}"
GROUP_TEXT = "Spending · {group}"

# The words for a Map bubble in the top line, by the bubble's view. A place
# that has been deleted since the click gets its own words, so an empty list
# never looks like an unnarrowed one.
PLACE_TEXTS = {
    TARGET_SPENDING: "spending in {place}",
    TARGET_NET: "net spend in {place}",
}
COUNTRY_SUFFIX = " (country)"
PLACE_GONE_TEXT = "a place that no longer exists"
NET_LINE = (
    "Net spend: {net}. That is spending {spent} minus income {income}; "
    "transfers are never counted."
)
SEARCH_NARROWS_NOTE = "The search text narrows this list further."
SPENDING_LINE = (
    "Spending: {amount}. Refunds in this list lower it; transfers are never counted."
)

# The Location of a page of visuals that opens the Transactions page. "callback-nav"
# means: it changes the page when a callback sets its address.
GO_TO_ROWS_ID = "drill-down-go-to-rows"

# The names used in the page address.
KIND_PARAMETER = "kind"
CATEGORY_PARAMETER = "category"
CATEGORY_GROUP_PARAMETER = "category_group"
MONTH_PARAMETER = "month"
PERSON_PARAMETER = "person"
SOURCE_PARAMETER = "source"
COUNTED_PERSON_PARAMETER = "counted_person"
PLACE_PARAMETER = "place_id"
LEVEL_PARAMETER = "level"
START_PARAMETER = "start"
END_PARAMETER = "end"
# `person` is the person of an income bar, so the chart's person choice is "who".
WHO_PARAMETER = "who"
CURRENCY_PARAMETER = "currency"
REFUNDS_PARAMETER = "refunds"
TARGET_PARAMETERS = (
    KIND_PARAMETER,
    CATEGORY_PARAMETER,
    CATEGORY_GROUP_PARAMETER,
    MONTH_PARAMETER,
    PERSON_PARAMETER,
    SOURCE_PARAMETER,
    COUNTED_PERSON_PARAMETER,
    PLACE_PARAMETER,
    LEVEL_PARAMETER,
)

# Which total line the Transactions page writes above the grid.
TOTAL_NONE = "none"
TOTAL_SPENDING = "spending"
TOTAL_INCOME = "income"
TOTAL_NET = "net"

# English month names, written out so the top line never depends on the
# computer's language settings (locale). Index 0 is January.
MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


@dataclass(frozen=True)
class Narrowing:
    """A clicked chart part plus what its chart was drawn with.

    Attributes:
        target: What was clicked.
        start_date: The chart's first day.
        end_date: The chart's last day (not before the first).
        who: The chart's person choice, or None to leave the filter bar's as it is.
        currency: The chart's currency, or None to leave the filter bar's as it is.
        refunds: How linked refunds were counted (`finance/refund_choice.py`).
    """

    target: ChartTarget
    start_date: datetime.date
    end_date: datetime.date
    who: str | None = None
    currency: str | None = None
    refunds: str = WITH_PURCHASE

    def as_store(self) -> dict[str, str | int]:
        """Write the narrowing as a small dict a `dcc.Store` can hold.

        Returns:
            The target's point dict plus `start` and `end` as ISO text.
            `place_id`, when set, stays a number. The person, the currency and an
            unusual refund choice are added when there are any.
        """
        data = self.target.as_point()
        data[START_PARAMETER] = self.start_date.isoformat()
        data[END_PARAMETER] = self.end_date.isoformat()
        if self.who is not None:
            data[WHO_PARAMETER] = self.who
        if self.currency is not None:
            data[CURRENCY_PARAMETER] = self.currency
        if self.refunds != WITH_PURCHASE:
            data[REFUNDS_PARAMETER] = self.refunds
        return data

    @classmethod
    def from_store(cls, data: object, household: Household) -> Narrowing | None:
        """Read a narrowing back from `as_store`'s dict.

        Args:
            data: Anything a Store may hold (None when nothing is narrowed).
            household: The people; somebody it does not know makes it invalid.

        Returns:
            The narrowing, or None when `data` is not a valid one.
        """
        if not isinstance(data, dict):
            return None
        return narrowing_from_address(data, household)


def go_to_rows_location() -> dcc.Location:
    """Build the Location that opens the Transactions page from Overview.

    Returns:
        A `dcc.Location` that changes the page when a callback sets its `href`.
    """
    return dcc.Location(id=GO_TO_ROWS_ID, refresh="callback-nav")


def narrowing_address(narrowing: Narrowing) -> str:
    """Write the Transactions address that shows a narrowing.

    Args:
        narrowing: What to show.

    Returns:
        For example `/transactions?kind=spending&category=rent&start=...`.
        The order is: kind, the set target fields, start, end, then the rest.
    """
    return f"{TRANSACTIONS_ADDRESS}?{urlencode(narrowing.as_store())}"


def rows_address(target: ChartTarget, filters: Filters) -> str:
    """Write the Transactions address for a part of a chart.

    Args:
        target: The part.
        filters: What the chart was drawn with.

    Returns:
        The address of the list whose total is the part's figure.
    """
    narrowing = Narrowing(
        target=target,
        start_date=filters.start_date,
        end_date=filters.end_date,
        who=filters.person,
        currency=filters.currency,
        refunds=filters.refunds,
    )
    return narrowing_address(narrowing)


def _dates_from_address(parameters: dict) -> tuple[datetime.date, datetime.date] | None:
    """Read the `start` and `end` dates from address values.

    Args:
        parameters: Address values by name.

    Returns:
        The two dates, or None when one is missing, is not a date, or the
        start comes after the end.
    """
    try:
        start_date = datetime.date.fromisoformat(parameters[START_PARAMETER])
        end_date = datetime.date.fromisoformat(parameters[END_PARAMETER])
    except KeyError, ValueError, TypeError:
        return None
    if start_date > end_date:
        return None
    return start_date, end_date


def known_target(data: object, household: Household) -> ChartTarget | None:
    """Read a chart part that came from the browser, with the people in it checked.

    `ChartTarget` cannot check who exists, because it knows no database. So everything
    that comes from outside (an address, a click, a Store) is read through this.

    Args:
        data: Anything at all.
        household: The people.

    Returns:
        The part, or None when it is not a valid one or names somebody unknown.
    """
    target = ChartTarget.from_point(data)
    if target is None:
        return None
    for person in (target.person, target.counted_person):
        if person is not None and not household.knows(person):
            return None
    return target


def _choices_are_allowed(
    who: object, currency: object, refunds: object, household: Household
) -> bool:
    """Say whether the person, currency and refund choice of an address can be used.

    Args:
        who: The person choice, or None when the address has none.
        currency: The currency code, or None.
        refunds: The refund choice.
        household: The people who can be chosen.

    Returns:
        False when one is not among its choices (a list, for a repeated name, never is).
    """
    if who is not None and who != EVERYONE and not household.is_person(who):
        return False
    if currency is not None:
        if not isinstance(currency, str) or not CURRENCY_PATTERN.fullmatch(currency):
            return False
    return refunds in REFUND_CHOICES


def _place_id_from_text(value: object) -> int | None:
    """Turn an address value into a place id, or None when it cannot be one.

    A page address carries `place_id` as text (`"2"`), while the narrowing
    Store already holds a number, and both come through here.

    Args:
        value: An `int` or text from the address.

    Returns:
        The id as an `int`, or None for anything else (a `bool`, a list, empty
        text, a minus sign, a decimal point, spaces, or digits from another
        alphabet).
    """
    if type(value) is int:
        return value
    if not isinstance(value, str):
        return None

    if is_whole_number_text(value):
        return int(value)
    return None


def narrowing_from_address(
    parameters: dict[str, object], household: Household
) -> Narrowing | None:
    """Read a narrowing from the page address (the inverse of `narrowing_address`).

    A bad or half-written address must never break the page, so anything
    wrong simply means "no narrowing".

    Args:
        parameters: The address values by name. Extra names (such as `show`)
            are ignored.
        household: The people.

    Returns:
        The narrowing, or None when `kind` is missing, a value is not plain
        text (a repeated parameter arrives as a list), a date is bad, the
        start is after the end, the target is invalid, or the person, currency or
        refund choice does not exist.
    """
    if KIND_PARAMETER not in parameters:
        return None

    # Collect the target's parts; a non-text value (a list) is refused. The
    # place id is the one number, so it gets its own conversion.
    point: dict[str, str | int] = {}
    for name in TARGET_PARAMETERS:
        value = parameters.get(name)
        if value is None:
            continue
        if name == PLACE_PARAMETER:
            value = _place_id_from_text(value)
            if value is None:
                return None
        elif not isinstance(value, str):
            return None
        point[name] = value
    target = known_target(point, household)
    if target is None:
        return None

    dates = _dates_from_address(parameters)
    if dates is None:
        return None
    who = parameters.get(WHO_PARAMETER)
    currency = parameters.get(CURRENCY_PARAMETER)
    refunds = parameters.get(REFUNDS_PARAMETER, WITH_PURCHASE)
    if not _choices_are_allowed(who, currency, refunds, household):
        return None
    return Narrowing(target, dates[0], dates[1], who, currency, refunds)


def show_for(narrowing: Narrowing | None, address_show: str | None) -> str:
    """Pick the Show choice the Transactions page opens on.

    Args:
        narrowing: The narrowing from the address, or None.
        address_show: The address's `?show=` text, used when there is no
            narrowing.

    Returns:
        `money-in` for an income target, `all` for a spending target, and
        otherwise whatever the address asks for.
    """
    if narrowing is None:
        return show_from_address(address_show)
    if narrowing.target.kind == TARGET_INCOME:
        return SHOW_MONEY_IN
    return SHOW_ALL


def show_options(locked: bool) -> list[dict]:
    """Build the Show radio's options, all greyed out when the view is narrowed.

    Args:
        locked: True while a narrowing is active (the Show choice is fixed by
            the clicked bar).

    Returns:
        Radio options with `label`, `value` and `disabled`.
    """
    options = []
    for label, value in SHOW_OPTIONS:
        options.append({"label": label, "value": value, "disabled": locked})
    return options


def active_target(
    store: dict | None, settings: dict, household: Household
) -> ChartTarget | None:
    """Give the target to narrow by, if the narrowing still applies.

    The narrowing applies only while the filter dates equal the dates it was
    clicked under. Person and currency may change freely.

    Args:
        store: The narrowing Store's data.
        settings: The filter Store's data.
        household: The people.

    Returns:
        The target, or None when nothing is narrowed or the dates differ.
    """
    narrowing = Narrowing.from_store(store, household)
    if narrowing is None:
        return None
    if _dates_differ(narrowing, settings):
        return None
    return narrowing.target


def _dates_differ(narrowing: Narrowing, settings: dict) -> bool:
    """Say whether the filter dates differ from the narrowing's dates.

    Args:
        narrowing: The narrowing.
        settings: The filter Store's data.

    Returns:
        True if the start or the end is different.
    """
    same_start = narrowing.start_date.isoformat() == settings["start_date"]
    same_end = narrowing.end_date.isoformat() == settings["end_date"]
    return not (same_start and same_end)


def narrowing_after_settings_change(
    store: dict | None, settings: dict, household: Household
) -> bool:
    """Say whether a filter change means the narrowing must be cleared.

    Args:
        store: The narrowing Store's data.
        settings: The filter Store's data after the change.
        household: The people.

    Returns:
        True when a narrowing is set and the dates are no longer its dates.
    """
    narrowing = Narrowing.from_store(store, household)
    if narrowing is None:
        return False
    return _dates_differ(narrowing, settings)


def active_refunds(store: dict | None, settings: dict, household: Household) -> str:
    """Give the refund choice to read the list with.

    Args:
        store: The narrowing Store's data.
        settings: The filter Store's data.
        household: The people.

    Returns:
        The narrowing's choice while it applies; otherwise the usual one.
    """
    if active_target(store, settings, household) is None:
        return WITH_PURCHASE
    return Narrowing.from_store(store, household).refunds


def bar_to_restore(
    store: dict | None, settings: dict, household: Household
) -> dict | None:
    """Give the settings the filter bar should show for a narrowed address.

    Args:
        store: The narrowing read from the address.
        settings: The filter Store's data (what the bar shows now).
        household: The people.

    Returns:
        New settings when a narrowing is set and the bar shows other dates, another
        person or another currency; otherwise None.
    """
    narrowing = Narrowing.from_store(store, household)
    if narrowing is None:
        return None
    wanted = {
        **settings,
        "start_date": narrowing.start_date.isoformat(),
        "end_date": narrowing.end_date.isoformat(),
    }
    if narrowing.who is not None:
        # One person alone has no box in which a chosen person could be taken back.
        is_shown = can_compare_people(household)
        wanted["person"] = narrowing.who if is_shown else EVERYONE
    if narrowing.currency is not None:
        wanted["currency"] = narrowing.currency
    return None if wanted == settings else wanted


def clicked_part(target: ChartTarget) -> str:
    """Say what kind of chart part a target came from.

    Args:
        target: The narrowing's target.

    Returns:
        `CLICKED_POINT` for a People point (it names a counted person),
        `CLICKED_BUBBLE` for a Map bubble (it names a place), otherwise
        `CLICKED_BAR`.
    """
    if target.counted_person is not None:
        return CLICKED_POINT
    if target.place_id is not None:
        return CLICKED_BUBBLE
    return CLICKED_BAR


def _place_text(target: ChartTarget, place_name: str | None) -> str:
    """Name what a Map bubble's list shows: `spending in Portland`.

    Args:
        target: A target that names a place.
        place_name: The place's current name, or None when it no longer exists.

    Returns:
        The words for the first half of the top line.
    """
    if place_name is None:
        place = PLACE_GONE_TEXT
    elif target.level == LEVEL_COUNTRY:
        place = place_name + COUNTRY_SUFFIX
    else:
        place = place_name
    return PLACE_TEXTS[target.kind].format(place=place)


def _what_text(
    target: ChartTarget, household: Household, place_name: str | None = None
) -> str:
    """Name what a target shows: a category, `spending`, or `income, Ana, salary`.

    Args:
        target: The narrowing's target.
        household: The people, for their names.
        place_name: For a Map bubble, the place's current name (None when the
            place no longer exists).

    Returns:
        The words for the first half of the top line.
    """
    if target.place_id is not None:
        return _place_text(target, place_name)
    # Somebody who lives alone is not named: everything is theirs.
    names_people = can_compare_people(household)
    if target.counted_person is not None and names_people:
        return PAID_BY_TEXT.format(person=household.name_of(target.counted_person))
    if target.kind == TARGET_SPENDING and target.category is None:
        if target.category_group is not None:
            return GROUP_TEXT.format(group=target.category_group)
    if target.kind == TARGET_SPENDING:
        return target.category or "spending"
    parts = ["income"]
    if target.person is not None and names_people:
        parts.append(household.name_of(target.person))
    if target.source is not None:
        parts.append(target.source)
    return ", ".join(parts)


def _is_whole_year(start_date: datetime.date, end_date: datetime.date) -> bool:
    """Say whether two dates are 1 January and 31 December of one year.

    Args:
        start_date: The first day.
        end_date: The last day.

    Returns:
        True for a whole calendar year.
    """
    return start_date == datetime.date(
        start_date.year, 1, 1
    ) and end_date == datetime.date(start_date.year, 12, 31)


def shown_category(name: str) -> str:
    """Write a category's name as the charts show it.

    Args:
        name: A category or group as stored.

    Returns:
        The name; the one for unsorted rows, stored in lower case, is written like
        its group, "Uncategorized".
    """
    return UNCATEGORIZED_GROUP if name == UNCATEGORIZED_NAME else name


def month_text(month: str) -> str:
    """Write a month such as "2026-04" as `April 2026`."""
    year_text, number_text = month.split("-")
    return f"{MONTH_NAMES[int(number_text) - 1]} {year_text}"


def _period_text(narrowing: Narrowing) -> str:
    """Name the time a narrowing covers: a month, a year, or a date range.

    Args:
        narrowing: The narrowing.

    Returns:
        `April 2026`, `2026`, or `2026-03-15 to 2026-06-30`.
    """
    month = narrowing.target.month
    if month is not None:
        return month_text(month)
    if _is_whole_year(narrowing.start_date, narrowing.end_date):
        return str(narrowing.start_date.year)
    return f"{narrowing.start_date.isoformat()} to {narrowing.end_date.isoformat()}"


def describe_narrowing(
    narrowing: Narrowing, household: Household, place_name: str | None = None
) -> str:
    """Write the top line: what the list shows and for when.

    Args:
        narrowing: What is narrowed.
        household: The people, for their names.
        place_name: For a Map bubble, the place's current name from
            `queries.get_place_name` (None means it no longer exists). Other
            targets ignore it.

    Returns:
        For example `Showing: income, Ana, salary, April 2026`. With the unusual refund
        choice the line says so.
    """
    line = NARROWING_LINE.format(
        what=_what_text(narrowing.target, household, place_name),
        period=_period_text(narrowing),
    )
    if narrowing.refunds != WITH_PURCHASE:
        line += ON_ARRIVAL_ENDING
    return line


def total_kind(show: str, target: ChartTarget | None) -> str:
    """Decide which total line goes above the grid.

    Args:
        show: The Show choice.
        target: The active target, or None.

    Returns:
        `TOTAL_SPENDING` for a spending target; `TOTAL_NET` for a net target
        (a Map bubble that lists spending and income); `TOTAL_INCOME` for an
        income target or Show = Money in; otherwise `TOTAL_NONE`.
    """
    if target is not None and target.kind == TARGET_SPENDING:
        return TOTAL_SPENDING
    if target is not None and target.kind == TARGET_NET:
        return TOTAL_NET
    if target is not None or show == SHOW_MONEY_IN:
        return TOTAL_INCOME
    return TOTAL_NONE


def spending_line(
    summary: SpendingSummary,
    has_search: bool,
    household: Household,
    target: ChartTarget | None = None,
) -> str:
    """Write the spending total above a narrowed spending list.

    Args:
        summary: From `queries.get_spending_summary`.
        has_search: True when the search box has text.
        household: The people, for their names.
        target: The active target, used only to word the "nothing matches"
            message for what was clicked. None means a bar, as before.

    Returns:
        The total, plus a left-out sentence and a search note when they
        apply; or the "nothing matches" message when the list is empty.
    """
    if summary.rows == 0:
        clicked = CLICKED_BAR if target is None else clicked_part(target)
        return without_person_choice(NOTHING_MATCHES_MESSAGES[clicked], household)
    amount = format_money(summary.spent_cents, summary.currency)
    sentences = [SPENDING_LINE.format(amount=amount)]
    has_moved = bool(summary.sent_to or summary.received_from)
    if target is not None and has_moved and can_compare_people(household):
        sentences = [_paid_sentence(summary, target.counted_person, household)]
    left_out = left_out_message(summary.rows_left_out, summary.currency)
    if left_out:
        sentences.append(left_out)
    if has_search:
        sentences.append(SEARCH_NARROWS_NOTE)
    return " ".join(sentences)


def _paid_sentence(summary: SpendingSummary, person: str, household: Household) -> str:
    """Write what one person paid, and how transfers moved it (the list of a dot).

    Args:
        summary: A summary with at least one transfer.
        person: The id of the person whose list it is.
        household: The people, for their names.

    Returns:
        For example `Paid by Ana: -900.00 USD. Spending 600.00 USD, minus
        1,500.00 USD received from Ben.`
    """

    def money(cents: int) -> str:
        return format_money(cents, summary.currency)

    pieces = [f"Spending {money(summary.spent_cents)}"]
    if summary.sent_to:
        names = join_names([household.name_of(other) for other in summary.sent_to])
        pieces.append(f"plus {money(summary.sent_cents)} sent to {names}")
    if summary.received_from:
        names = join_names(
            [household.name_of(other) for other in summary.received_from]
        )
        pieces.append(f"minus {money(summary.received_cents)} received from {names}")
    paid = money(summary.paid_cents)
    return f"Paid by {household.name_of(person)}: {paid}. {', '.join(pieces)}."


def net_line(
    summary: NetSummary, has_search: bool, household: Household | None = None
) -> str:
    """Write the net total above a net-view Map bubble's list.

    The net figure is written by the Map's own `net_text`, so the list says
    what the bubble says (a negative figure reads "(net gain)").

    Args:
        summary: From `queries.get_net_summary`.
        has_search: True when the search box has text.
        household: The people. One person alone has no person to choose, so the
            "nothing matches" message then does not mention one.

    Returns:
        The total, plus a left-out sentence and a search note when they
        apply; or the bubble's "nothing matches" message when the list is
        empty.
    """
    if summary.rows == 0:
        return _nothing_matches(CLICKED_BUBBLE, household)
    sentences = [
        NET_LINE.format(
            net=net_text(summary.net_cents, summary.currency),
            spent=format_money(summary.spent_cents, summary.currency),
            income=format_money(summary.income_cents, summary.currency),
        )
    ]
    left_out = left_out_message(summary.rows_left_out, summary.currency)
    if left_out:
        sentences.append(left_out)
    if has_search:
        sentences.append(SEARCH_NARROWS_NOTE)
    return " ".join(sentences)


def _nothing_matches(clicked: str, household: Household | None) -> str:
    """Say that nothing matches what was clicked, for these people."""
    message = NOTHING_MATCHES_MESSAGES[clicked]
    return message if household is None else without_person_choice(message, household)


def narrowed_money_in_line(
    summary: MoneyInSummary, has_search: bool, household: Household | None = None
) -> str:
    """Write the income total above a narrowed Money in list.

    Args:
        summary: From `queries.get_money_in_summary`.
        has_search: True when the search box has text.
        household: The people, as for `net_line`.

    Returns:
        The usual Money in line plus a search note when it applies; or the
        "nothing matches" message when the list is empty.
    """
    if summary.money_in_rows == 0:
        return _nothing_matches(CLICKED_BAR, household)
    line = money_in_line(summary, has_search)
    if has_search:
        return f"{line} {SEARCH_NARROWS_NOTE}"
    return line
