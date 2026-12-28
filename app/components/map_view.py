"""The words and amounts of the Map on Overview.

Everything here is plain: functions turn figures into sentences. Nothing draws, so
tests can check the words without starting the app. Every amount is written from whole
cents; the Map shows dollars.
"""

import datetime

import pandas as pd

from app import theme
from finance.map_flights import FlightLine
from finance.money import format_money, format_money_sign, format_whole_dollars
from finance.people import Household, can_compare_people

LOCATIONS_PATH = "/locations"
MONTH_SHORT_NAMES = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
LABEL_SEPARATOR = " \u00b7 "

# Why rows were left off the bubbles. Each phrase finishes the
# sentence "N rows ... ". `{are}` and `{have}` are filled in by `_verbs`, so one row
# reads "1 row is ..." and several read "2 rows are ...".
_REASON_PHRASES = {
    "flight": "{are} flight tickets, drawn as flight lines instead of bubbles",
    "omitted": "{are} set to No location and {are} left out",
    "never": "{are} in categories the Map does not count",
    "no_place": "{have} no place (no stay covers their date) and {are} left out",
}
# Used instead of the "flight" phrase when no flight line is on the Map for these
# dates, so the notice never promises a line that is not there.
_FLIGHT_NO_LINES_PHRASE = (
    "{are} flight tickets, which the Map keeps out of the bubbles "
    "(no flight line is drawn for these dates)"
)


def net_text(net_cents: int, currency: str) -> str:
    """Write a net amount, marking a gain.

    Net spend is spending minus income, so a negative number means more came
    in than went out. That reads as "-1,200.00 USD (net gain)".

    Args:
        net_cents: Spending minus income, in whole cents.
        currency: The reporting currency.

    Returns:
        The amount as text, with " (net gain)" added when it is below zero.
    """
    text = format_money(net_cents, currency)
    if net_cents < 0:
        return f"{text} (net gain)"
    return text


def full_date(day_text: str) -> str:
    """Write an ISO date with its year, as `14 Mar 2026`."""
    day = datetime.date.fromisoformat(day_text)
    return f"{day.day} {MONTH_SHORT_NAMES[day.month - 1]} {day.year}"


def _row_count_text(rows: int) -> str:
    """Write "1 row" or "N rows" with a thousands comma."""
    if rows == 1:
        return "1 row"
    return f"{rows:,} rows"


def _verbs(rows: int) -> dict[str, str]:
    """Pick "is"/"has" for one row and "are"/"have" for any other count."""
    if rows == 1:
        return {"are": "is", "have": "has"}
    return {"are": "are", "have": "have"}


def _reason_phrase(reason: str, lines_drawn: bool) -> str:
    """Choose the unfinished phrase for one reason rows were left out."""
    if reason == "flight" and not lines_drawn:
        return _FLIGHT_NO_LINES_PHRASE
    return _REASON_PHRASES[reason]


def _amount_text(spending_cents: int, income_cents: int, currency: str) -> str:
    """Describe the money in a left-out group, or "" when there is none.

    Args:
        spending_cents: Spending in the group, in whole cents.
        income_cents: Income in the group, in whole cents.
        currency: The reporting currency.

    Returns:
        Text like " (spending 12.00 USD, income 3.00 USD)".
    """
    parts = []
    if spending_cents != 0:
        parts.append(f"spending {format_money(spending_cents, currency)}")
    if income_cents != 0:
        parts.append(f"income {format_money(income_cents, currency)}")
    if not parts:
        return ""
    return " (" + ", ".join(parts) + ")"


# How many dates the card of a bundle lists before it says "and N more".
BUNDLE_DATES_SHOWN = 8
BUNDLE_HINT = "Click to open"
NO_PRICE_WORDS = "No price recorded"
NO_DAYS_WORDS = "No days recorded"
UPCOMING_WORD = "Upcoming"
NOT_ON_MAP_HEADING = "What is not on the Map"

# The sentences for rows that are left out, in the order they are listed. `never` and
# `net_only` are told together, because to the Map they are the same now.
_QUIET_REASONS = ("flight", "omitted", "never", "no_place")


def day_words(day: datetime.date, shown_year: int | None) -> str:
    """Write "Jan 22", with the year when it is not the one the Map shows.

    Args:
        day: The date.
        shown_year: The year on the Map, or None when the dates are no single year.

    Returns:
        "Jan 22" or "Jan 22, 2027".
    """
    text = f"{MONTH_SHORT_NAMES[day.month - 1]} {day.day}"
    return text if day.year == shown_year else f"{text}, {day.year}"


def period_words(start: datetime.date, end: datetime.date) -> str:
    """Name the dates on the Map: "2026", or "Nov 3 to Dec 12, 2026"."""
    if start.year == end.year:
        if (start.month, start.day, end.month, end.day) == (1, 1, 12, 31):
            return str(start.year)
        return f"{day_words(start, start.year)} to {day_words(end, None)}"
    return f"{day_words(start, None)} to {day_words(end, None)}"


def nothing_words(period: str) -> str:
    """Write the sentence for dates without anything on the Map."""
    return f"Nothing on the Map in {period}."


def place_amount(days: int, spend_cents: int, weekly_cents: int | None) -> str:
    """Write what stands under a place's name.

    Args:
        days: Days counted there.
        spend_cents: Spending there, in whole cents.
        weekly_cents: The average per week; None without recorded days.

    Returns:
        "$412 a week · $9,480 in all", or "$310 in all" without days.
    """
    in_all = f"{format_whole_dollars(spend_cents)} in all"
    if not days or weekly_cents is None:
        return in_all
    return f"{format_whole_dollars(weekly_cents)} a week{LABEL_SEPARATOR}{in_all}"


def place_card(
    name: str, days: int, spend_cents: int, weekly_cents: int | None, currency: str
) -> dict:
    """Write the card shown when a place is pointed at."""
    lines = []
    if days and weekly_cents is not None:
        lines.append(f"{format_money_sign(weekly_cents, currency)} a week on average")
    lines.append(f"{format_money_sign(spend_cents, currency)} in all")
    if days:
        lines.append(f"{days:,} day there" if days == 1 else f"{days:,} days there")
    else:
        lines.append(NO_DAYS_WORDS)
    return {"title": name, "lines": lines}


def flight_words(line: FlightLine, shown_year: int | None) -> str:
    """Write the words beside one flight line.

    Args:
        line: The line.
        shown_year: The year on the Map, or None.

    Returns:
        Such as "Dec 20 · $840 round trip", "Upcoming · Jan 5 · return", or the date
        alone when no price is known.
    """
    parts = [UPCOMING_WORD] if line.is_upcoming else []
    parts.append(day_words(line.day, shown_year))
    if line.is_return:
        parts.append("return")
    elif line.price_cents is not None:
        price = format_whole_dollars(line.price_cents)
        parts.append(f"{price} round trip" if line.is_round_trip else price)
    return LABEL_SEPARATOR.join(parts)


def _price_words(line: FlightLine, currency: str) -> str:
    """Write a flight's price with its cents, for both ways when it is a trip."""
    if line.whole_price_cents is None:
        return NO_PRICE_WORDS
    price = format_money_sign(line.whole_price_cents, currency)
    return f"{price} for both ways" if line.is_round_trip else price


def flight_card(
    line: FlightLine, from_name: str, to_name: str, currency: str, household: Household
) -> dict:
    """Write the card shown when a flight is pointed at.

    Args:
        line: The line.
        from_name: The name of the airport it leaves from.
        to_name: The name of the airport it goes to.
        currency: The currency of the price.
        household: The people, for their names and colors.

    Returns:
        The title and lines. With two or more people also one dot color per traveler
        and who flew; without them `map.js` leaves that line out.
    """
    title = f"{from_name} ({line.from_code}) to {to_name} ({line.to_code})"
    card = {
        "title": title,
        "lines": [day_words(line.day, None), _price_words(line, currency)],
    }
    if can_compare_people(household):
        travelers = household.members_of(line.travelers)
        card["dots"] = [theme.family_of(household, one).main for one in travelers]
        card["who"] = household.name_of(line.travelers)
    return card


def bundle_words(count: int) -> str:
    """Write "5 flights"."""
    return f"{count} flights"


def bundle_card(
    lines: list[FlightLine],
    first_name: str,
    second_name: str,
    shown_year: int | None,
) -> dict:
    """Write the card shown when a bundle of flights is pointed at."""
    listed = [flight_words(line, shown_year) for line in lines[:BUNDLE_DATES_SHOWN]]
    if len(lines) > BUNDLE_DATES_SHOWN:
        listed.append(f"and {len(lines) - BUNDLE_DATES_SHOWN} more")
    title = f"{bundle_words(len(lines))}, {first_name} and {second_name}"
    return {"title": title, "lines": listed, "foot": BUNDLE_HINT}


def missing_rate_notes(
    left_out: pd.DataFrame, flight_rows_left_out: int, currency: str
) -> list[str]:
    """Write the sentences that stay in sight: figures that are too low.

    Args:
        left_out: The `left_out` table from `queries.get_map_data`.
        flight_rows_left_out: Linked rows without a rate behind flight prices.
        currency: The reporting currency.

    Returns:
        No, one or two sentences.
    """
    notes = []
    for row in left_out.to_dict("records"):
        if row["reason"] != "no_rate":
            continue
        count = int(row["rows"])
        notes.append(
            f"{_row_count_text(count)} {_verbs(count)['have']} no exchange rate to "
            f"{currency} and {_verbs(count)['are']} not on the Map."
        )
    if flight_rows_left_out:
        notes.append(
            f"{_row_count_text(flight_rows_left_out)} behind flight costs "
            f"{_verbs(flight_rows_left_out)['have']} no exchange rate to {currency}, "
            "so those flights show a partial or no amount."
        )
    return notes


def quiet_notes(left_out: pd.DataFrame, currency: str, has_lines: bool) -> list[str]:
    """Write the sentences under "What is not on the Map".

    Args:
        left_out: The `left_out` table from `queries.get_map_data`.
        currency: The reporting currency.
        has_lines: Whether a flight line is drawn, so that none is promised.

    Returns:
        One sentence per reason that has rows.
    """
    by_reason = {row["reason"]: row for row in left_out.to_dict("records")}
    # "Net only" categories are left out too, so their rows are told with "never".
    merged = _merged_uncounted(by_reason)

    sentences = []
    for reason in _QUIET_REASONS:
        row = merged.get(reason)
        if row is None:
            continue
        count = row["rows"]
        amount = _amount_text(row["spending_cents"], row["income_cents"], currency)
        phrase = _reason_phrase(reason, has_lines)
        words = phrase.format(currency=currency, **_verbs(count))
        sentences.append(f"{_row_count_text(count)}{amount} {words}.")
    return sentences


def _merged_uncounted(by_reason: dict[str, dict]) -> dict[str, dict]:
    """Add the "net only" rows to the "never" line, as whole numbers."""
    merged = dict(by_reason)
    extra = merged.pop("net_only", None)
    if extra is None:
        return merged
    never = merged.get("never", {"rows": 0, "spending_cents": 0, "income_cents": 0})
    merged["never"] = {
        name: int(never[name]) + int(extra[name])
        for name in ("rows", "spending_cents", "income_cents")
    }
    return merged
