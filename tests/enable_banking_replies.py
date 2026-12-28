"""Invented Enable Banking replies and a pretend service, for tests only.

EVERY VALUE IN THIS FILE IS INVENTED. The builders follow the SHAPE that Enable
Banking's published reference describes. A real reply was
checked in counts only, and nothing in here was copied from it. No
test ever touches the network.

What is here:

* Keys: a private key is MADE while the tests run and kept in memory only, so
  no key is ever written into the project.
* Builders for each reply: `bank_list`, `login_reply`, `session_reply`,
  `balances_reply` and `page`, with `account`, `balance` and `entry` for the
  pieces.
* `FakeBank`: stands in for `web.send_service_request`. It records each
  request and answers by the request's path.

A beginner's note: a *public key* can only check signatures, a *private key*
makes them. Tests use the public half to prove a pass was signed properly.
"""

import functools
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from finance import credentials, web
from finance.sync import enable_banking_setup

LABEL = "Enable Banking"
INVENTED_APPLICATION_ID = "11111111-2222-3333-4444-555555555555"

BANK_NAME = "Invented Sparkasse"
COUNTRY = "DE"

# The lasting ID of the invented account, and the ID requests must use.
ACCOUNT_HASH = "invented-hash-1"
ACCOUNT_UID = "aaaaaaaa-0000-4000-8000-000000000001"

# Private texts that a reply holds but the app must never keep or show.
HOLDER_NAME = "INVENTED HOLDER NAME"
INVENTED_IBAN = "DE00INVENTEDIBAN0000"
SERVICE_WORDS = "INVENTED-SERVICE-MESSAGE do not store me"

INVENTED_LOGIN_ADDRESS = "https://login.bank.invalid/start?session=INVENTED-LOGIN"

# 180 days in seconds, the longest permission the app asks for.
LONG_CONSENT_SECONDS = 180 * 24 * 60 * 60


# --- keys -----------------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def _private_key() -> rsa.RSAPrivateKey:
    """Make one key for the whole test run (making a key is slow)."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _as_text(key: object, lock: serialization.KeySerializationEncryption) -> str:
    """Write a private key the way a downloaded `.pem` file holds it."""
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, lock
    ).decode()


@functools.lru_cache(maxsize=1)
def private_key_text() -> str:
    """The run's invented private key."""
    return _as_text(_private_key(), serialization.NoEncryption())


@functools.lru_cache(maxsize=1)
def public_key_text() -> str:
    """The public half of the same key."""
    return (
        _private_key()
        .public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )


@functools.lru_cache(maxsize=1)
def locked_key_text() -> str:
    """The same private key, locked with a password the app does not know."""
    return _as_text(_private_key(), serialization.BestAvailableEncryption(b"invented"))


@functools.lru_cache(maxsize=1)
def other_kind_of_key_text() -> str:
    """A real private key of a kind that cannot sign the RS256 way."""
    key = ec.generate_private_key(ec.SECP256R1())
    return _as_text(key, serialization.NoEncryption())


def use_secrets_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point the credentials module at a fresh folder inside the test's folder."""
    folder = tmp_path / "home" / "secrets"
    monkeypatch.setattr(credentials, "SECRETS_FOLDER", folder)
    return folder


def save_invented_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Save the invented key and application ID in a temporary secrets folder."""
    folder = use_secrets_folder(monkeypatch, tmp_path)
    credentials.save_secret(
        enable_banking_setup.APPLICATION_SECRET_NAME, INVENTED_APPLICATION_ID
    )
    credentials.save_secret(enable_banking_setup.KEY_SECRET_NAME, private_key_text())
    return folder


# --- replies --------------------------------------------------------------------


def without_missing(values: dict) -> dict:
    """Drop every field whose value is `...` (a test's way to leave one out)."""
    return {name: value for name, value in values.items() if value is not ...}


def bank(**changes: object) -> dict:
    """One bank of the bank list."""
    values: dict = {
        "name": BANK_NAME,
        "country": COUNTRY,
        "logo": "https://logo.invalid/x.png",
        "psu_types": ["personal", "business"],
        "maximum_consent_validity": LONG_CONSENT_SECONDS,
    }
    values.update(changes)
    return without_missing(values)


def bank_list(*banks: dict) -> str:
    """The reply to "which banks are there?"."""
    return json.dumps({"aspsps": list(banks) or [bank()]})


def login_reply(url: object = INVENTED_LOGIN_ADDRESS) -> str:
    """The reply to "start a login"."""
    return json.dumps({"url": url, "authorization_id": "invented-authorization"})


def account(**changes: object) -> dict:
    """One account of a finished login, private fields included."""
    values: dict = {
        "uid": ACCOUNT_UID,
        "identification_hash": ACCOUNT_HASH,
        "account_id": {"iban": INVENTED_IBAN},
        "name": HOLDER_NAME,
        "details": None,
        "product": "Girokonto",
        "currency": "EUR",
        "cash_account_type": "CACC",
        "usage": "PRIV",
    }
    values.update(changes)
    return without_missing(values)


def session_reply(
    *accounts: dict,
    valid_until: object = "2027-06-10T09:00:00+00:00",
    **changes: object,
) -> str:
    """The reply to "finish the login"."""
    values: dict = {
        "session_id": "INVENTED-SESSION-ID",
        "accounts": list(accounts) or [account()],
        "aspsp": {"name": BANK_NAME, "country": COUNTRY},
        "psu_type": "personal",
        "access": {"valid_until": valid_until, "balances": True, "transactions": True},
    }
    values.update(changes)
    return json.dumps(without_missing(values))


def balance(
    kind: str = "CLBD",
    amount: object = "1234.56",
    currency: object = "EUR",
    reference_date: object = "2026-12-17",
    **changes: object,
) -> dict:
    """One balance."""
    values: dict = {
        "name": "Invented balance name",
        "balance_amount": {"currency": currency, "amount": amount},
        "balance_type": kind,
        "reference_date": reference_date,
        "last_change_date_time": None,
    }
    values.update(changes)
    return without_missing(values)


def balances_reply(*balances: dict) -> str:
    """The reply to "what is the balance?"."""
    return json.dumps({"balances": list(balances)})


def entry(
    reference: object = "ref-1",
    amount: object = "12.34",
    direction: object = "DBIT",
    booking_date: object = "2026-12-10",
    payee: object = "INVENTED SHOP",
    note: object = ("Invented note",),
    status: object = "BOOK",
    currency: object = "EUR",
    **changes: object,
) -> dict:
    """One transaction. `payee` is the other party, whichever way money went."""
    other_party = None if payee is None else {"name": payee}
    holder = {"name": HOLDER_NAME}
    money_out = direction == "DBIT"
    values: dict = {
        "entry_reference": reference,
        "transaction_id": "changes-every-time",
        "transaction_amount": {"currency": currency, "amount": amount},
        "credit_debit_indicator": direction,
        "status": status,
        "booking_date": booking_date,
        "transaction_date": None,
        "value_date": None,
        "creditor": other_party if money_out else holder,
        "debtor": holder if money_out else other_party,
        "creditor_account": {"iban": INVENTED_IBAN},
        "remittance_information": list(note) if isinstance(note, tuple) else note,
        "bank_transaction_code": {"description": "KARTENZAHLUNG", "code": "X"},
    }
    values.update(changes)
    return without_missing(values)


def page(*entries: dict, marker: object = None) -> str:
    """One page of transactions. `marker` says that another page follows."""
    return json.dumps({"transactions": list(entries), "continuation_key": marker})


def service_error(
    word: str | None, status_code: int | None = 400, kind: str = "unexpected_answer"
) -> web.ServiceError:
    """The error `web.py` raises for a failed request with a known error word."""
    return web.ServiceError(LABEL, kind, status_code, word)


# --- the pretend service --------------------------------------------------------


class FakeBank:
    """Stands in for `web.send_service_request`; never touches the network.

    Attributes:
        requests: Every `ServiceRequest` it was asked to send, in order.
    """

    def __init__(self, answers: dict[str, object]) -> None:
        """Set the answers.

        Args:
            answers: The end of a request's path (such as "/balances") -> the
                reply text, an error to raise, or a list of those to give one
                after the other (the last one repeats).
        """
        self._answers = answers
        self.requests: list[web.ServiceRequest] = []

    def paths(self) -> list[str]:
        """The path of every request so far."""
        return [request.path for request in self.requests]

    def __call__(self, request: web.ServiceRequest) -> str:
        """Record the request, then answer it or raise the chosen error."""
        self.requests.append(request)
        for ending, answer in self._answers.items():
            if not request.path.endswith(ending):
                continue
            if isinstance(answer, list):
                answer = answer.pop(0) if len(answer) > 1 else answer[0]
            if isinstance(answer, BaseException):
                raise answer
            return answer
        raise AssertionError(f"the pretend service has no answer for {request.path}")


def use_bank(monkeypatch: pytest.MonkeyPatch, fake: FakeBank) -> FakeBank:
    """Make every request go to the pretend service instead of the network."""
    monkeypatch.setattr(web, "send_service_request", fake)
    return fake
