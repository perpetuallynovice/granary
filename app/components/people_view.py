"""The People section's tables and sentences.

The page shows what each person earned and paid, side by side, and the money
that moved between their accounts. Money one person sent to another counts
toward what the sender paid and comes off what the receiver paid. It
deliberately shows no grand total, no difference between people, no share,
and no net transfer figure: those would turn the page into a scoreboard. The
numbers come from `finance/queries.py`; this file only lays them out. No money
maths happens here beyond `format_money`.
"""

import itertools
from collections.abc import Iterator

import dash_bootstrap_components as dbc
import pandas as pd
from dash import dcc, html

from finance import queries
from finance.money import format_money
from finance.people import Household, can_compare_people

NO_TOTALS_MESSAGE = "No spending or income in this range."
NO_TRANSFERS_MESSAGE = "No transfers between your accounts in this range."
TRANSFERS_MOVE_PAID_SENTENCE = (
    "Each transfer counts toward what the sender paid and is taken off what "
    "the receiver paid, so the two totals still add up to your spending."
)
PAID_FORMULA_SENTENCE = (
    "Paid is what each person spent, plus money sent to {others}, "
    "minus money received from them."
)
# Who the others are: one person in a household of two, else several.
THE_OTHER_PERSON = "the other person"
OTHER_PEOPLE = "other people"
TOTALS_HEADERS = [
    "Person",
    "Income",
    "Spent",
    "Sent to other",
    "Received from other",
    "Paid",
]
# After "Income", and only while there is a gift.
GIFTS_HEADER = "Gifts"
# In place of the account a marked wire went to: nobody knows its name.
OUTSIDE_ACCOUNT_TEXT = "an account outside the app"
TRANSFER_HEADERS = [
    "Date",
    "From",
    "To",
    "From account",
    "To account",
    "Amounts",
    "Moved",
]
ARROW = "→"
NO_RATE_TEXT = "no rate"
# In place of the account it was sent from: a refund came from a shop.
REFUND_SENT_TEXT = "money of {buyer}'s refund, arrived with {receiver}"


def _person_cells(row: dict, household: Household, has_gifts: bool) -> list:
    """Make the table cells for one person's totals row.

    "Received from other" is shown as a negative amount (or 0.00), so the row
    reads from left to right as a sum that ends in Paid.
    """
    currency = row["currency"]
    money_fields = [
        "earned_cents",
        *(["gift_cents"] if has_gifts else []),
        "spent_cents",
        "sent_cents",
        "received_cents",
        "paid_cents",
    ]
    cells = [html.Td(household.name_of(row["person"]))]
    for field in money_fields:
        cents = int(row[field])
        if field == "received_cents":
            cents = -cents
        cells.append(html.Td(format_money(cents, currency)))
    return cells


def totals_table(totals_frame: pd.DataFrame, household: Household) -> html.Div:
    """Build the table of each person's income and paid figures.

    One line per person, in their order. A line for several people together is not
    shown here; see `joint_rows_note`.

    Args:
        totals_frame: A table shaped like `queries.get_person_totals`.
        household: The people.

    Returns:
        A div holding the table and the sentence that says how Paid is made,
        or a plain message when there is nothing.
    """
    people_rows = totals_frame[totals_frame["person"].isin(household.person_ids)]
    if people_rows.empty:
        return html.Div(NO_TOTALS_MESSAGE)

    # Fixed order, whatever order the query returned.
    ordered_rows = []
    for person in household.person_ids:
        ordered_rows.extend(
            people_rows[people_rows["person"] == person].to_dict("records")
        )

    has_gifts = any(row["gift_cents"] for row in ordered_rows)
    names = list(TOTALS_HEADERS)
    if has_gifts:
        names.insert(names.index("Income") + 1, GIFTS_HEADER)
    header = html.Thead(html.Tr([html.Th(name) for name in names]))
    body = html.Tbody(
        [html.Tr(_person_cells(row, household, has_gifts)) for row in ordered_rows]
    )
    table = dbc.Table([header, body], striped=True, hover=True, responsive=True)
    others = THE_OTHER_PERSON if len(household.people) == 2 else OTHER_PEOPLE
    return html.Div([table, html.P(PAID_FORMULA_SENTENCE.format(others=others))])


def joint_rows_note(totals_frame: pd.DataFrame, household: Household) -> str:
    """Say how many rows of several people together are not shown under a person.

    Args:
        totals_frame: A table shaped like `queries.get_person_totals`.
        household: The people.

    Returns:
        A sentence for each set of several people that has rows, or an empty string.
    """
    sentences = []
    any_person = "either person" if len(household.people) == 2 else "any one person"
    for row in totals_frame.to_dict("records"):
        count = int(row["rows_counted"])
        if household.is_person(row["person"]) or count == 0:
            continue
        noun = "row is" if count == 1 else "rows are"
        together = household.name_of(row["person"])
        sentences.append(
            f"{count} {noun} marked {together}, so not shown under {any_person} "
            "(they still count on the Overview)."
        )
    return " ".join(sentences)


def _amounts_text(row: dict) -> str:
    """Write a transfer's original amount or amounts.

    Args:
        row: A transfer row from `queries.get_person_transfers`.

    Returns:
        `1,000.00 USD → 870.50 EUR` when the two halves are in different
        currencies, otherwise the one amount, such as `500.00 EUR`.
    """
    out_text = format_money(int(row["out_amount_cents"]), row["out_currency"])
    in_text = format_money(int(row["in_amount_cents"]), row["in_currency"])
    if row["out_currency"] == row["in_currency"]:
        return in_text
    return f"{out_text} {ARROW} {in_text}"


def _from_account_text(row: dict, household: Household) -> str:
    """Name the account money was sent from, or say that it is a refund."""
    if pd.isna(row["refund_counts_on"]):
        return row["from_account_name"]
    return REFUND_SENT_TEXT.format(
        buyer=household.name_of(row["from_person"]),
        receiver=household.name_of(row["to_person"]),
    )


def _transfer_cells(row: dict, household: Household) -> list:
    """Make the table cells for one transfer."""
    amount_cents = row["reporting_amount_cents"]
    if pd.isna(amount_cents):
        amount_text = NO_RATE_TEXT
    else:
        amount_text = format_money(int(amount_cents), row["reporting_currency"])
    return [
        html.Td(row["txn_date"]),
        html.Td(household.name_of(row["from_person"])),
        html.Td(household.name_of(row["to_person"])),
        html.Td(_from_account_text(row, household)),
        html.Td(row["to_account_name"] or OUTSIDE_ACCOUNT_TEXT),
        html.Td(_amounts_text(row)),
        html.Td(amount_text),
    ]


def _directions(frame: pd.DataFrame, household: Household) -> Iterator[tuple[str, str]]:
    """Give each (sender, receiver) that gets a total, in the order of the people.

    Two people always see both directions. With more people, only those between whom
    money moved are named, or the list would be long.
    """
    used = set(zip(frame["from_person"], frame["to_person"], strict=True))
    for direction in itertools.permutations(household.person_ids, 2):
        if len(household.people) == 2 or direction in used:
            yield direction


def _direction_total_text(
    frame: pd.DataFrame, from_person: str, to_person: str, household: Household
) -> str:
    """Write the total moved in one direction, such as `Ana to Ben: 100.00 NZD`."""
    rows = frame[
        (frame["from_person"] == from_person) & (frame["to_person"] == to_person)
    ]
    rows_with_rate = rows[rows["reporting_amount_cents"].notna()]
    currencies = frame["reporting_currency"].dropna()
    currency = (
        currencies.iloc[0]
        if not currencies.empty
        else queries.DEFAULT_REPORTING_CURRENCY
    )

    # Sum whole cents as integers; rows without a rate are never summed.
    total_cents = sum(int(cents) for cents in rows_with_rate["reporting_amount_cents"])
    direction = f"{household.name_of(from_person)} to {household.name_of(to_person)}"
    return f"{direction}: {format_money(total_cents, currency)}"


def _no_rate_text(count: int) -> str:
    """Say how many transfers have no exchange rate."""
    if count == 1:
        return "1 transfer has no rate and is left out of the totals."
    return f"{count} transfers have no rate and are left out of the totals."


def transfers_section(transfers_frame: pd.DataFrame, household: Household) -> html.Div:
    """Build the transfers between the accounts of different people.

    Shows each transfer (both original amounts and the amount moved), a total
    for each direction, and a sentence saying how transfers change what each
    person paid. There is no net figure.

    Args:
        transfers_frame: A table shaped like `queries.get_person_transfers`.
        household: The people.

    Returns:
        A div with the table and sentences, or a plain message when empty.
    """
    if transfers_frame.empty:
        return html.Div(NO_TRANSFERS_MESSAGE)

    header = html.Thead(html.Tr([html.Th(name) for name in TRANSFER_HEADERS]))
    body = html.Tbody(
        [
            html.Tr(_transfer_cells(row, household))
            for row in transfers_frame.to_dict("records")
        ]
    )
    parts = [dbc.Table([header, body], striped=True, hover=True, responsive=True)]
    for from_person, to_person in _directions(transfers_frame, household):
        parts.append(
            html.P(
                _direction_total_text(
                    transfers_frame, from_person, to_person, household
                ),
                className="mb-1",
            )
        )

    # Say so out loud when some transfers could not be converted.
    no_rate_count = int(transfers_frame["reporting_amount_cents"].isna().sum())
    if no_rate_count:
        parts.append(html.P(_no_rate_text(no_rate_count), className="mb-1"))
    parts.append(html.P(TRANSFERS_MOVE_PAID_SENTENCE))
    return html.Div(parts)


# --- Uncategorized money in -----------------------------------------------------

REVIEW_ADDRESS = "/review"
REVIEW_LINK_TEXT = "Sort them on Review."


def _uncategorized_income_sentence(row: dict, household: Household) -> str:
    """Write the warning sentence for one person.

    Args:
        row: One line of `queries.get_uncategorized_income`.
        household: The people.

    Returns:
        For example `Ana: 3 rows (EUR 3,000.00) of money into a checking account
        have no category and count as income.` Somebody alone is not named.
    """
    rows = "1 row" if row["row_count"] == 1 else f"{row['row_count']} rows"
    verb = "has" if row["row_count"] == 1 else "have"
    amount = format_money(row["amount_cents"], row["currency"])
    if row["rows_left_out"]:
        amount += f", {row['rows_left_out']} with no exchange rate"
    whose = f"{household.name_of(row['person'])}: "
    if not can_compare_people(household):
        whose = ""
    return (
        f"{whose}{rows} ({amount}) of money into a checking account "
        f"{verb} no category and count as income."
    )


def uncategorized_income_note(frame: pd.DataFrame, household: Household) -> html.Div:
    """Build the warning lines for uncategorized money in, one per person.

    Args:
        frame: A table shaped like `queries.get_uncategorized_income`.
        household: The people.

    Returns:
        A box with one line per person and a link to Review, or an empty box
        when there are no such rows. Nothing else on the page changes.
    """
    if frame.empty:
        return html.Div()
    lines = []
    for row in frame.to_dict("records"):
        lines.append(
            html.P(
                [
                    _uncategorized_income_sentence(row, household) + " ",
                    dcc.Link(REVIEW_LINK_TEXT, href=REVIEW_ADDRESS),
                ],
                className="mb-1",
            )
        )
    return html.Div(lines, className="mb-3")
