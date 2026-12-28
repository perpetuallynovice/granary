"""One bank service on the Connections page: a folded line that opens.

Closed, the card shows the service's name, a colored dot and one line saying how
it stands. Opened, it shows everything about that service. The fold is the
browser's own (`html.Details`), so no callback is needed to open it.

These functions only BUILD display pieces from values they are given. The page
reads the database and the secrets and passes the results in.
"""

from dash import html

from app import theme
from finance import data_status
from finance.sync.consents import ConsentLine

# The id of the line under a service's name, so it can be rewritten after a
# change: `state_id("simplefin")`.
STATE_ID_START = "connection-state-"

NOT_CONNECTED_TEXT = "Not connected"
NOT_SET_UP_TEXT = "Not set up"
DEBUG_TEXT = "Off in debug mode"
UNSAFE_TEXT = "Its saved secret can be read by other users"
CONNECTED_TEXT = "Connected"
NO_PERMISSION_TEXT = "no bank permission yet"
NEEDS_YOU_TEXT = "needs you"

SERVICE_NAMES = {"simplefin": "SimpleFIN", "enable_banking": "Enable Banking"}


def state_id(service: str) -> str:
    """The id of one service's state line."""
    return STATE_ID_START + service


def _linked_text(count: int) -> str:
    """Write "1 linked account" or "3 linked accounts"."""
    return "1 linked account" if count == 1 else f"{count} linked accounts"


def connected_words(linked_count: int, consent_lines: list[ConsentLine]) -> list[str]:
    """List what a connected service's state line says.

    Args:
        linked_count: How many app accounts are linked to the service.
        consent_lines: The bank permissions; empty for SimpleFIN.

    Returns:
        The parts of the line, such as "Connected", "2 linked accounts" and
        "Sparkasse permission ends 17 Jun 2027".
    """
    words = [CONNECTED_TEXT, _linked_text(linked_count)]
    for line in consent_lines:
        ending = line.until.replace("until ", "ends ", 1)
        words.append(f"{line.bank_name} permission {ending}")
    return words


def build_state(words: list[str], dot: str) -> list:
    """Build the dot and the words of a state line.

    Args:
        words: The parts of the line.
        dot: A `data_status.DOT_*` word.

    Returns:
        The pieces to put inside the box with `state_id(service)`. A service
        that needs attention also says so in words, not only by color.
    """
    if dot == data_status.DOT_NEEDS_YOU:
        words = [*words, NEEDS_YOU_TEXT]
    return [
        html.Span(className=theme.DOT_CLASSES[dot]),
        html.Span(" · ".join(words), className=theme.ACCOUNT_WORDS_CLASS),
    ]


def request_count_text(service: str, counts: dict[str, int]) -> html.P | None:
    """Say how many requests the newest sync sent to the service.

    Args:
        service: The service word.
        counts: From `status.requests_in_last_run`.

    Returns:
        A quiet sentence, or None when no sync has asked this service.
    """
    if service not in counts:
        return None
    return html.P(
        f"Requests in the last sync: {counts[service]}",
        className=theme.MUTED_TEXT_CLASS,
    )


def build_card(
    service: str, state: list, contents: list, is_open: bool
) -> html.Details:
    """Build one service's card.

    Args:
        service: The service word.
        state: From `build_state`.
        contents: What shows when the card is opened.
        is_open: True to start opened.

    Returns:
        The card.
    """
    summary = html.Summary(
        [
            html.Div(
                [
                    html.H3(SERVICE_NAMES[service]),
                    html.Div(state, id=state_id(service)),
                ]
            ),
            html.Span(className=theme.CHEVRON_CLASS),
        ]
    )
    return html.Details(
        [summary, *contents],
        className=theme.CONNECTION_CARD_CLASS,
        open=is_open,
    )
