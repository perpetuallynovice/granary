"""What the four Investments visuals write in the same way.

Each of them lists accounts: with a dot in the account's color, under their owner's name
once there are two owners, and with a star where a sign is not proven. Those pieces are
built here, so that they look and read the same everywhere.

A star, "the sign is not proven yet", belongs to every amount that rests on such a
balance (the constitution's money rules).
"""

import datetime
import json
from collections.abc import Callable, Iterable, Mapping, Sequence

from dash import html

from app import theme
from app.components import people_names
from app.visuals.account_totals import UNPROVEN_MARK, UNPROVEN_WORDS
from finance import date_choices, queries
from finance.account_totals import BalancePart, CashAccount
from finance.investment_figures import Covered
from finance.money import format_money_sign, format_whole_dollars
from finance.people import Household
from finance.queries import NO_COMPLETE_DAY_TEXT


def part_of(account: CashAccount) -> BalancePart:
    """Say what an account's pieces stand for when they are selected."""
    return BalancePart(account.owner, account.account_id)


def selects(account: CashAccount) -> dict[str, str]:
    """Give a button the note that makes a click on it select the account."""
    return {"data-part": part_of(account).note()}


def fades_with(account: CashAccount) -> dict[str, str]:
    """Give an element the note that fades it with the account, without a click."""
    return {"data-holds": json.dumps([part_of(account).as_point()])}


def colors_of(
    household: Household,
    color_accounts: Sequence[CashAccount],
    shown: Iterable[CashAccount],
) -> dict[int, str]:
    """Give every account its color, the same one as on Account Totals.

    Args:
        household: The people, whose families the colors come from.
        color_accounts: The accounts with a balance, from `queries.list_color_accounts`.
        shown: The accounts in the visual. One of them may have files but no balance.

    Returns:
        Account id -> color.
    """
    known = {account.account_id for account in color_accounts}
    others = [account for account in shown if account.account_id not in known]
    return theme.account_colors(household, color_accounts, others)


def by_owner[Item](
    items: Iterable[Item],
    account_of: Callable[[Item], CashAccount],
    household: Household,
) -> list[tuple[str, list[Item]]]:
    """Sort items under their account's owner.

    Args:
        items: Anything that belongs to an account.
        account_of: Gives an item's account.
        household: The people, for their order and names.

    Returns:
        A heading and its items, in the order of the people. The heading is "" when
        there is only one owner: then nobody has to be named.
    """
    items = list(items)
    owners = {account_of(item).owner for item in items}
    groups = []
    for owner in sorted(owners, key=household.place_of):
        own = [item for item in items if account_of(item).owner == owner]
        groups.append((people_names.owner_name(household, owner), own))
    if len(groups) == 1:
        return [("", groups[0][1])]
    return groups


def owner_heading(name: str) -> list[html.H3]:
    """Build an owner's heading, or nothing for an empty name."""
    return [html.H3(name, className=theme.HELD_HEADING_CLASS)] if name else []


def dot(color: str) -> html.Span:
    """Build the small square in an account's color."""
    return html.Span(className=theme.GROUP_DOT_CLASS, style={"background": color})


def exact(cents: int, is_proven: bool = True) -> str:
    """Write an amount with its cents, and the star when it needs one."""
    text = format_money_sign(cents, queries.DEFAULT_REPORTING_CURRENCY)
    return text if is_proven else f"{text} {UNPROVEN_MARK}"


def with_plus(cents: int) -> str:
    """Write a change in whole dollars, such as "+$930", "\u2212$60" or "$0"."""
    text = format_whole_dollars(cents)
    is_rise = cents > 0 and text != format_whole_dollars(0)
    return f"+{text}" if is_rise else text


def amount(
    cents: int,
    is_proven: bool = True,
    class_name: str = theme.INVEST_AMOUNT_CLASS,
    is_change: bool = False,
) -> html.Span:
    """Write whole dollars; pointing at them shows the cents.

    Args:
        cents: The amount in US cents.
        is_proven: False adds the star.
        class_name: The look.
        is_change: True writes a plus in front of a rise.

    Returns:
        The amount.
    """
    text = with_plus(cents) if is_change else format_whole_dollars(cents)
    mark = "" if is_proven else UNPROVEN_MARK
    return html.Span(text + mark, title=exact(cents, is_proven), className=class_name)


def account_button(
    account: CashAccount, color: str, beside: Sequence[html.Span] = ()
) -> html.Button:
    """Build an account's line: its dot, its name and what stands at the end.

    Args:
        account: The account.
        color: Its color.
        beside: What follows the name, such as its amount.

    Returns:
        A button that selects the account.
    """
    name = html.Span(account.name, className=theme.INVEST_NAME_CLASS)
    return html.Button(
        [dot(color), name, *beside],
        type="button",
        className=theme.INVEST_ACCOUNT_CLASS,
        **selects(account),
        **{"aria-pressed": "false"},
    )


def key(
    accounts: Sequence[CashAccount],
    colors: Mapping[int, str],
    household: Household,
    amounts: Mapping[int, html.Span] | None = None,
) -> html.Div:
    """Build the key above a chart: the accounts beside each other.

    Args:
        accounts: The accounts in the chart.
        colors: Account id -> color.
        household: The people, for the order and names of the owners.
        amounts: Account id -> the amount to write behind its name.

    Returns:
        One line of accounts per owner.
    """
    parts: list = []
    for heading, own in by_owner(accounts, lambda account: account, household):
        buttons = []
        for account in own:
            beside = [amounts[account.account_id]] if amounts else []
            color = colors[account.account_id]
            buttons.append(account_button(account, color, beside))
        parts += owner_heading(heading)
        parts.append(html.Div(buttons, className=theme.INVEST_KEY_LINE_CLASS))
    return html.Div(parts, className=theme.INVEST_KEY_CLASS)


# --- Sentences under a chart --------------------


def under(lines: Iterable[str]) -> list[html.P]:
    """Build the quiet sentences under a chart. Empty ones are left out."""
    return [html.P(line, className=theme.INVEST_UNDER_CLASS) for line in lines if line]


def rate_line(names: Sequence[str]) -> str:
    """Name the accounts that are left out because an exchange rate is missing."""
    return f"Without {', '.join(names)} (no exchange rate)." if names else ""


def star_line(is_all_proven: bool) -> str:
    """Explain the star when there is one."""
    return "" if is_all_proven else f"{UNPROVEN_WORDS}."


def known_lines(
    accounts: Sequence[tuple[CashAccount, datetime.date | None, bool]],
    today: datetime.date,
) -> list[str]:
    """Say how far the Schwab files reach.

    Args:
        accounts: Each account, the day its files run through (None: no day), and
            whether it has a file at all.
        today: Today's date; its year is not written.

    Returns:
        One sentence when it is the same for all accounts, else one per account.
    """
    words = []
    for _account, day, has_files in accounts:
        if not has_files:
            words.append("no Schwab file loaded yet.")
        elif day is None:
            words.append(f"Schwab file {NO_COMPLETE_DAY_TEXT}.")
        else:
            text = date_choices.short_day(day, today)
            words.append(f"known up to {text}, from your Schwab files.")
    if len(set(words)) == 1:
        return [words[0][0].upper() + words[0][1:]]
    return [
        f"{account.name}: {own}"
        for (account, *_rest), own in zip(accounts, words, strict=True)
    ]


def missing_lines(covered: Sequence[Covered], today: datetime.date) -> list[str]:
    """Name the days that are in none of an account's files.

    Args:
        covered: What the files of each account in the chart cover.
        today: Today's date.

    Returns:
        One sentence per account that has such days. The account is named when there is
        more than one in the chart.
    """
    lines = []
    for one in covered:
        if not one.missing:
            continue
        days = ", ".join(
            date_choices.short_range(first, last, today) for first, last in one.missing
        )
        name = f"{one.account.name}: " if len(covered) > 1 else ""
        start = "not" if name else "Not"
        lines.append(f"{name}{start} in your files: {days}.")
    return lines
