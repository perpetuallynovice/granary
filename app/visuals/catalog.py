"""The catalog: every visual that exists, whether or not a page shows it.

To add a visual, write its module and add one line here. Which page shows it, and
where, is decided in that page's own list (`app/components/overview_visuals.py` and
`investment_visuals.py`).
"""

from app.visuals import (
    account_totals,
    added_or_grown,
    holdings_dividends,
    income_by_month,
    map_places,
    money_flow,
    money_purpose,
    person_totals,
    person_transfers,
    value_over_time,
    where_money_went,
    who_carried_what,
    who_paid,
)
from app.visuals.visual import Visual

CATALOG: tuple[Visual, ...] = (
    account_totals.VISUAL,
    where_money_went.VISUAL,
    money_flow.VISUAL,
    map_places.VISUAL,
    person_totals.VISUAL,
    person_transfers.VISUAL,
    income_by_month.VISUAL,
    who_paid.VISUAL,
    who_carried_what.VISUAL,
    money_purpose.VISUAL,
    value_over_time.VISUAL,
    added_or_grown.VISUAL,
    holdings_dividends.VISUAL,
)


def find(key: str) -> Visual:
    """Look a visual up by its key.

    Args:
        key: The key, such as "where-money-went".

    Returns:
        The visual.

    Raises:
        KeyError: Naming the key, if there is no such visual.
    """
    for visual in CATALOG:
        if visual.key == key:
            return visual
    raise KeyError(f"There is no visual {key!r} in the catalog")
