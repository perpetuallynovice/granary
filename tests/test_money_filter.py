"""Tests that the grid filter reads typed money as the Python side does.

`app/assets/money_filter.js` runs in the browser. To test it here it is run
with *Node*, a program that runs JavaScript outside a browser. These tests are
skipped on a computer without Node. All values are invented.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from finance.money import parse_typed_cents

SCRIPT = Path(__file__).resolve().parent.parent / "app/assets/money_filter.js"
NODE = shutil.which("node")

# Text to read, both accepted and refused.
SAMPLES = [
    "19.99", "-84.5", "1,200", "1,999.00", "-1,999.5", "$1,999.00", "-$5",
    " 0.07 ", "0", "100,000,000,000.00", "0000000000000019.99",
    "19,99", "-19,99", "1,99", "12,34.56", "0,999", ",99", "1.999,00", "1, 999",
    "1 999", ".99", "12.", "+3", "84.505", "", "-", "nan", "1e5", "$ 19",
    "100,000,000,000.01", "9" * 40, "9" * 5000,
]  # fmt: skip

# Node has no `window`, so make an empty one before loading the file.
RUN_PARSER = """
global.window = {};
require(process.argv[1]);
const parse = window.dashAgGridFunctions.typedMoneyToCents;
console.log(JSON.stringify(JSON.parse(process.argv[2]).map(parse)));
"""


def _python_reads(text: str) -> int | None:
    """Give what `parse_typed_cents` makes of `text`, or None if refused."""
    try:
        return parse_typed_cents(text)
    except ValueError:
        return None


@pytest.mark.skipif(NODE is None, reason="Node is not installed")
def test_filter_agrees_with_typed_amounts() -> None:
    """Check: the filter and the typed boxes give the same answer for each text."""
    result = subprocess.run(
        [NODE, "-e", RUN_PARSER, str(SCRIPT), json.dumps(SAMPLES)],
        capture_output=True,
        text=True,
        check=True,
    )

    browser_answers = dict(zip(SAMPLES, json.loads(result.stdout), strict=True))

    assert browser_answers == {text: _python_reads(text) for text in SAMPLES}
    assert browser_answers["19,99"] is None
    assert browser_answers["1,999.00"] == 199900
