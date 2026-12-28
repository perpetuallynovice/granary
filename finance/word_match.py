"""Whole-word matching for category rules.

How it fits the app: a rule says "if the description contains this text, use
this category". Plain "contains" is too loose: the rule `REWE` would catch
`THE OLD BREWERY`. `rule_matches` checks the edges of the match, so `REWE`
matches `REWE MARKT 123` but not `BREWER`.

`finance/db.py` registers `rule_matches` on every connection as a *registered
SQL function*: a Python function that SQLite is allowed to call from inside a
SQL query. That is how `v_effective_transactions` (see `views.sql`) can use it.
This file imports only the standard library, so `db.py` can import it without
creating a loop.

Beginner concepts used below:

- A *regular expression* (regex) is a small pattern language for finding text.
  `re.escape` turns ordinary text into a regex that matches that text exactly,
  so a `*`, `.` or `+` typed in a rule means only itself.
- A *lookbehind* `(?<!...)` says "the text just before must NOT look like
  this". A *lookahead* `(?!...)` says the same about the text just after.
  Neither one uses up any characters; they only check.
"""

import re
from functools import cache

# "Not a letter or digit" is written `\W` or `_`; inverting it with `[^...]`
# gives "a letter or digit". So this means: no letter or digit just before.
NOT_AFTER_LETTER_OR_DIGIT = r"(?<![^\W_])"

# `[^\W\d_]` is "a letter" (not a digit, not an underscore, not punctuation).
# So this means: no letter just after. Digits may follow ("FUEL0815").
NOT_BEFORE_LETTER = r"(?![^\W\d_])"


# `@cache` remembers each result, so a rule's regex is compiled once per run.
@cache
def _compiled_pattern(pattern: str) -> re.Pattern[str]:
    """Build (once per rule text) the regex that finds a rule as whole words.

    The start check is added only when the rule starts with a letter or digit,
    and the end check only when it ends with a letter. A rule such as `AMZ*`
    ends with a symbol, so it may run straight into the next word
    (`AMZ*MKTP`): it matches as written.

    Args:
        pattern: The rule's text, exactly as stored.

    Returns:
        A compiled regex that ignores capitals.
    """
    text = re.escape(pattern)
    start_check = NOT_AFTER_LETTER_OR_DIGIT if pattern[0].isalnum() else ""
    end_check = NOT_BEFORE_LETTER if pattern[-1].isalpha() else ""
    return re.compile(start_check + text + end_check, re.IGNORECASE)


def rule_matches(description: str | None, pattern: str | None) -> int:
    """Say whether a rule's text occurs in a description as whole words.

    Args:
        description: The bank's description of the transaction.
        pattern: The rule's text.

    Returns:
        1 if the text occurs as whole words (capitals ignored), else 0. It is
        an int, not a bool, because SQLite has no boolean type. Missing text
        on either side gives 0.
    """
    if not description or not pattern:
        return 0
    if _compiled_pattern(pattern).search(description) is None:
        return 0
    return 1
