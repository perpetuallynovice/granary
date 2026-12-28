"""The only code in the app that reaches the internet (apart from `geopy`).

Who calls it, and what each caller sends (constitution, PRIVACY):

* `finance/fx.py` asks Frankfurter for exchange rates. It sends two dates and
  one currency code, never an amount, an account or a description. It asks when
  somebody presses "Get exchange rates", after a file was loaded, and once at the
  end of a bank sync, which can also start by itself.
* Bank-data services (SimpleFIN Bridge and Enable Banking) are reached through
  `send_service_request`, the one function that sends a secret. A bank-data
  service is sent only its own credentials, the account IDs it issued, date
  ranges and page markers, and, to start and finish a bank login, the few
  items the constitution lists. Its requests also run at start-up and from
  the daily job (constitution, PRIVACY: automatic bank syncing), always
  through `finance/sync/`.

`docs/PRIVACY.md` says the same for the people who use the app.

Keeping every networking import in this one file lets a test prove that no
other file can reach the internet. This file also holds the helpers that
decide what a failure means, so callers never need `urllib.error` themselves.

Why service requests have their own rules: a bank-data request carries a
secret (a password inside an address, or a token). So `send_service_request`
sends only over HTTPS with certificate checks on, refuses to follow a redirect
(urllib would copy the secret to the new address), and turns every failure
into a `ServiceError` that holds only the service name, a kind and an HTTP
code. It does NOT keep the original error: urllib's errors carry the full
address, password included, and Python would print it in a traceback.

Enable Banking has no password. Instead, every request carries a *signed pass*:
a short text saying who asks and until when, signed with the application's
private key. The service checks the signature with the matching public key, so
the private key itself is never sent. The format is a standard one called JWT
(JSON Web Token), signed the "RS256" way. A pass works for five minutes only,
and each request gets a new one.

A beginner's note: an *HTTP status code* is the number a web server sends
back. 404 means "I don't know that address", 429 means "too many requests",
and 5xx (500 to 599) means "the server itself is having trouble".
"""

import base64
import http.client
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from finance.app_name import USER_AGENT
from finance.credentials import Secret

FETCH_TIMEOUT_SECONDS = 10

# The HTTP status codes that mean "stop asking for now".
HTTP_TOO_MANY_REQUESTS = 429
HTTP_NOT_FOUND = 404
HTTP_SERVER_ERROR_FIRST = 500

# The errors that mean "this could not be fetched right now". Anything else
# is a bug and is allowed to show.
FETCH_ERRORS = (
    urllib.error.URLError,
    TimeoutError,
    ConnectionError,
    http.client.HTTPException,
)


def download_text(url: str) -> str:
    """Download a web address as text.

    The only thing sent besides the address is a plain `User-Agent` name.

    Args:
        url: The full address to fetch.

    Returns:
        The reply body as text.

    Raises:
        urllib.error.URLError: If the service cannot be reached or says no.
            (`HTTPError`, which has a `.code`, is a kind of `URLError`.)
        TimeoutError: If it takes longer than `FETCH_TIMEOUT_SECONDS`.
    """
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as reply:
        return reply.read().decode("utf-8")


# --- Bank-data services -----------------------------------------------------

# Bank services are slower than a rates lookup. The start-up sync runs in the
# background, so a long wait never delays a page.
SERVICE_TIMEOUT_SECONDS = 60

HTTP_REFUSED_CODES = (401, 403)
HTTP_SERVER_ERROR_LAST = 599

# The kinds of failure a service request can end in.
KIND_REFUSED = "refused"
KIND_NOT_FOUND = "not_found"
KIND_TOO_MANY_REQUESTS = "too_many_requests"
KIND_SERVICE_TROUBLE = "service_trouble"
KIND_UNEXPECTED_ANSWER = "unexpected_answer"
KIND_UNREACHABLE = "unreachable"
KIND_TIMED_OUT = "timed_out"
KIND_NOT_SECURE = "not_secure"
KIND_BAD_KEY = "bad_key"

# The words shown for each kind. `{service}` is filled with the service's
# label (for example "SimpleFIN"). These are fixed texts: a failure message is
# never built from anything the service or the network said, because that
# could contain an address or a token. `ServiceError` adds the HTTP code.
SERVICE_ERROR_MESSAGES = {
    KIND_REFUSED: "{service} refused the request",
    KIND_NOT_FOUND: "{service} did not find what was asked for",
    KIND_TOO_MANY_REQUESTS: "{service} asked us to slow down",
    KIND_SERVICE_TROUBLE: "{service} is having trouble",
    KIND_UNEXPECTED_ANSWER: "{service} gave an answer the app does not expect",
    KIND_UNREACHABLE: "Could not reach {service}",
    KIND_TIMED_OUT: "{service} took too long to answer",
    KIND_NOT_SECURE: "Could not make a secure connection to {service}",
    KIND_BAD_KEY: "The {service} key cannot be used",
}

# What a signed pass says (Enable Banking's reference, "JWT format").
PASS_ALGORITHM = "RS256"
PASS_ISSUER = "enablebanking.com"
PASS_AUDIENCE = "api.enablebanking.com"
PASS_LIFE_SECONDS = 5 * 60

# How much of an error reply is read when looking for its error word.
ERROR_BODY_LIMIT_BYTES = 64 * 1024


@dataclass(frozen=True)
class SigningKey:
    """What a signed pass is made from.

    Attributes:
        application_id: The ID the service gave the registered application.
        private_key: The application's private key, as the text of a PEM file
            (the usual text form of a key).
    """

    application_id: Secret
    private_key: Secret


@dataclass(frozen=True)
class ServiceRequest:
    """One request to a bank-data service.

    Attributes:
        service: The label used in messages, such as "SimpleFIN".
        base_url: The service's address. A `Secret` when it holds a password
            (SimpleFIN's access address), plain text otherwise.
        path: Added to the end of the base address, such as "/accounts".
        query: Query values, URL-encoded onto the address.
        method: "GET" or "POST".
        bearer_token: A token sent as `Authorization: Bearer ...`, or None.
        signing_key: What to sign a pass with; the pass is then sent as the
            bearer token. None for a service without one.
        json_body: What a POST sends, written as JSON. A top-level value may be
            a `Secret`. None sends an empty body.
        known_error_codes: The service's own error words the caller wants to
            be told about. Any other word in an error reply is dropped.
    """

    service: str
    base_url: Secret | str
    path: str = ""
    query: dict[str, str] = field(default_factory=dict)
    method: str = "GET"
    bearer_token: Secret | None = None
    signing_key: SigningKey | None = None
    json_body: dict | None = None
    known_error_codes: frozenset[str] = frozenset()


class ServiceError(Exception):
    """A request to a bank-data service failed.

    It holds only safe facts: the service label, the kind of failure and the
    HTTP code (None when there was no answer). Nothing the network or the
    service said is kept, except an error word the caller already knew.

    Attributes:
        service: The service's label.
        kind: One of the `KIND_*` words.
        status_code: The HTTP code, or None.
        service_code: One of the request's `known_error_codes`, or None. It is
            not part of the message.
    """

    def __init__(
        self,
        service: str,
        kind: str,
        status_code: int | None,
        service_code: str | None = None,
    ) -> None:
        """Build the error and its fixed message.

        Args:
            service: The service's label.
            kind: One of the `KIND_*` words.
            status_code: The HTTP code, or None.
            service_code: The known error word in the reply, or None.
        """
        message = SERVICE_ERROR_MESSAGES[kind].format(service=service)
        if status_code is not None:
            message = f"{message} ({status_code})"
        super().__init__(message)
        self.service = service
        self.kind = kind
        self.status_code = status_code
        self.service_code = service_code


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect handler that refuses to follow any redirect.

    A *redirect* is a reply that says "go to this other address instead".
    urllib follows them and copies the request's headers, the password
    included, to the new address. A bank-data service has no reason to
    redirect, so we stop instead.
    """

    def redirect_request(self, *arguments: object, **keywords: object) -> None:
        """Say "no redirect"; urllib then reports the 3xx reply as an error."""
        return None


def _make_ssl_context() -> ssl.SSLContext:
    """Build the connection settings with certificate checks switched on.

    Returns:
        A context that checks the server's certificate and host name.
    """
    return ssl.create_default_context()


def _build_opener() -> urllib.request.OpenerDirector:
    """Build the object that opens addresses for service requests.

    Tests replace this function so no request reaches the network.

    Returns:
        An opener with certificate checks on and redirects refused.
    """
    https_handler = urllib.request.HTTPSHandler(context=_make_ssl_context())
    return urllib.request.build_opener(https_handler, _NoRedirects())


def _split_user_from_address(address: str) -> tuple[str, str | None]:
    """Take a `user:password@` part off an address.

    urllib does not use that part by itself, so it is sent as an
    `Authorization: Basic` header instead (*Basic authentication* is the
    standard way to send a username and password with a request).

    Args:
        address: A full address, possibly with `user:password@host`.

    Returns:
        The address without the user part, and the header value
        ("Basic ...") or None when the address had no user part.
    """
    parts = urllib.parse.urlsplit(address)
    user_info, separator, host = parts.netloc.rpartition("@")
    if not separator:
        return address, None

    user_text, _, password_text = user_info.partition(":")
    credentials_text = (
        f"{urllib.parse.unquote(user_text)}:{urllib.parse.unquote(password_text)}"
    )
    encoded = base64.b64encode(credentials_text.encode("utf-8")).decode("ascii")
    clean_address = urllib.parse.urlunsplit(parts._replace(netloc=host))
    return clean_address, f"Basic {encoded}"


def _classify_http_code(code: int) -> str:
    """Say what kind of failure an HTTP status code is.

    Args:
        code: The HTTP status code.

    Returns:
        One of the `KIND_*` words.
    """
    if code in HTTP_REFUSED_CODES:
        return KIND_REFUSED
    if code == HTTP_NOT_FOUND:
        return KIND_NOT_FOUND
    if code == HTTP_TOO_MANY_REQUESTS:
        return KIND_TOO_MANY_REQUESTS
    if HTTP_SERVER_ERROR_FIRST <= code <= HTTP_SERVER_ERROR_LAST:
        return KIND_SERVICE_TROUBLE
    return KIND_UNEXPECTED_ANSWER


def _load_private_key(key_text: Secret) -> rsa.RSAPrivateKey | None:
    """Read a private key out of its text.

    Args:
        key_text: The text of a key file.

    Returns:
        The key, or None when the text is not an RSA private key (a public key,
        a key locked with a password, another kind of key, or no key at all).
        The library's own error is dropped: it could quote part of the text.
    """
    try:
        key = serialization.load_pem_private_key(
            key_text.reveal().encode("utf-8"), password=None
        )
    except ValueError, TypeError, UnsupportedAlgorithm:
        return None
    return key if isinstance(key, rsa.RSAPrivateKey) else None


def _make_signed_pass(signing_key: SigningKey) -> str | None:
    """Write a pass that says who is asking, signed with the private key.

    Args:
        signing_key: The application's ID and private key.

    Returns:
        The signed pass, or None when the key cannot sign.
    """
    private_key = _load_private_key(signing_key.private_key)
    if private_key is None:
        return None
    issued_at = int(time.time())
    content = {
        "iss": PASS_ISSUER,
        "aud": PASS_AUDIENCE,
        "iat": issued_at,
        "exp": issued_at + PASS_LIFE_SECONDS,
    }
    try:
        return jwt.encode(
            content,
            private_key,
            algorithm=PASS_ALGORITHM,
            # `typ` (JWT) and `alg` (RS256) are added by the library.
            headers={"kid": signing_key.application_id.reveal()},
        )
    # A key too short to sign with raises one of these.
    except ValueError, jwt.PyJWTError:
        return None


def is_usable_key(signing_key: SigningKey) -> bool:
    """Say whether a key can sign a pass, without sending anything.

    Args:
        signing_key: The application's ID and private key.

    Returns:
        True when signing works.
    """
    return _make_signed_pass(signing_key) is not None


def _authorization_header(request: ServiceRequest) -> str | None:
    """Build the `Authorization: Bearer ...` value a request asks for.

    Args:
        request: The request to send.

    Returns:
        The header's value, or None when the request has no token and no key.

    Raises:
        ServiceError: With kind "bad_key" if the key cannot sign.
    """
    if request.signing_key is not None:
        signed_pass = _make_signed_pass(request.signing_key)
        if signed_pass is None:
            raise ServiceError(request.service, KIND_BAD_KEY, None)
        return f"Bearer {signed_pass}"
    if request.bearer_token is not None:
        return f"Bearer {request.bearer_token.reveal()}"
    return None


def _body_bytes(request: ServiceRequest) -> bytes | None:
    """Write the body a request sends.

    Args:
        request: The request to send.

    Returns:
        None for a GET, the JSON text for a POST that has a `json_body`, or an
        empty body for a POST without one.
    """
    if request.method != "POST":
        return None
    if request.json_body is None:
        return b""
    plain_values = {
        name: value.reveal() if isinstance(value, Secret) else value
        for name, value in request.json_body.items()
    }
    return json.dumps(plain_values).encode("utf-8")


def _build_urllib_request(request: ServiceRequest) -> urllib.request.Request:
    """Turn a `ServiceRequest` into the object urllib sends.

    Only this function and the helpers above read a secret's real text.

    Args:
        request: The request to send.

    Returns:
        The urllib request, with the address, query and authorization header.

    Raises:
        ServiceError: With kind "not_secure" if the address is not HTTPS, or
            "bad_key" if a pass cannot be signed.
    """
    base_address = request.base_url
    if isinstance(base_address, Secret):
        base_address = base_address.reveal()
    if not base_address.lower().startswith("https://"):
        raise ServiceError(request.service, KIND_NOT_SECURE, None)

    clean_address, basic_header = _split_user_from_address(base_address)
    full_address = clean_address + request.path
    if request.query:
        full_address += "?" + urllib.parse.urlencode(request.query)

    headers = {"User-Agent": USER_AGENT}
    if basic_header is not None:
        headers["Authorization"] = basic_header
    bearer_header = _authorization_header(request)
    if bearer_header is not None:
        headers["Authorization"] = bearer_header
    if request.json_body is not None:
        headers["Content-Type"] = "application/json"

    return urllib.request.Request(
        full_address,
        data=_body_bytes(request),
        headers=headers,
        method=request.method,
    )


def _kind_of_url_error(error: urllib.error.URLError) -> str:
    """Say what a `URLError` (a connection problem) means.

    Args:
        error: The error caught while opening the address.

    Returns:
        One of the `KIND_*` words.
    """
    if isinstance(error.reason, ssl.SSLError):
        return KIND_NOT_SECURE
    if isinstance(error.reason, TimeoutError):
        return KIND_TIMED_OUT
    return KIND_UNREACHABLE


def _known_error_word(
    error: urllib.error.HTTPError, known_error_codes: frozenset[str]
) -> str | None:
    """Look for one of the caller's error words in an error reply.

    Enable Banking answers a failure with JSON such as `{"error":
    "EXPIRED_SESSION", "message": "..."}`. Only the `error` word is looked at,
    and only a word the caller listed gets out of this function: the message,
    and any word the app does not know, could hold anything.

    Args:
        error: The HTTP error, whose body has not been read yet.
        known_error_codes: The words the caller listed.

    Returns:
        The word, or None.
    """
    if not known_error_codes:
        return None
    try:
        reply = json.loads(error.read(ERROR_BODY_LIMIT_BYTES))
    # OSError covers a connection that broke; ValueError text that is not JSON.
    except OSError, http.client.HTTPException, ValueError:
        return None
    word = reply.get("error") if isinstance(reply, dict) else None
    if isinstance(word, str) and word in known_error_codes:
        return word
    return None


@dataclass(frozen=True)
class _Outcome:
    """How opening an address went, in plain words only.

    Attributes:
        reply_text: The reply, or None after a failure.
        failure_kind: One of the `KIND_*` words, or None on success.
        status_code: The HTTP code of a failure, or None.
        service_code: A known error word from a failure, or None.
    """

    reply_text: str | None = None
    failure_kind: str | None = None
    status_code: int | None = None
    service_code: str | None = None


def _open_and_read(
    urllib_request: urllib.request.Request, known_error_codes: frozenset[str]
) -> _Outcome:
    """Open the address and read the reply, noting any failure as plain words.

    The `except` blocks below only NOTE what went wrong (a kind and a code).
    They never keep the error itself, so the caller can raise a fresh
    `ServiceError` with nothing attached (see the module docstring).

    Args:
        urllib_request: The request from `_build_urllib_request`.
        known_error_codes: The service's error words the caller listed.

    Returns:
        The reply, or what went wrong.
    """
    try:
        with _build_opener().open(
            urllib_request, timeout=SERVICE_TIMEOUT_SECONDS
        ) as reply:
            return _Outcome(reply_text=reply.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        code = error.code
        word = _known_error_word(error, known_error_codes)
        error.close()
        return _Outcome(
            failure_kind=_classify_http_code(code), status_code=code, service_code=word
        )
    except urllib.error.URLError as error:
        return _Outcome(failure_kind=_kind_of_url_error(error))
    except TimeoutError:
        return _Outcome(failure_kind=KIND_TIMED_OUT)
    except ssl.SSLError:
        return _Outcome(failure_kind=KIND_NOT_SECURE)
    except ConnectionError:
        return _Outcome(failure_kind=KIND_UNREACHABLE)
    except http.client.HTTPException, UnicodeDecodeError:
        return _Outcome(failure_kind=KIND_UNEXPECTED_ANSWER)


def send_service_request(request: ServiceRequest) -> str:
    """Send one request to a bank-data service and return its reply text.

    The reply is never printed or logged here; the caller (a reader in
    `finance/sync/`) checks it before storing anything.

    Args:
        request: What to send.

    Returns:
        The reply body as text.

    Raises:
        ServiceError: For every failure, with no earlier error attached
            (`__context__` and `__cause__` are None).
    """
    urllib_request = _build_urllib_request(request)
    outcome = _open_and_read(urllib_request, request.known_error_codes)

    # Raised here, outside any `except` block, so Python attaches nothing.
    if outcome.reply_text is None:
        raise ServiceError(
            request.service,
            outcome.failure_kind or KIND_UNEXPECTED_ANSWER,
            outcome.status_code,
            outcome.service_code,
        )
    return outcome.reply_text
