"""The "Link to" cell in a table of a bank-data service's accounts.

The SimpleFIN area and the Enable Banking area both list the service's accounts
and let the user tie each one to an app account. The cell that does this looks and
works the same in both, so it is built here once.

A cell holds either "linked to <app account>", or a dropdown with a Link button.
Each piece has a *pattern-matching id*: a dictionary used as an id, so that one
callback can listen to the same button in every row. Its `type` says which area
it belongs to, which keeps the two areas' callbacks apart.
"""

from dataclasses import dataclass

import dash_bootstrap_components as dbc

from finance import sync_rows
from finance.sync.links import AccountLink, LinkableAccount

CHOOSE_ACCOUNT_MESSAGE = "Choose an app account first."
LINKED_MESSAGE = "Linked."
NO_FREE_ACCOUNT_TEXT = (
    "No unlinked {currency} account. Add one on the Accounts page first."
)


@dataclass(frozen=True)
class LinkCells:
    """The ids of one area's cells, and the service they link to.

    Attributes:
        service: The service word, such as `simplefin`.
        cell_type: The `type` in the id of a whole cell.
        choice_type: The `type` in the id of a cell's dropdown.
        button_type: The `type` in the id of a cell's Link button.
    """

    service: str
    cell_type: str
    choice_type: str
    button_type: str

    def cell_id(self, service_account_id: str, currency: str) -> dict:
        """The id of one row's "Link to" cell."""
        return _row_id(self.cell_type, service_account_id, currency)

    def choice_id(self, service_account_id: str, currency: str) -> dict:
        """The id of one row's dropdown of app accounts."""
        return _row_id(self.choice_type, service_account_id, currency)

    def button_id(self, service_account_id: str, currency: str) -> dict:
        """The id of one row's Link button."""
        return _row_id(self.button_type, service_account_id, currency)

    def offers(self, account: LinkableAccount) -> bool:
        """Say whether an app account may be offered for this service.

        Only SimpleFIN can send a brokerage account's balance.
        """
        return self.service == sync_rows.METHOD_SIMPLEFIN or not account.is_brokerage

    def build(
        self,
        service_account_id: str,
        currency: str,
        account_links: list[AccountLink],
        linkable: list[LinkableAccount],
    ) -> str | dbc.InputGroup:
        """Build what one row's "Link to" cell holds.

        Args:
            service_account_id: The service's ID for the row's account.
            currency: The row's currency.
            account_links: Every existing link.
            linkable: The app accounts that have no link yet.

        Returns:
            "linked to <app account>" for a linked row; a dropdown of the free
            app accounts in the row's currency with a Link button; or a
            sentence when no such account is free.
        """
        for link in account_links:
            is_this_row = link.service_account_id == service_account_id
            if link.service == self.service and is_this_row:
                return f"linked to {link.account_name}"

        options = [
            {"label": _option_label(account), "value": str(account.account_id)}
            for account in linkable
            if account.currency == currency
        ]
        if not options:
            return NO_FREE_ACCOUNT_TEXT.format(currency=currency)
        return dbc.InputGroup(
            [
                dbc.Select(
                    id=self.choice_id(service_account_id, currency),
                    options=options,
                    placeholder="Choose",
                ),
                dbc.Button("Link", id=self.button_id(service_account_id, currency)),
            ],
            size="sm",
        )


def _row_id(piece_type: str, service_account_id: str, currency: str) -> dict:
    """Write the pattern-matching id of one piece of a row."""
    return {"type": piece_type, "account": service_account_id, "currency": currency}


def _option_label(account: LinkableAccount) -> str:
    """Name an app account in the dropdown, pointing out a brokerage one.

    A checking account linked to a brokerage account by mistake would never
    store a transaction, so the two must not look alike here.
    """
    return f"{account.name} (brokerage)" if account.is_brokerage else account.name
