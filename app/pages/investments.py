"""The Investments page: what the money in the brokerage accounts is, and does.

It answers three questions: what is this money for, how is it changing, and what is it
made of. Which visuals stand here, and in which order, says
`app/components/investment_visuals.py` (read that first). How they are framed, loaded
and drawn is the same as on Overview and lives in `app/visuals/`.

So this file only puts the page together. Without any brokerage account there is nothing
to draw, and it says where to add one. The page sends nothing to the internet.
"""

import dash
from dash import dcc, html

from app.components import brokerage_money_view, page_heading
from app.components.investment_visuals import INVESTMENT_VISUALS
from app.database import open_connection
from app.visuals import page
from finance import brokerage_marks, queries

PAGE_TITLE = "Investments"
NO_ACCOUNTS_TEXT = "No investment accounts yet. "
ADD_TEXT = "Add one on Data Management."
ADD_ADDRESS = "/data/accounts"

# menu_tab: the main tab this page sits under in the menu.
dash.register_page(
    __name__,
    path="/investments",
    name=PAGE_TITLE,
    order=7,
    menu_tab="/investments",
    menu_label="Accounts",
    menu_icon="accounts",
)


def layout() -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Returns:
        The heading and the outlines of the visuals, or the way to add an account.
    """
    with open_connection() as connection:
        has_accounts = queries.can_show_investments(connection)
        unexplained = sum(brokerage_marks.count_unexplained(connection))
    if has_accounts:
        visuals = page.build(INVESTMENT_VISUALS, PAGE_TITLE)
        # Under the visuals, because it says nothing about an investment.
        money_link = brokerage_money_view.build_link(unexplained)
        return html.Div([visuals, money_link]) if money_link else visuals
    link = dcc.Link(ADD_TEXT, href=ADD_ADDRESS)
    return html.Div(
        [
            page_heading.heading(PAGE_TITLE),
            page_heading.card(html.P([NO_ACCOUNTS_TEXT, link], className="mb-0")),
        ]
    )
