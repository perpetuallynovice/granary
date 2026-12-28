"""Set up Enable Banking: save the key, start a bank login, finish it.

How an account's owner gives the app permission to read it:

1. Once, in Terminal, the owner saves the key that Enable Banking gave
   (`save_key`). From then on every request is signed with it.
2. On the Connections page the owner picks the bank. `start_login` tells Enable
   Banking what the app asks for, and gets the address of the bank's own login page.
3. The owner logs in there. The bank then sends the browser to the *return address*,
   `https://localhost/enable-banking`. "localhost" means this computer, and
   nothing answers there, so the browser shows an error page. That is expected:
   the address bar now holds what the app needs, and nothing was opened to the
   internet.
4. The owner copies that address into the app, and `finish_login` reads two things
   from it:
   * the *check code* (`state`), a random text the app made in step 2. Only an
     address that brings back the same one belongs to this login;
   * the *one-time code* (`code`), which Enable Banking exchanges for the list
     of accounts.

The one-time code is wrapped in a `Secret` the moment it is found, sent once,
and dropped. It is never logged, stored or shown. So every message
here is fixed text, and every `SetupError` is raised OUTSIDE an `except` block:
Python links an error raised inside one to the error being handled, and that
earlier error could hold the pasted text.
"""

import datetime
import secrets
import sqlite3
import urllib.parse
from collections.abc import Callable
from pathlib import Path

from finance import credentials, sync_rows, web
from finance.sync import consents, enable_banking_reply, reasons, records
from finance.sync.enable_banking_reply import Bank
from finance.sync.providers import Provider, RequestLimitReached, ServiceClient

ENABLE_BANKING_LABEL = sync_rows.METHOD_LABELS[sync_rows.METHOD_ENABLE_BANKING]
API_ADDRESS = "https://api.enablebanking.com"

# The secrets' file names in the secrets folder.
APPLICATION_SECRET_NAME = "enable_banking_application_id"
KEY_SECRET_NAME = "enable_banking_private_key"
LOGIN_STATE_SECRET_NAME = "enable_banking_login_state"

# Where the bank sends the browser afterwards: the main address, then the one to
# fall back on (the same computer, by number) if Enable Banking refuses a name
# without a dot. Never a public address: it would hand the one-time code to
# whoever runs that site.
RETURN_ADDRESSES = (
    "https://localhost/enable-banking",
    "https://127.0.0.1/enable-banking",
)
RETURN_ADDRESS_REFUSED = "REDIRECT_URI_NOT_ALLOWED"

# The countries offered on the page: code -> name.
COUNTRIES = {"DE": "Germany", "AT": "Austria"}

# "PSU" is the bank world's word for the account holder. The owner is a private
# person, not a company.
ACCOUNT_HOLDER_TYPE = "personal"

# The longest permission the app asks for, less a minute in case the two
# computers' clocks differ.
LONGEST_CONSENT = datetime.timedelta(days=180)
CLOCK_MARGIN = datetime.timedelta(minutes=1)

# How many random bytes the check code is made from.
CHECK_CODE_BYTES = 32

# The app's own brake: far above what daily syncing needs, low enough to stop a
# fault from asking all day.
DAILY_REQUEST_LIMIT = 100

BAD_APPLICATION_ID_MESSAGE = (
    "That is not an application ID. Copy it from your application's page on "
    "Enable Banking's site. Nothing was saved."
)
UNUSABLE_KEY_MESSAGE = (
    "That file does not hold a private key the app can use. Nothing was saved."
)
NOT_SET_UP_MESSAGE = "Enable Banking is not set up yet: save the key first."
UNKNOWN_COUNTRY_MESSAGE = "Choose Germany or Austria."
UNKNOWN_BANK_MESSAGE = "Enable Banking does not offer this bank. Show the banks again."
BOTH_ADDRESSES_REFUSED_MESSAGE = (
    "Enable Banking refused both return addresses. Your application there must "
    f"list one of these two, exactly: {RETURN_ADDRESSES[0]} or {RETURN_ADDRESSES[1]}"
)
NOT_A_RETURN_ADDRESS_MESSAGE = (
    "This is not the address the bank sent you to. It starts with "
    f"{RETURN_ADDRESSES[0]} or {RETURN_ADDRESSES[1]}. Nothing was saved."
)
NO_LOGIN_MESSAGE = (
    "No bank login is waiting. Press Start bank login first. Nothing was saved."
)
OTHER_LOGIN_MESSAGE = (
    "This address belongs to another login. Use the address from the login you "
    "started last. Nothing was saved."
)
LOGIN_CANCELLED_MESSAGE = (
    "The bank login was cancelled or refused. Start it again. Nothing was saved."
)
NO_ACCOUNTS_MESSAGE = (
    "The bank gave permission for no account. Start the login again and choose "
    "your accounts. Nothing was saved."
)
LIMIT_REACHED_MESSAGE = (
    "The app's daily request limit for Enable Banking is reached; "
    "try again after {time}."
)


class SetupError(Exception):
    """A step could not finish. Its message is fixed text.

    It never holds a key, a code, a pasted address or the service's own words.
    """


def _no_rows(*_arguments: object) -> dict:
    """Stand in for a `fetch` function: setting up never fetches rows."""
    return {}


# What the request counter needs to know while setting up.
_SETUP_PROVIDER = Provider(
    method=sync_rows.METHOD_ENABLE_BANKING,
    daily_request_limit=DAILY_REQUEST_LIMIT,
    fetch=_no_rows,
)


# --- the key --------------------------------------------------------------------


def save_key(application_id: str, key_path: Path) -> None:
    """Save the application's ID and private key, once the key works.

    Args:
        application_id: The ID from the application's page.
        key_path: The downloaded key file. It is read, not moved.

    Raises:
        SetupError: If the ID is not one, or the key cannot sign. An earlier
            key is then left as it was.
        credentials.SecretFileError: If the file cannot be read.
        credentials.UnsafeSecretError: If the secrets folder is open to others.
    """
    trimmed_id = application_id.strip()
    if not trimmed_id or not trimmed_id.isascii() or len(trimmed_id.split()) != 1:
        raise SetupError(BAD_APPLICATION_ID_MESSAGE)

    def refuse_unusable_key(private_key: credentials.Secret) -> None:
        """Try the key before anything is saved."""
        signing_key = web.SigningKey(credentials.Secret(trimmed_id), private_key)
        if not web.is_usable_key(signing_key):
            raise SetupError(UNUSABLE_KEY_MESSAGE)

    credentials.import_secret_file(KEY_SECRET_NAME, key_path, refuse_unusable_key)
    credentials.save_secret(APPLICATION_SECRET_NAME, trimmed_id)


def read_signing_key() -> web.SigningKey:
    """Read the saved key and application ID.

    Returns:
        What a request is signed with.

    Raises:
        credentials.MissingSecretError: If either is not saved.
        credentials.UnsafeSecretError: If either is open to other users.
    """
    return web.SigningKey(
        application_id=credentials.read_secret(
            APPLICATION_SECRET_NAME, ENABLE_BANKING_LABEL
        ),
        private_key=credentials.read_secret(KEY_SECRET_NAME, ENABLE_BANKING_LABEL),
    )


def is_set_up() -> bool:
    """Say whether a key and an application ID are saved.

    Returns:
        True when both can be read.

    Raises:
        credentials.UnsafeSecretError: If either is open to other users.
    """
    try:
        read_signing_key()
    except credentials.MissingSecretError:
        return False
    return True


# --- sending --------------------------------------------------------------------


def _limit_message(error: RequestLimitReached) -> str:
    """Write the "limit reached" message with the local time to try again."""
    stored_time = records.sync_time(error.try_again_after)
    return LIMIT_REACHED_MESSAGE.format(time=reasons.format_local(stored_time))


def _send(
    client: ServiceClient, request: web.ServiceRequest
) -> tuple[str | None, str, str | None]:
    """Send one request and turn any failure into fixed words.

    Args:
        client: The counting client.
        request: What to send.

    Returns:
        A tuple `(reply_text, failure_message, service_code)`. The text is None
        after a failure; the last item is a known error word, or None.
    """
    try:
        return client.send(request), "", None
    except RequestLimitReached as error:
        return None, _limit_message(error), None
    except web.ServiceError as error:
        return None, str(error), error.service_code


def _client(
    connection: sqlite3.Connection,
    now: datetime.datetime,
    transport: Callable[[web.ServiceRequest], str] | None,
) -> ServiceClient:
    """Make the counting client for a setup request (no sync run)."""
    return ServiceClient(
        connection,
        None,
        _SETUP_PROVIDER,
        now,
        transport,
        purpose=records.PURPOSE_CONNECT,
    )


def _signing_key_or_refuse() -> web.SigningKey:
    """Read the saved key, or raise a `SetupError` when there is none."""
    signing_key = None
    try:
        signing_key = read_signing_key()
    except credentials.MissingSecretError:
        pass
    if signing_key is None:
        raise SetupError(NOT_SET_UP_MESSAGE)
    return signing_key


def _read_or_refuse[Read](read: Callable[[str], Read], text: str) -> Read:
    """Read a reply, turning a refused one into a `SetupError`.

    `[Read]` lets the type checker know that whatever `read` returns is what
    this function returns.

    Args:
        read: One of the readers in `enable_banking_reply`.
        text: The reply text.

    Returns:
        What the reader made of it.

    Raises:
        SetupError: With the reader's own message, which holds no value.
    """
    problem = None
    try:
        return read(text)
    except enable_banking_reply.ReplyError as error:
        problem = f"{error} Nothing was saved."
    raise SetupError(problem)


# --- choosing a bank and starting a login ---------------------------------------


def list_banks(
    connection: sqlite3.Connection,
    country: str,
    now: datetime.datetime | None = None,
    transport: Callable[[web.ServiceRequest], str] | None = None,
) -> list[Bank]:
    """Ask which banks of one country a login can be started for.

    Args:
        connection: An open connection (for the request count only).
        country: "DE" or "AT".
        now: The current time; tests pass a fixed one.
        transport: What sends the request; tests pass a fake.

    Returns:
        The banks, by name.

    Raises:
        SetupError: If there is no key, or the request or reply is not right.
        credentials.UnsafeSecretError: If the key is open to other users.
    """
    if country not in COUNTRIES:
        raise SetupError(UNKNOWN_COUNTRY_MESSAGE)
    moment = now if now is not None else datetime.datetime.now().astimezone()
    request = web.ServiceRequest(
        service=ENABLE_BANKING_LABEL,
        base_url=API_ADDRESS,
        path="/aspsps",
        query={"country": country, "psu_type": ACCOUNT_HOLDER_TYPE},
        signing_key=_signing_key_or_refuse(),
    )
    text, failure, _ = _send(_client(connection, moment, transport), request)
    if text is None:
        raise SetupError(failure)
    banks = _read_or_refuse(enable_banking_reply.read_banks, text)
    return [bank for bank in banks if bank.country == country]


def _find_bank(banks: list[Bank], bank_name: str) -> Bank:
    """Pick a bank out of the list by name.

    Raises:
        SetupError: If it is not there.
    """
    for bank in banks:
        if bank.name == bank_name:
            return bank
    raise SetupError(UNKNOWN_BANK_MESSAGE)


def _login_body(
    bank: Bank,
    valid_until: datetime.datetime,
    check_code: credentials.Secret,
    return_address: str,
) -> dict:
    """Write what a login asks for: balances and transactions, nothing else."""
    return {
        "access": {
            "valid_until": records.sync_time(valid_until),
            "balances": True,
            "transactions": True,
        },
        "aspsp": {"name": bank.name, "country": bank.country},
        "state": check_code,
        "redirect_url": return_address,
        "psu_type": ACCOUNT_HOLDER_TYPE,
    }


def _ask_for_login(
    client: ServiceClient,
    signing_key: web.SigningKey,
    bank: Bank,
    valid_until: datetime.datetime,
    check_code: credentials.Secret,
) -> str:
    """Start a login, trying the second return address only if the first is refused.

    Returns:
        The reply text.

    Raises:
        SetupError: With a fixed message.
    """
    failure = ""
    for return_address in RETURN_ADDRESSES:
        request = web.ServiceRequest(
            service=ENABLE_BANKING_LABEL,
            base_url=API_ADDRESS,
            path="/auth",
            method="POST",
            signing_key=signing_key,
            json_body=_login_body(bank, valid_until, check_code, return_address),
            known_error_codes=frozenset({RETURN_ADDRESS_REFUSED}),
        )
        text, failure, service_code = _send(client, request)
        if text is not None:
            return text
        if service_code != RETURN_ADDRESS_REFUSED:
            raise SetupError(failure)
    raise SetupError(BOTH_ADDRESSES_REFUSED_MESSAGE)


def start_login(
    connection: sqlite3.Connection,
    bank_name: str,
    country: str,
    now: datetime.datetime | None = None,
    transport: Callable[[web.ServiceRequest], str] | None = None,
) -> str:
    """Start a bank login and give the address of the bank's login page.

    The list of banks is asked for again here, so the bank's time limit never
    comes from the page in the browser.

    Args:
        connection: An open connection (for the request count only).
        bank_name: The bank, as `list_banks` named it.
        country: "DE" or "AT".
        now: The current time; tests pass a fixed one.
        transport: What sends the requests; tests pass a fake.

    Returns:
        The login address. Show it; never store it.

    Raises:
        SetupError: If the login cannot be started.
        credentials.UnsafeSecretError: If the key is open to other users.
    """
    moment = now if now is not None else datetime.datetime.now().astimezone()
    bank = _find_bank(list_banks(connection, country, moment, transport), bank_name)

    bank_limit = datetime.timedelta(
        seconds=min(bank.longest_consent_seconds, LONGEST_CONSENT.total_seconds())
    )
    valid_until = moment + bank_limit - CLOCK_MARGIN
    check_code = secrets.token_urlsafe(CHECK_CODE_BYTES)

    text = _ask_for_login(
        _client(connection, moment, transport),
        _signing_key_or_refuse(),
        bank,
        valid_until,
        credentials.Secret(check_code),
    )
    login_address = _read_or_refuse(enable_banking_reply.read_login_address, text)

    # Saved last, so a login that could not start does not spoil a waiting one.
    credentials.save_secret(LOGIN_STATE_SECRET_NAME, check_code)
    return login_address


# --- finishing a login ----------------------------------------------------------


def _read_pasted_address(pasted_address: str) -> dict[str, str]:
    """Take the named values out of the pasted address.

    Args:
        pasted_address: What was pasted.

    Returns:
        Its query values, such as `code` and `state`. Empty when the text is
        not one of the two return addresses.
    """
    try:
        parts = urllib.parse.urlsplit(pasted_address.strip())
    except ValueError:
        return {}
    address = f"{parts.scheme}://{parts.netloc}{parts.path}".rstrip("/")
    if address not in RETURN_ADDRESSES:
        return {}
    return dict(urllib.parse.parse_qsl(parts.query))


def _check_code_is_right(check_code: str) -> bool:
    """Compare a check code with the waiting login's, and use that one up.

    Args:
        check_code: The code from the pasted address.

    Returns:
        True when they are the same. The saved one is then deleted, so it can
        never be accepted again, whatever happens next.

    Raises:
        SetupError: If no login is waiting.
    """
    waiting = None
    try:
        waiting = credentials.read_secret(LOGIN_STATE_SECRET_NAME, ENABLE_BANKING_LABEL)
    except credentials.MissingSecretError:
        pass
    if waiting is None:
        raise SetupError(NO_LOGIN_MESSAGE)
    if not waiting.matches(check_code):
        return False
    credentials.delete_secret(LOGIN_STATE_SECRET_NAME)
    return True


def _one_time_code(pasted_address: str) -> credentials.Secret:
    """Check a pasted address and take the one-time code out of it.

    Args:
        pasted_address: What was pasted.

    Returns:
        The code, already wrapped so it cannot be printed.

    Raises:
        SetupError: If the text is not a return address, belongs to another
            login, or says the login was cancelled.
    """
    values = _read_pasted_address(pasted_address)
    if "state" not in values:
        raise SetupError(NOT_A_RETURN_ADDRESS_MESSAGE)
    if not _check_code_is_right(values["state"]):
        raise SetupError(OTHER_LOGIN_MESSAGE)
    # The bank's own explanation (`error_description`) is never read.
    if "error" in values or not values.get("code"):
        raise SetupError(LOGIN_CANCELLED_MESSAGE)
    return credentials.Secret(values["code"])


def finish_login(
    connection: sqlite3.Connection,
    pasted_address: str,
    now: datetime.datetime | None = None,
    transport: Callable[[web.ServiceRequest], str] | None = None,
) -> consents.BankConsent:
    """Finish a bank login from the address the browser ended up on.

    Args:
        connection: An open connection from `db.connect()`.
        pasted_address: What the owner pasted. It is dropped when this returns.
        now: The current time; tests pass a fixed one.
        transport: What sends the request; tests pass a fake.

    Returns:
        The saved permission.

    Raises:
        SetupError: If anything is not right. Nothing is saved then, and an
            earlier permission stays as it was.
        credentials.UnsafeSecretError: If a secret is open to other users.
    """
    signing_key = _signing_key_or_refuse()
    request = web.ServiceRequest(
        service=ENABLE_BANKING_LABEL,
        base_url=API_ADDRESS,
        path="/sessions",
        method="POST",
        signing_key=signing_key,
        # The code travels in the body: an address could end up in a log.
        json_body={"code": _one_time_code(pasted_address)},
    )
    moment = now if now is not None else datetime.datetime.now().astimezone()
    text, failure, _ = _send(_client(connection, moment, transport), request)
    if text is None:
        raise SetupError(failure)

    session = _read_or_refuse(enable_banking_reply.read_session, text)
    if not session.accounts:
        raise SetupError(NO_ACCOUNTS_MESSAGE)
    return consents.save_consent(
        connection,
        session.bank_name,
        session.country,
        session.valid_until,
        list(session.accounts),
        moment,
    )
