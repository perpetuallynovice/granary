"""Parsers: code that turns a bank's CSV text into rows the app understands.

Each bank export is a text file with a header line and one line per
transaction, but every bank names, orders, and writes its columns
differently. A parser reads one layout and produces the same kind of row
(dates as `datetime.date`, money as whole cents) whatever the bank.

Modules in this folder:

- `common.py`: pieces every parser shares (decoding, header check, dates,
  the parsed-row shapes, and `UploadError`).
- `capital_one.py`: Capital One 360 Checking and the Capital One card.
- `schwab.py`: Schwab checking and Schwab brokerage.
- `easybank.py`: the credit card of the German easybank (easybank.de).
- `sparkasse.py`: a checking account at a Sparkasse (Germany), semicolon-separated.

`FORMATS` below lists every supported layout. A *registry* like this is just
a dictionary from a short name to the thing it names: an account stores the
short name (its `export_format`), and the upload code looks it up here to
find the right parser.

How to add a bank to your own copy (code from outside is not accepted for now, see
`CONTRIBUTING.md`):

1. Write one row-parsing function that turns a `{column: text}` row into a
   `ParsedBankRow` (or `ParsedActivityRow`), tested against a real sample.
2. Describe the layout as one `ExportFormat` value next to that function.
3. Add that value to `_ALL_FORMATS` below.
"""

from finance.parsers.capital_one import CAPITAL_ONE_360_CHECKING, CAPITAL_ONE_CARD
from finance.parsers.common import ExportFormat
from finance.parsers.easybank import EASYBANK_CARD
from finance.parsers.schwab import SCHWAB_BROKERAGE, SCHWAB_CHECKING
from finance.parsers.sparkasse import SPARKASSE_CHECKING

# Every supported layout. Add a new `ExportFormat` here to make it usable.
_ALL_FORMATS = [
    CAPITAL_ONE_360_CHECKING,
    CAPITAL_ONE_CARD,
    SCHWAB_CHECKING,
    SCHWAB_BROKERAGE,
    EASYBANK_CARD,
    SPARKASSE_CHECKING,
]


def _build_registry(formats: list[ExportFormat]) -> dict[str, ExportFormat]:
    """Key each format by its own `key`, so a key is never typed twice.

    Args:
        formats: Every supported `ExportFormat`.

    Returns:
        A dictionary from format key to format.
    """
    registry = {}
    for export_format in formats:
        registry[export_format.key] = export_format
    return registry


FORMATS: dict[str, ExportFormat] = _build_registry(_ALL_FORMATS)


def get_format(key: str) -> ExportFormat:
    """Find the export format with this key.

    Args:
        key: A format key such as `"schwab_checking"`.

    Returns:
        The matching `ExportFormat`.

    Raises:
        ValueError: If the key is unknown. The message lists every known key
            (sorted), so a typo is easy to spot.
    """
    if key in FORMATS:
        return FORMATS[key]
    known_keys = ", ".join(sorted(FORMATS))
    raise ValueError(f"unknown export format {key!r}; known formats: {known_keys}")
