"""The fixed list of reasons a sync skipped or stopped an account.

Every account in a sync run ends as `done`, `skipped` or `stopped`. A skipped
or stopped account carries a *reason code* (a short word such as
`consent_expired`) taken from `REASON_TEXT`. The code is what gets stored; the
sentence shown to a person is made from it by `describe`.

Why reasons come from a fixed list: a service's own error text might contain
an address or a token. Storing only our own codes means a run record can never
hold anything a service said.
"""

import datetime

from finance import web

# Who or what started a run. These words must equal the CHECK list of
# `sync_runs.started_by` in `schema.sql` (a test checks).
STARTED_BY_BUTTON = "button"
STARTED_BY_STARTUP = "startup"
STARTED_BY_DAILY = "daily"

STARTED_BY_LABELS = {
    STARTED_BY_BUTTON: "Sync button",
    STARTED_BY_STARTUP: "when the app opened",
    STARTED_BY_DAILY: "daily job",
}

# How one account ended in a run. These must equal the CHECK list of
# `sync_run_accounts.outcome`.
OUTCOME_DONE = "done"
OUTCOME_SKIPPED = "skipped"
OUTCOME_STOPPED = "stopped"

# The codes the runner writes itself (a service's reader adds the others, such
# as `consent_expired`, by returning them).
REASON_RECENTLY_SYNCED = "recently_synced"
REASON_AUTOMATIC_SYNC_OFF = "automatic_sync_off"
REASON_NO_READER = "no_reader"
REASON_NOT_SET_UP = "not_set_up"
REASON_UNSAFE_SECRET = "unsafe_secret"
REASON_CONSENT_EXPIRED = "consent_expired"
REASON_ACCOUNT_NOT_IN_REPLY = "account_not_in_reply"
REASON_REPLY_REFUSED = "reply_refused"
REASON_REQUEST_LIMIT_REACHED = "request_limit_reached"
REASON_UNEXPECTED_ERROR = "unexpected_error"

# Codes for SimpleFIN's situations. Each one
# replaces something SimpleFIN said, so its own words are never stored:
# * `bank_login_needed`: a `con.auth` error; one bank connection needs its
#   login again on SimpleFIN's site.
# * `access_turned_off`: HTTP 403 or a `gen.auth` error; the access address
#   was turned off, so the app must be connected again.
# * `subscription_needs_attention`: HTTP 402; SimpleFIN wants payment.
# * `bank_try_later`: another `con.*` or an `act.*` error; the bank could not
#   be read this time, and the next sync simply tries again.
# * `sign_mismatch` and `sign_unchecked`: the sign check found
#   more disagreeing than agreeing rows, or not enough matching rows yet.
REASON_BANK_LOGIN_NEEDED = "bank_login_needed"
REASON_ACCESS_TURNED_OFF = "access_turned_off"
REASON_SUBSCRIPTION_NEEDS_ATTENTION = "subscription_needs_attention"
REASON_BANK_TRY_LATER = "bank_try_later"
REASON_SIGN_MISMATCH = "sign_mismatch"
REASON_SIGN_UNCHECKED = "sign_unchecked"

# Codes for Enable Banking's situations:
# * `history_too_short`: the bank cannot go back as far as the app asked.
# * `bank_pause`: the bank had too many visits today and wants a pause.
# * `no_lasting_reference`: a booked row came without the bank's own lasting
#   number, so nothing would stop the same purchase being stored twice.
# * `bank_asked_recently`: an automatic sync left the account alone, because many
#   banks allow only about 4 visits a day without a person there.
# * `bad_key`: the saved private key cannot sign. `web.py` finds that out, so
#   its sentence is one of `web.SERVICE_ERROR_MESSAGES`.
REASON_HISTORY_TOO_SHORT = "history_too_short"
REASON_BANK_PAUSE = "bank_pause"
REASON_NO_LASTING_REFERENCE = "no_lasting_reference"
REASON_BANK_ASKED_RECENTLY = "bank_asked_recently"
REASON_STOPPED_PART_WAY = "stopped_part_way"
REASON_BAD_KEY = web.KIND_BAD_KEY

# Code -> sentence. `{service}` is filled with the service's label and
# `{time}` with "after <local time>" or "later". The nine failure kinds of
# `web.ServiceError` reuse its own fixed messages, so the two lists can never
# disagree.
REASON_TEXT = {
    REASON_RECENTLY_SYNCED: "Synced less than an hour ago.",
    REASON_AUTOMATIC_SYNC_OFF: "Automatic sync is off for this account.",
    REASON_NO_READER: "The app cannot sync from {service} yet.",
    REASON_NOT_SET_UP: "{service} is not set up yet.",
    REASON_UNSAFE_SECRET: (
        "The {service} secret file can be read by other users; "
        "fix its permissions (see docs/SETUP.md)."
    ),
    REASON_CONSENT_EXPIRED: (
        "The bank permission for {service} has run out. Renew it under"
        " Data Management > Connections."
    ),
    REASON_ACCOUNT_NOT_IN_REPLY: (
        "{service} did not return this account; link it again."
    ),
    REASON_REPLY_REFUSED: (
        "{service}'s reply was refused (wrong shape). Nothing was stored."
    ),
    REASON_REQUEST_LIMIT_REACHED: (
        "Request limit reached for {service}; try again {time}."
    ),
    REASON_UNEXPECTED_ERROR: (
        "Something went wrong in the app while syncing. "
        "Try again; if it repeats, tell Claude Code."
    ),
    REASON_BANK_LOGIN_NEEDED: "Log in to this bank again on {service}'s site.",
    REASON_ACCESS_TURNED_OFF: (
        "{service} access was turned off. Connect again under"
        " Data Management > Connections."
    ),
    REASON_SUBSCRIPTION_NEEDS_ATTENTION: (
        "The {service} subscription needs attention; "
        "check your account on {service}'s site."
    ),
    REASON_BANK_TRY_LATER: (
        "{service} could not read this account just now. The next sync tries again."
    ),
    REASON_SIGN_MISMATCH: (
        "{service}'s signs do not match your CSV for this account. Nothing was stored."
    ),
    REASON_SIGN_UNCHECKED: (
        "Upload a recent CSV for this account so {service}'s signs can be checked "
        "(3 matching transactions are needed). Nothing was stored."
    ),
    REASON_HISTORY_TOO_SHORT: (
        "The bank does not go back as far as the app asked. "
        "Upload a CSV for this account to fill the gap. Nothing was stored."
    ),
    REASON_BANK_PAUSE: (
        "The bank had too many visits today and wants a pause. "
        "Automatic syncs leave it alone for 6 hours."
    ),
    REASON_NO_LASTING_REFERENCE: (
        "Rows refused: the bank sent booked rows without a lasting reference "
        "number, so the same purchase could be counted twice. Nothing was "
        "stored. Keep uploading this account's CSV."
    ),
    REASON_BANK_ASKED_RECENTLY: (
        "The bank was asked less than 6 hours ago, so this automatic sync left "
        "it alone. The Sync button asks at any time."
    ),
    REASON_STOPPED_PART_WAY: (
        "The bank answered, but then the connection broke or the app's daily "
        "request limit was reached. No rows were stored; a later sync asks again."
    ),
    **web.SERVICE_ERROR_MESSAGES,
}

# Stops where nothing reached the bank, so they do not count as a visit to it.
# `account_not_in_reply` is here because the Enable Banking
# reader gives it when no permission covers the account, and then sends nothing.
NOTHING_ASKED_REASONS = (
    REASON_NOT_SET_UP,
    REASON_UNSAFE_SECRET,
    REASON_BAD_KEY,
    REASON_CONSENT_EXPIRED,
    REASON_ACCOUNT_NOT_IN_REPLY,
    REASON_REQUEST_LIMIT_REACHED,
    REASON_NO_READER,
    web.KIND_UNREACHABLE,
    web.KIND_NOT_SECURE,
)

# Shown when a text needs a time and none is known.
UNKNOWN_TIME_TEXT = "later"


def format_local(utc_text: str) -> str:
    """Show a stored UTC time (from `records.sync_time`) in local time.

    Args:
        utc_text: ISO text with an offset, such as `2026-12-16T05:30:00+00:00`.

    Returns:
        Local time for people, such as `16 Dec 2026 06:30`.
    """
    moment = datetime.datetime.fromisoformat(utc_text).astimezone()
    return moment.strftime("%d %b %Y %H:%M")


def describe(
    reason: str, service_label: str, try_again_after: str | None = None
) -> str:
    """Write the sentence for a reason code.

    Args:
        reason: A key of `REASON_TEXT`.
        service_label: The service's label, such as "SimpleFIN".
        try_again_after: A stored UTC time, used by `request_limit_reached`.

    Returns:
        The sentence to show.

    Raises:
        ValueError: If the code is not in the list.
    """
    if reason not in REASON_TEXT:
        raise ValueError(f"unknown sync reason: {reason!r}")

    time_text = UNKNOWN_TIME_TEXT
    if try_again_after is not None:
        time_text = f"after {format_local(try_again_after)}"
    return REASON_TEXT[reason].format(service=service_label, time=time_text)


def reason_for_service_error(error: web.ServiceError) -> str:
    """Pick the reason code for a failed service request.

    Args:
        error: The error raised by `web.send_service_request`.

    Returns:
        The error's kind, which is also a key of `REASON_TEXT`.

    Raises:
        ValueError: If the kind is not in the list.
    """
    if error.kind not in REASON_TEXT:
        raise ValueError(f"unknown service error kind: {error.kind!r}")
    return error.kind
