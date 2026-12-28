"""Open the app with invented people and amounts, to try things out.

    .venv/bin/python tools/try_app.py

It prints an address to open in the browser. Everything typed there is thrown away with
Ctrl+C, so nothing can go wrong.

It never opens the real database: there is no option to name one. Each run builds a
fresh invented household in a temporary folder. The secrets folder points at an empty
one, no bank sync is started, and a connection that would leave this computer is
refused. Most of that is the work of `tools/screenshots.py`, which pictures the same
household.
"""

import datetime
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

# Running a file inside `tools/` does not put the project on Python's search path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from finance import credentials  # noqa: E402  (must come after the path line above)
from tools import screenshots  # noqa: E402

NO_OPTIONS_MESSAGE = "This command takes no options: it only opens invented data."
OPEN_MESSAGE = (
    "Open {address} in the browser. Everybody and every amount there is invented.\n"
    "Press Ctrl+C here to stop; everything is then thrown away."
)
STOPPED_MESSAGE = "\nStopped. The invented data is gone."


def _refuse_the_internet(event: str, arguments: tuple) -> None:
    """Audit hook: act as if this computer had no internet.

    The error is the kind a missing connection gives, so a button that looks something
    up shows its usual message. `socket.getaddrinfo` is the step before a connection,
    which asks for the number behind a host name.
    """
    is_outside = (
        event == "socket.connect" and not screenshots.is_local_address(arguments[1])
    ) or (
        event == "socket.getaddrinfo"
        and arguments[0] not in (None, "", *screenshots.LOCAL_HOSTS)
    )
    if is_outside:
        raise ConnectionRefusedError("trying the app never uses the internet")


def _wait_for_ctrl_c() -> None:
    """Wait until somebody presses Ctrl+C."""
    threading.Event().wait()


def main(arguments: list[str], wait: Callable[[], None] = _wait_for_ctrl_c) -> int:
    """Build the invented household and serve the app on it.

    Args:
        arguments: What was typed after the command; it must be nothing.
        wait: Returns, or raises `KeyboardInterrupt`, when the app has to stop.

    Returns:
        0 after a normal stop, 2 when something was typed after the command.
    """
    if arguments:
        print(NO_OPTIONS_MESSAGE, file=sys.stderr)
        return 2
    # An *audit hook* is told by Python about every connection before it is made.
    sys.addaudithook(_refuse_the_internet)
    with tempfile.TemporaryDirectory(prefix="finance-try-") as folder_name:
        folder = Path(folder_name)
        credentials.SECRETS_FOLDER = folder / "secrets"
        database_path = screenshots.build_sample(folder, datetime.date.today())
        screenshots.check_database(database_path)
        try:
            with screenshots.running_app(database_path) as (address, _pages):
                print(OPEN_MESSAGE.format(address=address), flush=True)
                wait()
        except KeyboardInterrupt:
            pass
    print(STOPPED_MESSAGE)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
