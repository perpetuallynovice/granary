"""Invented SimpleFIN replies and a fake transport, for tests only.

EVERY VALUE IN THIS FILE IS INVENTED. Nothing is copied from a saved reply in
`data/api_samples/`: the builders only follow the SHAPE that
SimpleFIN's protocol describes and the demo reply shows. No test ever touches the
network.

What is here:

* Builders for the pieces of a reply: `transaction`, `account`,
  `connection`, `error`, and `reply`, which wraps them into the JSON text
  SimpleFIN would send.
* `FakeTransport`: stands in for `web.send_service_request`. It records each
  `ServiceRequest` it is given and answers with fixed text, or raises a given
  error (for example `web.ServiceError` with HTTP 403).
* `use_transport` swaps the fake in; `use_secrets_folder` points the
  credentials module at a temporary folder; `save_invented_access_address`
  saves the invented access address there.

A beginner's note on two SimpleFIN words: a *setup token* is the text somebody
copies from SimpleFIN's site; it is Base64 (a way of writing any text with
only letters, digits, `+`, `/` and `=`) of a one-time *claim address*.
Claiming it returns the *access address*, which holds a username and password
and is the real secret.
"""

import base64
import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from finance import credentials, web

# The invented claim address and setup token (Base64 of the claim address).
INVENTED_CLAIM_ADDRESS = "https://beta-bridge.simplefin.org/simplefin/claim/INVENTED"
INVENTED_SETUP_TOKEN = base64.b64encode(INVENTED_CLAIM_ADDRESS.encode()).decode()

# The invented access address's parts. The address is joined from pieces so
# this file never looks like a stored password to the repository's secret
# scanner (tests/test_no_secrets_in_repo.py).
INVENTED_USERNAME = "user"
INVENTED_PASSWORD = "invented-pass"
INVENTED_ACCESS_ADDRESS = (
    "https://"
    + INVENTED_USERNAME
    + ":"
    + INVENTED_PASSWORD
    + "@beta-bridge.simplefin.org/simplefin"
)

# Texts no message, record or table may ever contain (leak tests). The bare
# username "user" is too common a word to search for on its own ("other
# users"), so it is searched together with its password.
SECRET_TEXTS = (
    INVENTED_SETUP_TOKEN,
    INVENTED_CLAIM_ADDRESS,
    INVENTED_ACCESS_ADDRESS,
    INVENTED_USERNAME + ":" + INVENTED_PASSWORD,
    INVENTED_PASSWORD,
    "/claim/INVENTED",
)

# What SimpleFIN's own error text says in these tests. Tests check it is
# never kept anywhere.
INVENTED_ERROR_MESSAGE = "INVENTED-SIMPLEFIN-MESSAGE do not store me"


def setup_token_for(address: str) -> str:
    """Write any address as a setup token (Base64 of its UTF-8 text).

    Args:
        address: The claim address the token should decode to.

    Returns:
        The Base64 text.
    """
    return base64.b64encode(address.encode("utf-8")).decode("ascii")


def transaction(
    transaction_id: str,
    amount: str | int,
    posted: int,
    transacted_at: int | None = None,
    description: str = "INVENTED SHOP",
    pending: bool | None = None,
) -> dict:
    """Build one invented transaction as SimpleFIN writes it.

    Args:
        transaction_id: The invented SimpleFIN ID.
        amount: The amount, normally a string such as `"-12.34"`. A number may
            be passed to test that the reader refuses it.
        posted: When the row posted, in Unix seconds (seconds since
            1 January 1970, UTC); 0 for a pending row.
        transacted_at: When the purchase happened, in Unix seconds, or None to
            leave the field out.
        description: The row's text.
        pending: True or False to include the `pending` field, None to leave
            it out.

    Returns:
        The transaction as a dict.
    """
    values: dict = {
        "id": transaction_id,
        "posted": posted,
        "amount": amount,
        "description": description,
    }
    if transacted_at is not None:
        values["transacted_at"] = transacted_at
    if pending is not None:
        values["pending"] = pending
    return values


def account(
    account_id: str,
    name: str,
    conn_id: str,
    currency: str = "USD",
    transactions: list[dict] | None = None,
) -> dict:
    """Build one invented account as SimpleFIN writes it.

    Args:
        account_id: The invented SimpleFIN account ID.
        name: The account's name at the bank.
        conn_id: The connection (bank login) it belongs to.
        currency: An ISO code, or anything else to test refusals.
        transactions: Its transactions, or None to leave the field out.

    Returns:
        The account as a dict. Its balance is invented; a test that needs
        another balance or holdings changes the dict.
    """
    values: dict = {
        "id": account_id,
        "name": name,
        "conn_id": conn_id,
        "currency": currency,
        "balance": "100.00",
        "balance-date": 1765843200,
        "holdings": [],
    }
    if transactions is not None:
        values["transactions"] = transactions
    return values


def holding(**changes: object) -> dict:
    """Build one invented holding as SimpleFIN writes it.

    Args:
        changes: Fields to replace. A value of `...` removes the field.

    Returns:
        The holding as a dict.
    """
    values: dict = {
        "id": "HOL-INVENTED",
        "created": 1765843200,
        "cost_basis": "55.00",
        "currency": "USD",
        "description": "INVENTED INDEX FUND",
        "market_value": "105884.80",
        "purchase_price": "0.10",
        "shares": "550.0",
        "symbol": "AAA1",
    }
    values.update(changes)
    return {name: value for name, value in values.items() if value is not ...}


def connection(conn_id: str, org_name: str) -> dict:
    """Build one invented connection (a bank login at SimpleFIN).

    Args:
        conn_id: The invented connection ID.
        org_name: The bank's name.

    Returns:
        The connection as a dict.
    """
    return {
        "conn_id": conn_id,
        "name": org_name,
        "org_id": "org-" + conn_id,
        "org_name": org_name,
        "sfin_url": "https://beta-bridge.simplefin.org/simplefin",
    }


def error(code: str, conn_id: str | None = None, account_id: str | None = None) -> dict:
    """Build one invented `errlist` item.

    Args:
        code: SimpleFIN's error code, such as `con.auth`.
        conn_id: The connection it is about, or None.
        account_id: The account it is about, or None.

    Returns:
        The error as a dict, with `INVENTED_ERROR_MESSAGE` as its `msg`.
    """
    values: dict = {"code": code, "msg": INVENTED_ERROR_MESSAGE}
    if conn_id is not None:
        values["conn_id"] = conn_id
    if account_id is not None:
        values["account_id"] = account_id
    return values


def reply(
    accounts: Sequence[dict],
    connections: Sequence[dict],
    errlist: Sequence[dict] = (),
) -> str:
    """Wrap the pieces into a whole reply, as JSON text.

    Args:
        accounts: The accounts.
        connections: The connections.
        errlist: The errors, none by default.

    Returns:
        The reply text SimpleFIN would send.
    """
    return json.dumps(
        {
            "errlist": list(errlist),
            "accounts": list(accounts),
            "connections": list(connections),
        }
    )


class FakeTransport:
    """Stands in for `web.send_service_request`; never touches the network.

    Attributes:
        requests: Every `ServiceRequest` it was asked to send, in order.
    """

    def __init__(self, answer: str = "", error: BaseException | None = None) -> None:
        """Set what the fake does when asked to send.

        Args:
            answer: The reply text to give back.
            error: An error to raise instead of answering (for example
                `web.ServiceError("SimpleFIN", "refused", 403)`).
        """
        self.answer = answer
        self.error = error
        self.requests: list[web.ServiceRequest] = []

    def __call__(self, request: web.ServiceRequest) -> str:
        """Record the request, then raise the chosen error or answer."""
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return self.answer


def use_transport(monkeypatch: pytest.MonkeyPatch, transport: FakeTransport) -> None:
    """Make every request go to the fake instead of the network.

    Args:
        monkeypatch: pytest's monkeypatch fixture.
        transport: The fake transport.
    """
    monkeypatch.setattr(web, "send_service_request", transport)


def use_secrets_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point the credentials module at a fresh folder inside the test's folder.

    Args:
        monkeypatch: pytest's monkeypatch fixture.
        tmp_path: The test's temporary folder.

    Returns:
        The (not yet created) secrets folder.
    """
    folder = tmp_path / "home" / "secrets"
    monkeypatch.setattr(credentials, "SECRETS_FOLDER", folder)
    return folder


def save_invented_access_address(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str = "simplefin_access_url"
) -> Path:
    """Save the invented access address as a secret in a temporary folder.

    Args:
        monkeypatch: pytest's monkeypatch fixture.
        tmp_path: The test's temporary folder.
        name: The secret's name.

    Returns:
        The secrets folder.
    """
    folder = use_secrets_folder(monkeypatch, tmp_path)
    credentials.save_secret(name, INVENTED_ACCESS_ADDRESS)
    return folder
