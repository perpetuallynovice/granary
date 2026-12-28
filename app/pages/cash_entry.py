"""The Add cash entry page: type in money that never touched a bank.

Like every page file, this only arranges pieces and holds short callbacks. The
checks and the saving are `finance/manual_entries.py`; the boxes are
`app/components/cash_entry_form.py`.
"""

import dash
from dash import html

from app.components import cash_entry_form as form
from app.components import page_heading, start_page
from app.components.messages import problem_list_alert, success_alert
from app.database import open_connection
from finance import categories, items, manual_entries

# menu_tab: the main tab this page sits under in the menu.
dash.register_page(
    __name__,
    path="/cash-entry",
    name="Add cash entry",
    order=6.5,
    menu_tab="/transactions",
    menu_label="Add cash entry",
    menu_entry="/transactions",
)


def layout() -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Returns:
        A heading and the form, with the current accounts and items. Without an account
        only the way to one.
    """
    with open_connection() as connection:
        accounts = manual_entries.list_entry_accounts(connection)
        item_choices = items.list_item_choices(connection)
        category_choices = categories.category_choices(connection)
    if accounts.empty:
        entry_form = start_page.add_account_first()
    else:
        entry_form = form.build_cash_entry_form(
            accounts, item_choices, category_choices
        )
    return html.Div(
        [
            page_heading.heading("Add cash entry"),
            page_heading.card(
                html.P(
                    "For money that never went through a bank, such as a cash sale. "
                    "It counts like any other row."
                ),
                entry_form,
            ),
        ]
    )


@dash.callback(
    dash.Output(form.ROLE_ID, "options"),
    dash.Output(form.ROLE_ID, "value"),
    dash.Input(form.DIRECTION_ID, "value"),
)
def follow_direction(direction: str | None) -> tuple[list[dict], str | None]:
    """Offer only the roles that fit the chosen direction.

    Args:
        direction: `in` or `out`.

    Returns:
        The role choices and a preselected role when there is only one.
    """
    choices = form.role_choices(direction)
    value = choices[0] if len(choices) == 1 else None
    return form.role_select_options(direction), value


@dash.callback(
    dash.Output(form.MESSAGE_ID, "children"),
    dash.Output(form.AMOUNT_ID, "value"),
    dash.Output(form.DESCRIPTION_ID, "value"),
    dash.Input(form.SAVE_ID, "n_clicks"),
    dash.State(form.DATE_ID, "value"),
    dash.State(form.ACCOUNT_ID, "value"),
    dash.State(form.DIRECTION_ID, "value"),
    dash.State(form.AMOUNT_ID, "value"),
    dash.State(form.DESCRIPTION_ID, "value"),
    dash.State(form.CATEGORY_ID, "value"),
    dash.State(form.NOTES_ID, "value"),
    dash.State(form.ITEM_ID, "value"),
    dash.State(form.ROLE_ID, "value"),
    prevent_initial_call=True,
)
def save_entry(
    _clicks: int,
    date_text: str | None,
    account_id: str | None,
    direction: str | None,
    amount_text: str | None,
    description: str | None,
    category: str | None,
    notes: str | None,
    item_id: int | None,
    role: str | None,
) -> tuple:
    """Check the form and store the entry.

    Args:
        _clicks: The button's click count (only its change matters).
        date_text: What the date box shows.
        account_id: The chosen account's id (text from the select).
        direction: `in` or `out`.
        amount_text: The typed amount.
        description: The typed description.
        category: The optional category.
        notes: The optional note.
        item_id: The optional item.
        role: The optional role.

    Returns:
        A message, and the amount and description (cleared after a save).
    """
    with open_connection() as connection:
        problems = manual_entries.add_manual_entry_from_form(
            connection,
            date_text,
            int(account_id) if account_id else None,
            direction,
            amount_text,
            description,
            category,
            notes,
            item_id,
            role,
        )
    if problems:
        return problem_list_alert(problems), dash.no_update, dash.no_update
    return success_alert(form.SAVED_MESSAGE), "", ""
