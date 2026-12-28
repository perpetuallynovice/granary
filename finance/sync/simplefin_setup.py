"""Connect the app to SimpleFIN once: read the setup token, claim it, save the result.

This is the only moment a SimpleFIN secret enters the app, so it is kept small
and careful. A beginner's guide to the words used here:

* **Setup token**: the text the user copies from SimpleFIN's site. It is *Base64*
  (a way of writing any text using only letters, digits, `+`, `/` and `=`) of
  a one-time *claim address* such as
  `https://beta-bridge.simplefin.org/simplefin/claim/<code>`.
* **Claim**: sending one `POST` request to the claim address. SimpleFIN
  answers ONCE with the access address; a second claim of the same token is
  refused with HTTP 403.
* **Access address**: an HTTPS address on SimpleFIN's site whose user part
  holds a username and a password (written `username:password@` just before
  the host name), ending in `/simplefin`. The
  username and password inside it are the real secret: anyone holding it can
  read the bank data. It is saved in the secrets folder (via
  `credentials.save_secret`) and never shown, stored in the database, or put
  in a message.

How Connect stays safe:

1. The token is checked BEFORE anything is sent: it must decode to an HTTPS
   address on one of SimpleFIN's own two host names (exact match, no port, no
   user part) whose path starts with `/simplefin/claim/`.
2. The claim is sent through a `ServiceClient`, so it counts against
   SimpleFIN's 24 requests a day like every other request, and the claim
   address travels wrapped in a `Secret`.
3. The reply must itself be an acceptable access address before it is saved.
   An older saved address is replaced only then.

Every message here is fixed text. A `SetupError` is always raised OUTSIDE an
`except` block: Python links an error raised inside one to the error being
handled (its `__context__`), and that earlier error could hold a token.
"""

import base64
import binascii
import datetime
import sqlite3
import urllib.parse
from collections.abc import Callable

from finance import credentials, sync_rows, web
from finance.sync import reasons, records
from finance.sync.providers import Provider, RequestLimitReached, ServiceClient

SIMPLEFIN_LABEL = "SimpleFIN"

# SimpleFIN's own host names. The protocol names the first; the
# developer guide and the demo use the second. Matched exactly, never as "ends
# with", so `bridge.simplefin.org.evil.example` is refused.
SIMPLEFIN_HOSTS = ("beta-bridge.simplefin.org", "bridge.simplefin.org")
REQUIRED_SCHEME = "https"
CLAIM_PATH_START = "/simplefin/claim/"
ACCESS_PATH_START = "/simplefin"

# The secrets' file names in the secrets folder.
ACCESS_SECRET_NAME = "simplefin_access_url"
DEMO_ACCESS_SECRET_NAME = "simplefin_demo_access_url"

# SimpleFIN answers a used or unknown setup token with HTTP 403.
HTTP_TOKEN_USED = 403

# SimpleFIN asks for at most 24 requests a day, counted for every purpose
# (Connect included). `simplefin.py` uses the same number for syncs.
DAILY_REQUEST_LIMIT = 24

NOT_A_TOKEN_MESSAGE = "This is not a SimpleFIN setup token."
NOT_SIMPLEFIN_MESSAGE = "This setup token does not point to SimpleFIN."
BAD_ACCESS_ADDRESS_MESSAGE = (
    "SimpleFIN sent back an access address the app does not accept. Nothing was saved."
)
TOKEN_USED_MESSAGE = (
    "This setup token was already used (or is unknown). "
    "Make a new one on SimpleFIN's site."
)
LIMIT_REACHED_MESSAGE = (
    "SimpleFIN's daily request limit is reached; try again after {time}."
)


class SetupError(Exception):
    """Connect could not finish. Its message is one of the fixed texts above.

    It never holds the token, the claim address or the access address.
    """


def _no_rows(*_arguments: object) -> dict:
    """Stand in for a `fetch` function: Connect never fetches rows.

    Returns:
        An empty answer.
    """
    return {}


# What Connect's `ServiceClient` needs to know: the service's word (for the
# request count) and its daily limit. It never fetches rows.
_CONNECT_PROVIDER = Provider(
    method=sync_rows.METHOD_SIMPLEFIN,
    daily_request_limit=DAILY_REQUEST_LIMIT,
    fetch=_no_rows,
)


def _decode_token(token_text: str) -> str | None:
    """Turn a pasted setup token into the text it encodes.

    Args:
        token_text: What was pasted. Spaces and line breaks anywhere are
            ignored (Base64 never contains them; a copied token may wrap).

    Returns:
        The decoded text, or None when it is not Base64 of UTF-8 text.
        `validate=True` makes stray characters an error instead of quietly
        skipping them.
    """
    compact = "".join(token_text.split())
    if not compact:
        return None
    try:
        return base64.b64decode(compact, validate=True).decode("utf-8")
    except binascii.Error, UnicodeDecodeError:
        return None


def _split(address: str) -> urllib.parse.SplitResult | None:
    """Split an address into its parts (scheme, host, path, ...).

    Args:
        address: The address text.

    Returns:
        The parts, or None when the text cannot be split (for example an
        unclosed `[` in the host, which `urlsplit` refuses with `ValueError`).
    """
    try:
        return urllib.parse.urlsplit(address)
    except ValueError:
        return None


def _has_port(parts: urllib.parse.SplitResult) -> bool:
    """Say whether an address names a port (even a malformed one).

    Args:
        parts: The split address.

    Returns:
        True when a port is given. Reading `.port` raises `ValueError` for a
        port that is not a number; that counts as a port too.
    """
    try:
        return parts.port is not None
    except ValueError:
        return True


def _is_simplefin_address(parts: urllib.parse.SplitResult, path_start: str) -> bool:
    """Check the parts every SimpleFIN address shares.

    Args:
        parts: The split address.
        path_start: What its path must begin with.

    Returns:
        True for HTTPS, an allowed host (compared in lower case; `hostname`
        is already lower-cased), no port, and the right path.
    """
    return (
        parts.scheme == REQUIRED_SCHEME
        and parts.hostname in SIMPLEFIN_HOSTS
        and not _has_port(parts)
        and parts.path.startswith(path_start)
    )


def _is_claim_address(parts: urllib.parse.SplitResult) -> bool:
    """Check a decoded token is a SimpleFIN claim address.

    Args:
        parts: The split address.

    Returns:
        True for a SimpleFIN address with no user part and a non-empty code
        after `/simplefin/claim/`.
    """
    has_user_part = "@" in parts.netloc
    claim_code = parts.path.removeprefix(CLAIM_PATH_START)
    return (
        not has_user_part
        and bool(claim_code)
        and _is_simplefin_address(parts, CLAIM_PATH_START)
    )


def claim_address_from_token(token_text: str) -> str:
    """Read a setup token and check it points to SimpleFIN's claim address.

    Nothing is sent: this only reads the text.

    Args:
        token_text: The pasted setup token.

    Returns:
        The claim address, with its host name in lower case.

    Raises:
        SetupError: "This is not a SimpleFIN setup token." when it is not
            Base64 of text, or "This setup token does not point to
            SimpleFIN." for a wrong scheme, host, port, user part or path.
    """
    claim_address = _decode_token(token_text)
    if claim_address is None:
        raise SetupError(NOT_A_TOKEN_MESSAGE)

    parts = _split(claim_address)
    if parts is None or not _is_claim_address(parts):
        raise SetupError(NOT_SIMPLEFIN_MESSAGE)

    # Rebuild with the lower-case host (the netloc is only the host here).
    return parts._replace(netloc=parts.hostname).geturl()


def check_access_address(address: str) -> None:
    """Check that SimpleFIN's reply is an access address the app accepts.

    Args:
        address: The reply text, with surrounding whitespace removed.

    Raises:
        SetupError: With one fixed message unless the address is HTTPS,
            on an allowed host with no port, has a non-empty username AND
            password, and a path starting with `/simplefin`.
    """
    parts = _split(address)
    acceptable = (
        parts is not None
        and bool(parts.username)
        and bool(parts.password)
        and _is_simplefin_address(parts, ACCESS_PATH_START)
    )
    if not acceptable:
        raise SetupError(BAD_ACCESS_ADDRESS_MESSAGE)


def _limit_message(error: RequestLimitReached) -> str:
    """Write the "daily request limit" message with the local time to retry.

    Args:
        error: The refusal, holding when one more request fits.

    Returns:
        The message.
    """
    stored_time = records.sync_time(error.try_again_after)
    return LIMIT_REACHED_MESSAGE.format(time=reasons.format_local(stored_time))


def _claim(client: ServiceClient, claim_address: str) -> str:
    """Send the one claim request and return the reply text.

    Args:
        client: The counting client for Connect.
        claim_address: The checked claim address.

    Returns:
        SimpleFIN's reply, stripped of surrounding whitespace.

    Raises:
        SetupError: With a fixed message for a used token (403), any other
            failed request (`ServiceError`'s own fixed message), or the daily
            limit. Raised after the `except` blocks, so nothing is linked.
    """
    request = web.ServiceRequest(
        service=SIMPLEFIN_LABEL,
        base_url=credentials.Secret(claim_address),
        method="POST",
    )
    failure_message = None
    try:
        return client.send(request).strip()
    except RequestLimitReached as error:
        failure_message = _limit_message(error)
    except web.ServiceError as error:
        failure_message = str(error)
        if error.status_code == HTTP_TOKEN_USED:
            failure_message = TOKEN_USED_MESSAGE
    raise SetupError(failure_message)


def connect(
    connection: sqlite3.Connection,
    token_text: str,
    now: datetime.datetime | None = None,
    transport: Callable[[web.ServiceRequest], str] | None = None,
) -> None:
    """Claim a setup token and save the access address SimpleFIN returns.

    Args:
        connection: An open connection from `db.connect()` (for the request
            count only; nothing secret is written to the database).
        token_text: The pasted setup token.
        now: The current time; tests pass a fixed one.
        transport: What sends the request; tests pass a fake. Left out, the
            real `web.send_service_request`.

    Raises:
        SetupError: With a fixed message when the token, the request or the
            reply is not right. A saved address is then left as it was.
        credentials.UnsafeSecretError: If the secrets folder is open to other
            users (its message names the path and the fix, never a secret).
    """
    claim_address = claim_address_from_token(token_text)

    moment = now if now is not None else datetime.datetime.now().astimezone()
    client = ServiceClient(
        connection,
        None,
        _CONNECT_PROVIDER,
        moment,
        transport,
        purpose=records.PURPOSE_CONNECT,
    )
    access_address = _claim(client, claim_address)

    # Only an address that passes its check replaces the saved one.
    check_access_address(access_address)
    credentials.save_secret(ACCESS_SECRET_NAME, access_address)


def is_connected() -> bool:
    """Say whether a SimpleFIN access address is saved.

    Returns:
        True when the secret can be read; False when it is not saved yet.

    Raises:
        credentials.UnsafeSecretError: If the secret file or folder can be
            read by other users. The Connections page shows its message, which names
            the path and the `chmod` command to run.
    """
    try:
        credentials.read_secret(ACCESS_SECRET_NAME, SIMPLEFIN_LABEL)
    except credentials.MissingSecretError:
        return False
    return True
