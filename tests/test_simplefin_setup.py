"""Tests for the SimpleFIN setup token and Connect (finance/sync/simplefin_setup.py).

All tokens and addresses are invented (see tests/simplefin_replies.py). No test
touches the network: Connect is given a fake transport. Addresses that hold a
password are joined from pieces so this file never looks like a stored secret
to the repository's scanner.
"""

import datetime
import sqlite3
import stat
from pathlib import Path

import pytest
from simplefin_replies import (
    INVENTED_ACCESS_ADDRESS,
    INVENTED_CLAIM_ADDRESS,
    INVENTED_SETUP_TOKEN,
    SECRET_TEXTS,
    FakeTransport,
    setup_token_for,
    use_secrets_folder,
)

from finance import credentials, web
from finance.sync import records as sync_records
from finance.sync import simplefin_setup

NOW = datetime.datetime(2026, 12, 16, 9, 0, 0, tzinfo=datetime.UTC)

NOT_A_TOKEN = "This is not a SimpleFIN setup token."
NOT_SIMPLEFIN = "This setup token does not point to SimpleFIN."
BAD_ACCESS_ADDRESS = (
    "SimpleFIN sent back an access address the app does not accept. Nothing was saved."
)
TOKEN_USED = (
    "This setup token was already used (or is unknown). "
    "Make a new one on SimpleFIN's site."
)

# An older access address, saved before a second Connect (invented).
OLD_ACCESS_ADDRESS = "https://" + "old:old-pass" + "@bridge.simplefin.org/simplefin"


def address_with_login(login: str, rest: str, scheme: str = "https") -> str:
    """Helper: join an address that has a user part, without writing it whole."""
    return scheme + "://" + login + "@" + rest


# --- claim_address_from_token -------------------------------------------------


def test_a_good_token_decodes_to_its_claim_address() -> None:
    """Check: spaces around and a line break inside the token are ignored."""
    middle = len(INVENTED_SETUP_TOKEN) // 2
    pasted = (
        "  "
        + INVENTED_SETUP_TOKEN[:middle]
        + "\n"
        + INVENTED_SETUP_TOKEN[middle:]
        + " \n"
    )

    assert simplefin_setup.claim_address_from_token(pasted) == INVENTED_CLAIM_ADDRESS


def test_the_other_simplefin_host_is_accepted() -> None:
    """Check: bridge.simplefin.org is SimpleFIN's own name too."""
    address = "https://bridge.simplefin.org/simplefin/claim/INVENTED"

    assert simplefin_setup.claim_address_from_token(setup_token_for(address)) == address


def test_an_upper_case_host_is_accepted_and_lower_cased() -> None:
    """Check: host names ignore case; the result uses lower case."""
    token = setup_token_for(
        "https://BETA-Bridge.SimpleFIN.org/simplefin/claim/INVENTED"
    )

    assert simplefin_setup.claim_address_from_token(token) == INVENTED_CLAIM_ADDRESS


@pytest.mark.parametrize(
    "token_text",
    [
        "",
        "   ",
        "this is not base64!",
        INVENTED_SETUP_TOKEN[:-2] + "$$",
        "@" + INVENTED_SETUP_TOKEN,
        "//79/g==",  # decodes to bytes that are not UTF-8 text
    ],
)
def test_text_that_is_not_a_token_is_refused(token_text: str) -> None:
    """Check: not Base64, stray characters, not UTF-8 -> the fixed message."""
    with pytest.raises(simplefin_setup.SetupError) as raised:
        simplefin_setup.claim_address_from_token(token_text)

    assert str(raised.value) == NOT_A_TOKEN


@pytest.mark.parametrize(
    "claim_address",
    [
        "http://beta-bridge.simplefin.org/simplefin/claim/INVENTED",
        "https://bridge.simplefin.org.evil.example/simplefin/claim/INVENTED",
        "https://evil.example/bridge.simplefin.org/simplefin/claim/INVENTED",
        "https://beta-bridge.simplefin.org:8443/simplefin/claim/INVENTED",
        address_with_login("someone", "beta-bridge.simplefin.org/simplefin/claim/X"),
        "https://beta-bridge.simplefin.org/other/claim/INVENTED",
        "https://beta-bridge.simplefin.org/simplefin/claim/",
        "https://[beta-bridge.simplefin.org/simplefin/claim/INVENTED",
        "not an address at all",
    ],
)
def test_a_token_that_does_not_point_to_simplefin_is_refused(
    claim_address: str,
) -> None:
    """Check: wrong scheme, look-alike hosts, a port, a user part, a wrong path."""
    with pytest.raises(simplefin_setup.SetupError) as raised:
        simplefin_setup.claim_address_from_token(setup_token_for(claim_address))

    assert str(raised.value) == NOT_SIMPLEFIN
    assert claim_address not in str(raised.value)


# --- check_access_address -----------------------------------------------------


def test_a_good_access_address_passes() -> None:
    """Check: user, password, an allowed host and the /simplefin path."""
    simplefin_setup.check_access_address(INVENTED_ACCESS_ADDRESS)


@pytest.mark.parametrize(
    "address",
    [
        address_with_login("user", "beta-bridge.simplefin.org/simplefin"),
        address_with_login(":invented-pass", "beta-bridge.simplefin.org/simplefin"),
        address_with_login("user:invented-pass", "evil.invalid/simplefin"),
        address_with_login(
            "user:invented-pass", "beta-bridge.simplefin.org/simplefin", "http"
        ),
        address_with_login("user:invented-pass", "beta-bridge.simplefin.org/other"),
        address_with_login(
            "user:invented-pass", "beta-bridge.simplefin.org:8443/simplefin"
        ),
        address_with_login(
            "user:invented-pass", "[beta-bridge.simplefin.org/simplefin"
        ),
        "",
    ],
)
def test_an_access_address_the_app_cannot_accept_is_refused(address: str) -> None:
    """Check: every problem gives the same fixed message."""
    with pytest.raises(simplefin_setup.SetupError) as raised:
        simplefin_setup.check_access_address(address)

    assert str(raised.value) == BAD_ACCESS_ADDRESS


# --- connect ------------------------------------------------------------------


def request_rows(connection: sqlite3.Connection) -> list[tuple]:
    """Helper: every recorded request as `(run_id, service, purpose)`."""
    rows = connection.execute(
        "SELECT run_id, service, purpose FROM sync_requests ORDER BY request_id"
    ).fetchall()
    return [(row["run_id"], row["service"], row["purpose"]) for row in rows]


def saved_access_address() -> str:
    """Helper: the saved access address's text (tests may look at it)."""
    secret = credentials.read_secret(simplefin_setup.ACCESS_SECRET_NAME, "SimpleFIN")
    return secret.reveal()


def connect_and_catch(
    connection: sqlite3.Connection, token: str, transport: FakeTransport
) -> simplefin_setup.SetupError:
    """Helper: run a Connect that must fail; return its error."""
    with pytest.raises(simplefin_setup.SetupError) as raised:
        simplefin_setup.connect(connection, token, NOW, transport)
    return raised.value


def test_connect_saves_the_access_address_owner_only(
    connection: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: one POST to the claim address; the reply is saved with mode 600."""
    folder = use_secrets_folder(monkeypatch, tmp_path)
    transport = FakeTransport(INVENTED_ACCESS_ADDRESS + "\n")

    assert simplefin_setup.is_connected() is False
    simplefin_setup.connect(connection, INVENTED_SETUP_TOKEN, NOW, transport)

    assert simplefin_setup.is_connected() is True
    assert saved_access_address() == INVENTED_ACCESS_ADDRESS
    secret_file = folder / simplefin_setup.ACCESS_SECRET_NAME
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600
    (sent,) = transport.requests
    assert sent.method == "POST"
    assert sent.service == "SimpleFIN"
    assert isinstance(sent.base_url, credentials.Secret)
    assert request_rows(connection) == [(None, "simplefin", "connect")]


def test_a_bad_token_sends_nothing_and_records_nothing(
    connection: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the token is checked before anything is sent."""
    use_secrets_folder(monkeypatch, tmp_path)
    transport = FakeTransport(INVENTED_ACCESS_ADDRESS)

    error = connect_and_catch(connection, "not a token", transport)

    assert str(error) == NOT_A_TOKEN
    assert transport.requests == []
    assert request_rows(connection) == []
    assert simplefin_setup.is_connected() is False


def test_a_used_token_says_to_make_a_new_one_and_keeps_the_old_secret(
    connection: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: HTTP 403 -> the used-token message; the saved address is unchanged."""
    use_secrets_folder(monkeypatch, tmp_path)
    credentials.save_secret(simplefin_setup.ACCESS_SECRET_NAME, OLD_ACCESS_ADDRESS)
    transport = FakeTransport(error=web.ServiceError("SimpleFIN", "refused", 403))

    error = connect_and_catch(connection, INVENTED_SETUP_TOKEN, transport)

    assert str(error) == TOKEN_USED
    assert saved_access_address() == OLD_ACCESS_ADDRESS
    assert request_rows(connection) == [(None, "simplefin", "connect")]


def test_another_service_error_gives_its_own_fixed_message(
    connection: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a 500 or no answer shows `ServiceError`'s own message."""
    use_secrets_folder(monkeypatch, tmp_path)
    for service_error in (
        web.ServiceError("SimpleFIN", "service_trouble", 500),
        web.ServiceError("SimpleFIN", "unreachable", None),
    ):
        transport = FakeTransport(error=service_error)

        error = connect_and_catch(connection, INVENTED_SETUP_TOKEN, transport)

        assert str(error) == str(service_error)
    assert simplefin_setup.is_connected() is False


def test_a_reply_that_is_not_an_access_address_saves_nothing(
    connection: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the reply is checked before it is saved."""
    use_secrets_folder(monkeypatch, tmp_path)
    transport = FakeTransport("https://evil.invalid/simplefin")

    error = connect_and_catch(connection, INVENTED_SETUP_TOKEN, transport)

    assert str(error) == BAD_ACCESS_ADDRESS
    assert simplefin_setup.is_connected() is False


def test_connect_at_the_daily_limit_sends_nothing(
    connection: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: 24 requests already counted -> the limit message."""
    use_secrets_folder(monkeypatch, tmp_path)
    for minutes_ago in range(24):
        sent_at = NOW - datetime.timedelta(minutes=minutes_ago + 1)
        sync_records.record_request(
            connection, None, "simplefin", sent_at, purpose="account_list"
        )
    transport = FakeTransport(INVENTED_ACCESS_ADDRESS)

    error = connect_and_catch(connection, INVENTED_SETUP_TOKEN, transport)

    assert str(error).startswith(
        "SimpleFIN's daily request limit is reached; try again after "
    )
    assert transport.requests == []
    assert len(request_rows(connection)) == 24


def test_connecting_again_replaces_the_secret_only_after_the_new_one_passes(
    connection: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: scenarios 4-5, a bad reply keeps the old; a good one replaces it."""
    use_secrets_folder(monkeypatch, tmp_path)
    credentials.save_secret(simplefin_setup.ACCESS_SECRET_NAME, OLD_ACCESS_ADDRESS)

    connect_and_catch(connection, INVENTED_SETUP_TOKEN, FakeTransport("nonsense"))
    assert saved_access_address() == OLD_ACCESS_ADDRESS

    simplefin_setup.connect(
        connection, INVENTED_SETUP_TOKEN, NOW, FakeTransport(INVENTED_ACCESS_ADDRESS)
    )
    assert saved_access_address() == INVENTED_ACCESS_ADDRESS


def test_is_connected_lets_an_unsafe_secret_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a secret others can read raises `UnsafeSecretError` (the page says so)."""
    folder = use_secrets_folder(monkeypatch, tmp_path)
    credentials.save_secret(simplefin_setup.ACCESS_SECRET_NAME, OLD_ACCESS_ADDRESS)
    (folder / simplefin_setup.ACCESS_SECRET_NAME).chmod(0o644)

    with pytest.raises(credentials.UnsafeSecretError):
        simplefin_setup.is_connected()


# --- nothing secret leaks ------------------------------------------------------


def every_stored_text(connection: sqlite3.Connection) -> str:
    """Helper: the whole database as SQL text (every table, every value).

    `iterdump` writes the database out as the SQL that would rebuild it, so
    one search covers every column of every table, with no SQL to build.
    """
    return "\n".join(connection.iterdump())


def texts_of_error(error: BaseException) -> list[str]:
    """Helper: everything an error could show, including errors linked to it."""
    texts = [str(error), repr(error)]
    for linked in (error.__context__, error.__cause__):
        if linked is not None:
            texts.extend([str(linked), repr(linked)])
    return texts


def assert_no_secret_in(texts: list[str]) -> None:
    """Helper: none of the invented secret texts appears in any of the texts."""
    for text in texts:
        for secret_text in SECRET_TEXTS:
            assert secret_text not in text


def test_a_good_connect_leaks_nothing(
    connection: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: no secret text in the database or in what the request shows."""
    use_secrets_folder(monkeypatch, tmp_path)
    transport = FakeTransport(INVENTED_ACCESS_ADDRESS)

    simplefin_setup.connect(connection, INVENTED_SETUP_TOKEN, NOW, transport)

    assert_no_secret_in([every_stored_text(connection), repr(transport.requests)])


@pytest.mark.parametrize(
    "transport",
    [
        FakeTransport(error=web.ServiceError("SimpleFIN", "refused", 403)),
        FakeTransport(error=web.ServiceError("SimpleFIN", "service_trouble", 500)),
        FakeTransport(address_with_login("user:invented-pass", "evil.invalid/x")),
        FakeTransport(INVENTED_ACCESS_ADDRESS.replace("https", "http")),
    ],
    ids=["used-token", "trouble", "wrong-host", "not-https"],
)
def test_a_failed_connect_leaks_nothing_and_chains_no_error(
    connection: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    transport: FakeTransport,
) -> None:
    """Check: the error, its str/repr and linked errors, and the database."""
    use_secrets_folder(monkeypatch, tmp_path)

    error = connect_and_catch(connection, INVENTED_SETUP_TOKEN, transport)

    assert error.__context__ is None
    assert error.__cause__ is None
    assert_no_secret_in(texts_of_error(error) + [every_stored_text(connection)])


@pytest.mark.parametrize(
    "token_text",
    [
        "not a token",
        setup_token_for(address_with_login("user:invented-pass", "evil.invalid/x")),
    ],
)
def test_a_refused_token_leaks_nothing(token_text: str) -> None:
    """Check: the token-reading errors chain nothing and repeat nothing."""
    with pytest.raises(simplefin_setup.SetupError) as raised:
        simplefin_setup.claim_address_from_token(token_text)

    assert raised.value.__context__ is None
    assert raised.value.__cause__ is None
    assert_no_secret_in(texts_of_error(raised.value))
    assert token_text not in str(raised.value)
