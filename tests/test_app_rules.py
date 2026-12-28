"""Scans that keep the architecture rules true as the app grows.

Each test reads source files as text and fails with the file name and the
offending text. Rules checked: look and feel only in `app/theme.py`, no SQL in
`app/`, no Dash in `finance/`, and the app listens on this computer only.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
APP_FOLDER = ROOT / "app"
FINANCE_FOLDER = ROOT / "finance"

THEME_FILE = APP_FOLDER / "theme.py"
THEME_ASSETS = APP_FOLDER / "assets" / "themes"
DATABASE_FILE = APP_FOLDER / "database.py"

# Anything that names a color, font, or theme.
THEME_PATTERNS = [
    r"(?<!\w)#[0-9a-fA-F]{3,8}\b",
    r"rgb\(",
    r"rgba\(",
    r"font-family",
    r"open sans",
    r"helvetica",
    r"figtree",
    r"fraunces",
    r"yeti",
    r"bootswatch",
    r"dbc\.themes",
    r"ag-theme-",
    r"quartz",
]
HARD_CODED_COLOR_PATTERNS = [
    r"\bcolor\s*=\s*[\"']",
    r"\b(text|bg|border|btn|alert|link)-"
    r"(primary|secondary|success|danger|warning|info|light|dark|muted|white|black|body)\b",
]
SQL_PATTERNS = [r"execute\(", r"sqlite3\.connect", r"\b(SELECT|INSERT|UPDATE|DELETE)\b"]
DASH_IMPORT_PATTERN = r"^\s*(import|from)\s+(dash|plotly)\b"


def _python_files(folder: Path, skip: list[Path]) -> list[Path]:
    """List every `.py` file under a folder except the skipped ones."""
    files = []
    for path in sorted(folder.rglob("*.py")):
        if path in skip or THEME_ASSETS in path.parents:
            continue
        files.append(path)
    return files


def _find_matches(files: list[Path], patterns: list[str], flags: int = 0) -> list[str]:
    """Return a message for every pattern found in any file."""
    found = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        for pattern in patterns:
            match = re.search(pattern, text, flags)
            if match:
                found.append(f"{path.relative_to(ROOT)}: {match.group(0)!r}")
    return found


def test_the_scan_finds_the_app_files() -> None:
    """Check: the scan finds the app files."""
    assert len(_python_files(APP_FOLDER, [])) >= 10


def test_theme_values_live_only_in_theme_py() -> None:
    """Check: theme values live only in theme py."""
    files = _python_files(APP_FOLDER, [THEME_FILE])

    assert _find_matches(files, THEME_PATTERNS, re.IGNORECASE) == []


def test_no_hard_coded_bootstrap_colors() -> None:
    """Check: no hard coded bootstrap colors."""
    files = _python_files(APP_FOLDER, [THEME_FILE])

    assert _find_matches(files, HARD_CODED_COLOR_PATTERNS) == []


def test_no_sql_in_the_app_folder() -> None:
    """Check: no sql in the app folder."""
    files = _python_files(APP_FOLDER, [DATABASE_FILE])

    assert _find_matches(files, SQL_PATTERNS) == []


def test_no_dash_or_plotly_in_finance() -> None:
    """Check: no dash or plotly in finance."""
    files = _python_files(FINANCE_FOLDER, [])

    assert _find_matches(files, [DASH_IMPORT_PATTERN], re.MULTILINE) == []


def test_main_listens_on_this_computer_only() -> None:
    """Check: main listens on this computer only."""
    text = (APP_FOLDER / "main.py").read_text(encoding="utf-8")

    assert 'HOST = "127.0.0.1"' in text
    assert "0.0.0.0" not in text


# Anything that can reach the internet. Only `finance/fx.py` may use these.
NETWORK_IMPORT_PATTERN = (
    r"^\s*(import|from)\s+(urllib(?!\.parse)|http|socket|requests|httpx)\b"
)
WEB_FILE = FINANCE_FOLDER / "web.py"


def test_only_web_py_can_reach_the_internet() -> None:
    """Check: no file outside finance/web.py imports a networking module.

    `urllib.parse` is allowed everywhere: it only builds address text.
    """
    files = _python_files(FINANCE_FOLDER, [WEB_FILE]) + _python_files(APP_FOLDER, [])

    assert _find_matches(files, [NETWORK_IMPORT_PATTERN], re.MULTILINE) == []
    # ...and web.py really is the one that does.
    web_text = WEB_FILE.read_text(encoding="utf-8")
    assert re.search(NETWORK_IMPORT_PATTERN, web_text, re.MULTILINE)


@pytest.mark.parametrize("name", ["theme.py"])
def test_theme_file_exists(name: str) -> None:
    """Check: theme file exists."""
    assert (APP_FOLDER / name).exists()
