"""Tests for finance/sync/enable_banking_setup.py: the key and the bank login.

Every reply, key and code is invented; `FakeBank` stands in for the network.
"""

import datetime
import logging
import sqlite3
import traceback
from pathlib import Path
from urllib.parse import urlencode

import enable_banking_replies as replies
import pytest

from finance import credentials
from finance.sync import consents
from finance.sync import enable_banking_setup as setup
from finance.sync.enable_banking_setup import SetupError

NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)

# The text that must never turn up anywhere but in the one request.
MARKER_CODE = "MARKER-ONE-TIME-CODE"


@pytest.fixture
def secrets_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """An invented key and application ID in a temporary secrets folder."""
    return replies.save_invented_key(monkeypatch, tmp_path)


def make_bank(**answers: object) -> replies.FakeBank:
    """Helper: a pretend service where every step works, unless changed."""
    return replies.FakeBank(
        {
            "/aspsps": answers.get("banks", replies.bank_list()),
            "/auth": answers.get("auth", replies.login_reply()),
            "/sessions": answers.get("sessions", replies.session_reply()),
        }
    )


def start(connection: sqlite3.Connection, fake: replies.FakeBank) -> str:
    """Helper: start a login and give back the check code the app sent."""
    setup.start_login(connection, replies.BANK_NAME, "DE", NOW, fake)
    return fake.requests[-1].json_body["state"].reveal()


def address(
    state: str, start_of_address: str = setup.RETURN_ADDRESSES[0], **values: str
) -> str:
    """Helper: the address somebody would copy from the browser."""
    query = {"state": state, "code": MARKER_CODE, **values}
    return f"{start_of_address}?{urlencode(query)}"


# --- the key --------------------------------------------------------------------


def write_key(tmp_path: Path, text: str) -> Path:
    """Helper: an invented downloaded key file."""
    path = tmp_path / "download.pem"
    path.write_text(text)
    return path


def test_a_working_key_is_saved_with_its_application_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: both are saved, and the app then counts as set up."""
    replies.use_secrets_folder(monkeypatch, tmp_path)
    assert not setup.is_set_up()

    key_file = write_key(tmp_path, replies.private_key_text())
    setup.save_key(f" {replies.INVENTED_APPLICATION_ID} \n", key_file)

    assert setup.is_set_up()
    saved = setup.read_signing_key()
    assert saved.application_id.reveal() == replies.INVENTED_APPLICATION_ID
    assert key_file.exists()


@pytest.mark.parametrize("application_id", ["", "  ", "two words", "größe"])
def test_a_wrong_application_id_saves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, application_id: str
) -> None:
    """Check: it is refused before the key file is even read."""
    folder = replies.use_secrets_folder(monkeypatch, tmp_path)
    with pytest.raises(SetupError, match="not an application ID"):
        setup.save_key(application_id, tmp_path / "missing.pem")
    assert not folder.exists()


def test_an_unusable_key_leaves_the_old_one(
    secrets_folder: Path, tmp_path: Path
) -> None:
    """Check: neither the key nor the ID changes."""
    key_file = write_key(tmp_path, replies.public_key_text())
    with pytest.raises(SetupError, match="does not hold a private key"):
        setup.save_key("another-id", key_file)

    saved = setup.read_signing_key()
    assert saved.private_key.reveal() == replies.private_key_text().strip()
    assert saved.application_id.reveal() == replies.INVENTED_APPLICATION_ID


def test_nothing_is_sent_without_a_key(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: every step says what is missing."""
    replies.use_secrets_folder(monkeypatch, tmp_path)
    fake = make_bank()
    with pytest.raises(SetupError, match="save the key first"):
        setup.list_banks(connection, "DE", NOW, fake)
    with pytest.raises(SetupError, match="save the key first"):
        setup.finish_login(connection, address("x"), NOW, fake)
    assert fake.requests == []


# --- banks and starting ---------------------------------------------------------


def test_the_bank_list_asks_for_private_accounts_of_one_country(
    connection: sqlite3.Connection, secrets_folder: Path
) -> None:
    """Check: what is sent, and that banks of another country are left out."""
    fake = make_bank(
        banks=replies.bank_list(
            replies.bank(), replies.bank(name="Austrian", country="AT")
        )
    )
    banks = setup.list_banks(connection, "DE", NOW, fake)

    assert [bank.name for bank in banks] == [replies.BANK_NAME]
    [request] = fake.requests
    assert (request.method, request.path) == ("GET", "/aspsps")
    assert request.query == {"country": "DE", "psu_type": "personal"}
    assert request.json_body is None


def test_a_country_the_app_does_not_offer_is_refused(
    connection: sqlite3.Connection, secrets_folder: Path
) -> None:
    """Check: nothing is sent."""
    fake = make_bank()
    with pytest.raises(SetupError, match="Germany or Austria"):
        setup.list_banks(connection, "FR", NOW, fake)
    assert fake.requests == []


def test_starting_a_login_sends_only_what_is_allowed(
    connection: sqlite3.Connection, secrets_folder: Path
) -> None:
    """Check: item by item; the check code is saved."""
    fake = make_bank()
    login_address = setup.start_login(connection, replies.BANK_NAME, "DE", NOW, fake)

    assert login_address == replies.INVENTED_LOGIN_ADDRESS
    assert fake.paths() == ["/aspsps", "/auth"]
    sent = fake.requests[-1]
    body = dict(sent.json_body)
    check_code = body.pop("state")
    assert body == {
        "access": {
            # 180 days from now, less a minute.
            "valid_until": "2027-06-16T11:59:00+00:00",
            "balances": True,
            "transactions": True,
        },
        "aspsp": {"name": replies.BANK_NAME, "country": "DE"},
        "redirect_url": "https://localhost/enable-banking",
        "psu_type": "personal",
    }
    assert (sent.method, sent.query) == ("POST", {})
    waiting = credentials.read_secret("enable_banking_login_state", "X")
    assert waiting.matches(check_code.reveal())
    assert len(check_code.reveal()) >= 40


@pytest.mark.parametrize(
    ("limit_seconds", "expected_end"),
    [
        (90 * 86400, "2027-03-18T11:59:00+00:00"),
        (720 * 86400, "2027-06-16T11:59:00+00:00"),
        (10**30, "2027-06-16T11:59:00+00:00"),
    ],
)
def test_the_shorter_of_the_banks_limit_and_180_days_is_asked_for(
    connection: sqlite3.Connection,
    secrets_folder: Path,
    limit_seconds: int,
    expected_end: str,
) -> None:
    """Check: an absurd limit does no harm."""
    listed = replies.bank_list(replies.bank(maximum_consent_validity=limit_seconds))
    fake = make_bank(banks=listed)
    setup.start_login(connection, replies.BANK_NAME, "DE", NOW, fake)
    assert fake.requests[-1].json_body["access"]["valid_until"] == expected_end


def test_a_bank_that_is_not_offered_starts_no_login(
    connection: sqlite3.Connection, secrets_folder: Path
) -> None:
    """Check: the name from the page is checked against a fresh list."""
    fake = make_bank()
    with pytest.raises(SetupError, match="does not offer this bank"):
        setup.start_login(connection, "Somebody else's bank", "DE", NOW, fake)
    assert fake.paths() == ["/aspsps"]


REFUSED_ADDRESS = replies.service_error("REDIRECT_URI_NOT_ALLOWED")


def test_the_second_address_is_tried_once_when_the_first_is_refused(
    connection: sqlite3.Connection, secrets_folder: Path
) -> None:
    """Check: with the same check code both times."""
    fake = make_bank(auth=[REFUSED_ADDRESS, replies.login_reply()])
    setup.start_login(connection, replies.BANK_NAME, "DE", NOW, fake)

    first, second = fake.requests[1:]
    assert first.json_body["redirect_url"] == "https://localhost/enable-banking"
    assert second.json_body["redirect_url"] == "https://127.0.0.1/enable-banking"
    assert first.json_body["state"].matches(second.json_body["state"].reveal())


def test_when_both_addresses_are_refused_the_message_names_both(
    connection: sqlite3.Connection, secrets_folder: Path
) -> None:
    """Check: two tries, then plain words; no login is left waiting."""
    fake = make_bank(auth=REFUSED_ADDRESS)
    with pytest.raises(SetupError) as caught:
        setup.start_login(connection, replies.BANK_NAME, "DE", NOW, fake)
    assert fake.paths() == ["/aspsps", "/auth", "/auth"]
    for return_address in setup.RETURN_ADDRESSES:
        assert return_address in str(caught.value)
    assert not (secrets_folder / "enable_banking_login_state").exists()


def test_any_other_failure_does_not_try_the_second_address(
    connection: sqlite3.Connection, secrets_folder: Path
) -> None:
    """Check: the fallback is for that one refusal only."""
    fake = make_bank(auth=replies.service_error(None, 401, "refused"))
    with pytest.raises(SetupError, match=r"refused the request \(401\)"):
        setup.start_login(connection, replies.BANK_NAME, "DE", NOW, fake)
    assert fake.paths() == ["/aspsps", "/auth"]


# --- finishing ------------------------------------------------------------------


@pytest.mark.parametrize("return_address", setup.RETURN_ADDRESSES)
def test_the_pasted_address_saves_the_permission(
    connection: sqlite3.Connection, secrets_folder: Path, return_address: str
) -> None:
    """Check: from either return address, spaces ignored."""
    fake = make_bank()
    state = start(connection, fake)

    pasted = f"  {address(state, return_address)}\n"
    saved = setup.finish_login(connection, pasted, NOW, fake)

    sent = fake.requests[-1]
    assert (sent.method, sent.path, sent.query) == ("POST", "/sessions", {})
    assert set(sent.json_body) == {"code"}
    assert sent.json_body["code"].reveal() == MARKER_CODE
    assert consents.list_consents(connection) == [saved]
    assert saved.valid_until == "2027-06-10T09:00:00+00:00"
    assert saved.accounts[0].label == "Girokonto"


def test_a_check_code_works_once_only(
    connection: sqlite3.Connection, secrets_folder: Path
) -> None:
    """Check: pasting the same address again sends nothing."""
    fake = make_bank()
    pasted = address(start(connection, fake))
    setup.finish_login(connection, pasted, NOW, fake)
    sent_before = len(fake.requests)

    with pytest.raises(SetupError, match="No bank login is waiting"):
        setup.finish_login(connection, pasted, NOW, fake)
    assert len(fake.requests) == sent_before


def test_an_address_from_another_login_is_refused_and_the_right_one_still_works(
    connection: sqlite3.Connection, secrets_folder: Path
) -> None:
    """Check: a wrong paste does not cost the waiting login."""
    fake = make_bank()
    old_state = start(connection, fake)
    new_state = start(connection, fake)

    with pytest.raises(SetupError, match="belongs to another login"):
        setup.finish_login(connection, address(old_state), NOW, fake)
    assert consents.list_consents(connection) == []

    setup.finish_login(connection, address(new_state), NOW, fake)
    assert len(consents.list_consents(connection)) == 1


@pytest.mark.parametrize(
    "values",
    [
        {"error": "access_denied", "error_description": replies.SERVICE_WORDS},
        {"code": ""},
    ],
)
def test_a_cancelled_login_saves_nothing(
    connection: sqlite3.Connection, secrets_folder: Path, values: dict
) -> None:
    """Check: fixed words, never the bank's own, and no request."""
    fake = make_bank()
    state = start(connection, fake)
    sent_before = len(fake.requests)

    with pytest.raises(SetupError) as caught:
        setup.finish_login(connection, address(state, **values), NOW, fake)

    assert str(caught.value) == setup.LOGIN_CANCELLED_MESSAGE
    assert len(fake.requests) == sent_before
    assert consents.list_consents(connection) == []


@pytest.mark.parametrize(
    "pasted",
    [
        "",
        "hello",
        "https://localhost/enable-banking",
        "https://localhost/enable-banking?code=x",
        "https://localhost.example.invalid/enable-banking?code=x&state=y",
        "http://localhost/enable-banking?code=x&state=y",
        "https://localhost:8050/enable-banking?code=x&state=y",
        "https://localhost/elsewhere?code=x&state=y",
        "https://[broken?code=x&state=y",
        "\udce4",
    ],
)
def test_any_other_text_is_refused(
    connection: sqlite3.Connection, secrets_folder: Path, pasted: str
) -> None:
    """Check: only the two return addresses count; the login stays waiting."""
    fake = make_bank()
    start(connection, fake)
    sent_before = len(fake.requests)
    with pytest.raises(SetupError, match="not the address the bank sent you to"):
        setup.finish_login(connection, pasted, NOW, fake)
    assert len(fake.requests) == sent_before
    assert (secrets_folder / "enable_banking_login_state").exists()


def test_a_failed_renewal_keeps_the_old_permission(
    connection: sqlite3.Connection, secrets_folder: Path
) -> None:
    """Check: no accounts, a wrong shape and a refused request all change nothing."""
    fake = make_bank(
        sessions=[
            replies.session_reply(),
            replies.session_reply(accounts=[]),
            replies.session_reply(replies.account(currency="?")),
            replies.service_error(None, 400),
        ]
    )
    first = setup.finish_login(connection, address(start(connection, fake)), NOW, fake)
    for words in ("for no account", "not in the expected shape", "gave an answer"):
        with pytest.raises(SetupError, match=words):
            setup.finish_login(connection, address(start(connection, fake)), NOW, fake)
    assert consents.list_consents(connection) == [first]


def everything_stored(connection: sqlite3.Connection, folder: Path) -> str:
    """Helper: every value in every table, and every file below a folder."""
    texts = []
    tables = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    for table in tables:
        # Table names come from the database itself, never from outside.
        for row in connection.execute(f"SELECT * FROM {table['name']}"):
            texts.append(repr(tuple(row)))
    for path in folder.rglob("*"):
        if path.is_file():
            texts.append(path.read_bytes().decode("utf-8", "replace"))
    return "\n".join(texts)


@pytest.mark.parametrize(
    "case",
    ["success", "reused", "other login", "cancelled", "request fails", "wrong shape"],
)
def test_the_one_time_code_turns_up_nowhere(
    connection: sqlite3.Connection,
    secrets_folder: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    case: str,
) -> None:
    """Check: on success and on every kind of failure."""
    caplog.set_level(logging.DEBUG)
    answers = {
        "request fails": replies.service_error(None, 400),
        "wrong shape": '{"MARKER": "x"}',
    }
    fake = make_bank(sessions=answers.get(case, replies.session_reply()))
    state = start(connection, fake)
    if case == "other login":
        state = "another"
    if case == "cancelled":
        pasted = address(state, error="access_denied")
    else:
        pasted = address(state)
    if case == "reused":
        setup.finish_login(connection, pasted, NOW, fake)

    message = ""
    try:
        setup.finish_login(connection, pasted, NOW, fake)
    except SetupError as error:
        assert error.__context__ is None
        message = "".join(traceback.format_exception(error))

    assert bool(message) == (case != "success")
    printed = capsys.readouterr()
    everything = "\n".join(
        [
            message,
            caplog.text,
            printed.out,
            printed.err,
            repr(fake.requests),
            everything_stored(connection, tmp_path),
        ]
    )
    assert MARKER_CODE not in everything
    # Nor the session's ID, the holder's name or the account number.
    for text in ("INVENTED-SESSION-ID", replies.HOLDER_NAME, replies.INVENTED_IBAN):
        assert text not in everything
