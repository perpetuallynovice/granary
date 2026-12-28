"""Tests for the bank-data part of finance/web.py (send_service_request).

No request ever reaches the network: each test replaces the module's
`_build_opener` with a fake opener. Every address, password and token here is
invented (`bank.invalid` is a name that can never exist).
"""

import io
import json
import ssl
import time
import traceback
import urllib.error
from collections.abc import Callable

import jwt
import pytest
from enable_banking_replies import (
    INVENTED_APPLICATION_ID,
    locked_key_text,
    other_kind_of_key_text,
    private_key_text,
    public_key_text,
)

from finance import web
from finance.credentials import Secret

INVENTED_PASSWORD = "invented-password"
INVENTED_USER = "bankuser-invented"
INVENTED_HOST = "bank.invalid"
INVENTED_TOKEN = "invented-bearer-token"
SECRET_ADDRESS = "https://bankuser-invented:invented-password@bank.invalid/sim"


class FakeReply:
    """A stand-in for the object `opener.open` returns."""

    def __init__(self, body: bytes) -> None:
        """Keep the body the fake reply will hand out."""
        self._body = body

    def read(self) -> bytes:
        """Give the reply body."""
        return self._body

    def __enter__(self) -> FakeReply:
        """Let the reply be used in a `with` block."""
        return self

    def __exit__(self, *arguments: object) -> None:
        """Leave the `with` block (nothing to close)."""
        return None


class FakeOpener:
    """A stand-in opener that records the request it was given."""

    def __init__(
        self, body: bytes = b"invented reply", error: BaseException | None = None
    ) -> None:
        """Set the reply body, or an error to raise instead."""
        self.body = body
        self.error = error
        self.requests: list = []
        self.timeouts: list = []

    def open(self, request: object, timeout: float) -> FakeReply:
        """Record the request, then answer or raise like a real opener."""
        self.requests.append(request)
        self.timeouts.append(timeout)
        if self.error is not None:
            raise self.error
        return FakeReply(self.body)


def use_opener(monkeypatch: pytest.MonkeyPatch, opener: FakeOpener) -> FakeOpener:
    """Helper: make `web` use the fake opener."""
    monkeypatch.setattr(web, "_build_opener", lambda: opener)
    return opener


def make_request(**changes: object) -> web.ServiceRequest:
    """Helper: an invented request to the invented service."""
    settings: dict = {"service": "SimpleFIN", "base_url": Secret(SECRET_ADDRESS)}
    settings.update(changes)
    return web.ServiceRequest(**settings)


def test_a_password_in_the_address_becomes_a_basic_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: Authorization: Basic is sent and the address has no user part."""
    opener = use_opener(monkeypatch, FakeOpener())

    reply = web.send_service_request(make_request(path="/accounts"))

    assert reply == "invented reply"
    sent = opener.requests[0]
    # base64 of "bankuser-invented:invented-password"
    assert sent.get_header("Authorization") == (
        "Basic YmFua3VzZXItaW52ZW50ZWQ6aW52ZW50ZWQtcGFzc3dvcmQ="
    )
    assert sent.full_url == f"https://{INVENTED_HOST}/sim/accounts"
    assert INVENTED_PASSWORD not in sent.full_url
    assert opener.timeouts == [web.SERVICE_TIMEOUT_SECONDS]


def test_a_bearer_token_becomes_a_bearer_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: the token goes in an Authorization: Bearer header."""
    opener = use_opener(monkeypatch, FakeOpener())
    request = make_request(
        base_url=f"https://{INVENTED_HOST}", bearer_token=Secret(INVENTED_TOKEN)
    )

    web.send_service_request(request)

    sent = opener.requests[0]
    assert sent.get_header("Authorization") == f"Bearer {INVENTED_TOKEN}"
    assert sent.full_url == f"https://{INVENTED_HOST}"


def test_query_values_are_encoded_and_get_sends_no_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: the query is URL-encoded after the path; a GET has no body."""
    opener = use_opener(monkeypatch, FakeOpener())

    web.send_service_request(
        make_request(path="/accounts", query={"start-date": "1767225600", "a": "b c"})
    )

    sent = opener.requests[0]
    assert sent.full_url.endswith("/sim/accounts?start-date=1767225600&a=b+c")
    assert sent.get_method() == "GET"
    assert sent.data is None


def test_a_post_sends_an_empty_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check: POST is a POST with an empty body."""
    opener = use_opener(monkeypatch, FakeOpener())

    web.send_service_request(make_request(method="POST"))

    sent = opener.requests[0]
    assert sent.get_method() == "POST"
    assert sent.data == b""


def test_an_address_that_is_not_https_is_refused_before_connecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: http:// raises not_secure and the opener is never used."""
    opener = use_opener(monkeypatch, FakeOpener())
    request = make_request(base_url=Secret(SECRET_ADDRESS.replace("https", "http")))

    with pytest.raises(web.ServiceError) as caught:
        web.send_service_request(request)

    assert caught.value.kind == "not_secure"
    assert opener.requests == []
    assert INVENTED_PASSWORD not in str(caught.value)


def test_a_redirect_is_refused_as_an_unexpected_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: a 302 answer is not followed and becomes unexpected_answer."""
    error = urllib.error.HTTPError(SECRET_ADDRESS, 302, "Found", None, io.BytesIO())
    use_opener(monkeypatch, FakeOpener(error=error))

    with pytest.raises(web.ServiceError) as caught:
        web.send_service_request(make_request())

    assert caught.value.kind == "unexpected_answer"
    assert caught.value.status_code == 302


def test_the_real_opener_checks_certificates_and_refuses_redirects() -> None:
    """Check: the SSL context verifies, and the redirect handler returns None."""
    context = web._make_ssl_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname

    opener = web._build_opener()
    handler_types = [type(handler) for handler in opener.handlers]
    assert web._NoRedirects in handler_types
    assert web._NoRedirects().redirect_request() is None


def test_the_opener_is_built_with_the_checking_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: `_build_opener` gets its context from `_make_ssl_context`."""
    calls = []
    real_make = web._make_ssl_context

    def spy() -> ssl.SSLContext:
        calls.append(1)
        return real_make()

    monkeypatch.setattr(web, "_make_ssl_context", spy)
    web._build_opener()
    assert calls == [1]


def http_error(code: int) -> Callable[[], BaseException]:
    """Helper: build an HTTP error that carries the secret address, as urllib's do."""
    return lambda: urllib.error.HTTPError(
        SECRET_ADDRESS, code, "Invented", None, io.BytesIO(b"body")
    )


FAILURES = [
    (
        "http_403",
        http_error(403),
        "refused",
        403,
        "SimpleFIN refused the request (403)",
    ),
    (
        "http_404",
        http_error(404),
        "not_found",
        404,
        "SimpleFIN did not find what was asked for (404)",
    ),
    (
        "http_429",
        http_error(429),
        "too_many_requests",
        429,
        "SimpleFIN asked us to slow down (429)",
    ),
    (
        "http_503",
        http_error(503),
        "service_trouble",
        503,
        "SimpleFIN is having trouble (503)",
    ),
    (
        "http_400",
        http_error(400),
        "unexpected_answer",
        400,
        "SimpleFIN gave an answer the app does not expect (400)",
    ),
    (
        "no_connection",
        lambda: urllib.error.URLError(OSError(f"cannot reach {INVENTED_HOST}")),
        "unreachable",
        None,
        "Could not reach SimpleFIN",
    ),
    (
        "timeout",
        lambda: TimeoutError(f"timed out talking to {INVENTED_HOST}"),
        "timed_out",
        None,
        "SimpleFIN took too long to answer",
    ),
    (
        "url_timeout",
        lambda: urllib.error.URLError(TimeoutError(INVENTED_HOST)),
        "timed_out",
        None,
        "SimpleFIN took too long to answer",
    ),
    (
        "bad_certificate",
        lambda: urllib.error.URLError(
            ssl.SSLCertVerificationError(f"bad certificate for {INVENTED_HOST}")
        ),
        "not_secure",
        None,
        "Could not make a secure connection to SimpleFIN",
    ),
]


@pytest.mark.parametrize(
    ("make_error", "kind", "status_code", "message"),
    [case[1:] for case in FAILURES],
    ids=[case[0] for case in FAILURES],
)
def test_every_failure_is_a_safe_service_error(
    monkeypatch: pytest.MonkeyPatch,
    make_error: Callable[[], BaseException],
    kind: str,
    status_code: int | None,
    message: str,
) -> None:
    """Check: right kind, code and message; nothing chained; no secret anywhere."""
    use_opener(monkeypatch, FakeOpener(error=make_error()))
    request = make_request(bearer_token=Secret(INVENTED_TOKEN))

    with pytest.raises(web.ServiceError) as caught:
        web.send_service_request(request)

    error = caught.value
    assert error.kind == kind
    assert error.status_code == status_code
    assert str(error) == message
    assert error.__context__ is None
    assert error.__cause__ is None
    printed = "".join(traceback.format_exception(error))
    for forbidden in (
        INVENTED_PASSWORD,
        INVENTED_TOKEN,
        INVENTED_USER,
        INVENTED_HOST,
    ):
        assert forbidden not in printed


def test_a_reply_that_is_not_text_is_an_unexpected_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: bytes that are not UTF-8 raise unexpected_answer."""
    use_opener(monkeypatch, FakeOpener(body=b"\xff\xfe\x00"))

    with pytest.raises(web.ServiceError) as caught:
        web.send_service_request(make_request())

    assert caught.value.kind == "unexpected_answer"


def test_every_kind_has_a_fixed_message() -> None:
    """Check: the message table covers exactly the nine kinds."""
    assert set(web.SERVICE_ERROR_MESSAGES) == {
        "refused",
        "not_found",
        "too_many_requests",
        "service_trouble",
        "unexpected_answer",
        "unreachable",
        "timed_out",
        "not_secure",
        "bad_key",
    }


# --- the signed pass, JSON bodies and error words -------------------------------

INVENTED_CODE = "invented-one-time-code"


def signing_key(key_text: str | None = None) -> web.SigningKey:
    """Helper: an invented application ID with a key made for this test run."""
    return web.SigningKey(
        Secret(INVENTED_APPLICATION_ID), Secret(key_text or private_key_text())
    )


def signed_request(**changes: object) -> web.ServiceRequest:
    """Helper: an invented request that carries a signed pass."""
    settings: dict = {
        "service": "Enable Banking",
        "base_url": f"https://{INVENTED_HOST}",
        "signing_key": signing_key(),
    }
    settings.update(changes)
    return web.ServiceRequest(**settings)


def test_a_signed_pass_says_who_asks_and_lives_five_minutes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: the pass's header and content, and that the public key accepts it."""
    opener = use_opener(monkeypatch, FakeOpener())
    before = int(time.time())

    web.send_service_request(signed_request())

    kind, signed_pass = opener.requests[0].get_header("Authorization").split(" ")
    assert kind == "Bearer"
    assert jwt.get_unverified_header(signed_pass) == {
        "typ": "JWT",
        "alg": "RS256",
        "kid": INVENTED_APPLICATION_ID,
    }
    content = jwt.decode(
        signed_pass,
        public_key_text(),
        algorithms=["RS256"],
        audience="api.enablebanking.com",
    )
    assert set(content) == {"iss", "aud", "iat", "exp"}
    assert content["iss"] == "enablebanking.com"
    assert before <= content["iat"] <= int(time.time())
    assert content["exp"] - content["iat"] == 5 * 60


@pytest.mark.parametrize(
    "make_key_text",
    [
        lambda: "this is not a key",
        lambda: private_key_text()[:200],
        public_key_text,
        locked_key_text,
        other_kind_of_key_text,
    ],
    ids=["not a key", "cut short", "public key", "locked", "another kind"],
)
def test_a_key_that_cannot_sign_is_refused_before_connecting(
    monkeypatch: pytest.MonkeyPatch, make_key_text: Callable[[], str]
) -> None:
    """Check: bad_key, nothing sent, nothing chained, no key text anywhere."""
    opener = use_opener(monkeypatch, FakeOpener())
    key_text = make_key_text()
    assert not web.is_usable_key(signing_key(key_text))

    with pytest.raises(web.ServiceError) as caught:
        web.send_service_request(signed_request(signing_key=signing_key(key_text)))

    assert caught.value.kind == "bad_key"
    assert str(caught.value) == "The Enable Banking key cannot be used"
    assert caught.value.__context__ is None
    assert opener.requests == []
    printed = "".join(traceback.format_exception(caught.value))
    for line in (*key_text.splitlines(), INVENTED_APPLICATION_ID):
        assert line not in printed


def test_a_usable_key_is_recognised() -> None:
    """Check: the question the key command asks before saving."""
    assert web.is_usable_key(signing_key())


def test_a_json_body_is_sent_with_its_secrets_filled_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: a POST with JSON; the request itself still hides the code."""
    opener = use_opener(monkeypatch, FakeOpener())
    request = signed_request(
        method="POST", json_body={"code": Secret(INVENTED_CODE), "plain": {"a": True}}
    )

    web.send_service_request(request)

    sent = opener.requests[0]
    assert sent.get_method() == "POST"
    assert sent.get_header("Content-type") == "application/json"
    assert json.loads(sent.data) == {"code": INVENTED_CODE, "plain": {"a": True}}
    assert INVENTED_CODE not in repr(request)
    assert INVENTED_CODE not in sent.full_url


def error_reply(body: bytes, code: int = 401) -> FakeOpener:
    """Helper: an opener that answers with an HTTP error and this body."""
    return FakeOpener(
        error=urllib.error.HTTPError(
            SECRET_ADDRESS, code, "Invented", None, io.BytesIO(body)
        )
    )


KNOWN_WORDS = frozenset({"EXPIRED_SESSION"})


@pytest.mark.parametrize(
    ("body", "known", "expected"),
    [
        (b'{"error": "EXPIRED_SESSION"}', KNOWN_WORDS, "EXPIRED_SESSION"),
        (b'{"error": "PRIVATE-WORDS"}', KNOWN_WORDS, None),
        (b'{"error": ["EXPIRED_SESSION"]}', KNOWN_WORDS, None),
        (b'["EXPIRED_SESSION"]', KNOWN_WORDS, None),
        (b"PRIVATE-WORDS", KNOWN_WORDS, None),
        (b"\xff\xfe", KNOWN_WORDS, None),
        (b'{"error": "EXPIRED_SESSION"}', frozenset(), None),
    ],
)
def test_only_a_listed_error_word_is_kept(
    monkeypatch: pytest.MonkeyPatch,
    body: bytes,
    known: frozenset[str],
    expected: str | None,
) -> None:
    """Check: an unknown word, a message or odd text never gets out."""
    use_opener(monkeypatch, error_reply(body))
    request = signed_request(
        method="POST",
        json_body={"code": Secret(INVENTED_CODE)},
        known_error_codes=known,
    )

    with pytest.raises(web.ServiceError) as caught:
        web.send_service_request(request)

    error = caught.value
    assert (error.kind, error.status_code) == ("refused", 401)
    assert error.service_code == expected
    assert str(error) == "Enable Banking refused the request (401)"
    assert error.__context__ is None
    printed = "".join(traceback.format_exception(error)) + repr(vars(error))
    for forbidden in (INVENTED_CODE, "PRIVATE-WORDS", "eyJ", INVENTED_HOST):
        assert forbidden not in printed


# --- Plain downloads (exchange rates) --------------------


def test_download_text_sends_only_the_user_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: the request has the address and one User-Agent header."""
    seen = {}

    class FakeReply:
        def __enter__(self) -> FakeReply:
            return self

        def __exit__(self, *_arguments: object) -> None:
            return None

        def read(self) -> bytes:
            return b"hello"

    def fake_urlopen(request: urllib.request.Request, timeout: int) -> FakeReply:
        seen["request"] = request
        seen["timeout"] = timeout
        return FakeReply()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert web.download_text("https://example.invalid/x") == "hello"
    assert seen["request"].full_url == "https://example.invalid/x"
    assert dict(seen["request"].header_items()) == {"User-agent": web.USER_AGENT}
    assert seen["timeout"] == web.FETCH_TIMEOUT_SECONDS
