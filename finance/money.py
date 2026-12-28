"""Helpers that keep money as whole cents.

Every amount in this app is an integer in "minor units" (cents) plus a
currency code, so 12.37 is stored as 1237. Floats are never used for money:
a float cannot store most decimal amounts exactly, and small errors add up.
This module is the single place that refuses anything that is not whole cents.

It also turns number text from bank files (such as `$1,234.56`) into exact
integers: `parse_cents` gives whole cents, and `parse_decimal_text` gives
whole units of any smaller size (for example 4 decimal places for share
quantities). These are the only functions in the app that use
`decimal.Decimal`, Python's exact decimal number type.

Amounts a PERSON types go through `parse_typed_cents` instead, which refuses a
decimal comma rather than dropping it, and an absurdly large number.
`app/assets/money_filter.js` follows the same rules for the grids' filter
boxes, so a change to them here must be made there too.

For the screen, `format_money` writes cents as readable text (`-84.50 NZD`)
and `cents_to_decimal` gives chart bars an exact number. Both use integer
math only, so the app never divides money by 100.
"""

import re
from decimal import Decimal

CENTS_PER_UNIT = 100

# Cents have two digits after the decimal point (12.37 means 1237 cents).
CENT_DECIMAL_PLACES = 2

# A regular expression is a small pattern language for describing what text
# should look like. This one means: an optional minus, one or more digits,
# then optionally a point followed by one or more digits. So "-12.5" and "7"
# match, but "1.2.3", "--5", "1e5", and "." do not.
PLAIN_NUMBER_PATTERN = re.compile(r"-?\d+(\.\d+)?")

# A typed amount may only use commas to separate thousands: one to three digits
# (not starting with 0), then groups of exactly three, then optional decimals.
# So "1,999.00" matches, but "19,99" and "1,99.00" do not.
GROUPED_THOUSANDS_PATTERN = re.compile(r"-?[1-9]\d{0,2}(,\d{3})+(\.\d*)?")

# The message shown wherever a typed comma is refused.
COMMA_ADVICE = (
    "Use a dot for cents, such as 19.99. A comma can only separate "
    "thousands, as in 1,999.00."
)


# The largest amount that can be typed, either sign: 100,000,000,000.00. Far
# above any household figure, and far below the largest number the database can
# hold, so a stuck key never turns into a crash.
MAXIMUM_TYPED_CENTS = 10**13
MAXIMUM_TYPED_WHOLE_DIGITS = 12

TOO_LARGE_ADVICE = "That number is too large. The most is 100,000,000,000.00."


class MisplacedCommaError(ValueError):
    """A typed amount has a comma that does not separate thousands."""


class AmountTooLargeError(ValueError):
    """A typed amount is above `MAXIMUM_TYPED_CENTS`."""


def require_whole_cents(value: object, what: str) -> int:
    """Return `value` if it is a whole number of cents, otherwise refuse it.

    `bool` is refused too: in Python `True` is an `int` equal to 1, which is
    never a real amount. A float such as `12.0` is refused because it means
    the caller is working in dollars, not cents.

    Args:
        value: The amount to check.
        what: Name of the amount, used in the error message.

    Returns:
        The same value, typed as an `int`.

    Raises:
        TypeError: If `value` is not a plain `int`.
    """
    if type(value) is not int:
        raise TypeError(f"{what} must be a whole number of cents, got {value!r}")
    return value


def format_cents(amount_cents: int) -> str:
    """Write cents as text such as `-84.17`, using integer math only.

    Meant for error messages and tests, not for display in the app.

    Args:
        amount_cents: The amount in cents (an integer).

    Returns:
        The amount with two decimal places and a leading `-` if negative.
    """
    whole_units, cents = divmod(abs(amount_cents), CENTS_PER_UNIT)
    sign = "-" if amount_cents < 0 else ""
    return f"{sign}{whole_units}.{cents:02d}"


def format_money(amount_cents: int, currency: str) -> str:
    """Write an amount as text for the screen, such as `-84.50 NZD`.

    Unlike `format_cents` (which is for error messages and tests), this adds
    thousands commas and the currency code. Only integer math is used: the
    cents are split from the whole units with `divmod`, never by dividing.
    Every currency in this app has 2 decimal places.

    Args:
        amount_cents: The amount in cents (an integer, never a float).
        currency: The three-letter currency code, such as `NZD`.

    Returns:
        Text like `1,234,567.89 USD`, with a leading `-` if negative.

    Raises:
        TypeError: If `amount_cents` is not a plain `int`.
    """
    require_whole_cents(amount_cents, "amount")

    # Work on the size of the amount so the sign is added exactly once.
    whole_units, cents = divmod(abs(amount_cents), CENTS_PER_UNIT)
    sign = "-" if amount_cents < 0 else ""

    # `:,` is Python's thousands separator; it formats integers exactly.
    return f"{sign}{whole_units:,}.{cents:0{CENT_DECIMAL_PLACES}d} {currency}"


# The signs people know. A currency without one is written with its code.
CURRENCY_SIGNS = {"USD": "$", "EUR": "\u20ac", "NZD": "NZ$"}
# A real minus sign: wider than the hyphen, so a negative amount is easy to see.
MINUS_SIGN = "\u2212"


def format_money_sign(amount_cents: int, currency: str) -> str:
    """Write an amount with its currency sign, such as `\u2212$84.15`.

    The redesigned pages write money this way. Like `format_money`, it uses
    integer math only.

    Args:
        amount_cents: The amount in cents (an integer, never a float).
        currency: The three-letter currency code.

    Returns:
        The minus sign (if below zero), the sign or code, and the amount.
    """
    require_whole_cents(amount_cents, "amount")
    whole_units, cents = divmod(abs(amount_cents), CENTS_PER_UNIT)
    minus = MINUS_SIGN if amount_cents < 0 else ""
    sign = CURRENCY_SIGNS.get(currency, f"{currency} ")
    return f"{minus}{sign}{whole_units:,}.{cents:0{CENT_DECIMAL_PLACES}d}"


def divide_rounding_half_away(numerator: int, denominator: int) -> int:
    """Divide two whole numbers, rounding to the nearest whole number.

    An exact half goes AWAY from zero: 7 / 2 is 4 and -7 / 2 is -4. Python's
    own `round()` is not used because it sends halves to the nearest EVEN
    number (`round(2.5)` is 2) and works on floats, which money never uses.

    Worked example: converting 0.25 at a half rate: `25 * 1000000 / 2000000`
    is 12.5, which becomes 13 (and -25 becomes -13).

    Args:
        numerator: The number to divide (may be negative).
        denominator: The divisor; must be above zero.

    Returns:
        The rounded quotient.

    Raises:
        TypeError: If either argument is not a plain `int`.
        ValueError: If `denominator` is not above zero.
    """
    require_whole_cents(numerator, "numerator")
    require_whole_cents(denominator, "denominator")
    if denominator <= 0:
        raise ValueError("denominator must be above zero")

    # Work on the size of the numerator and put the sign back at the end, so
    # negative numbers round exactly like positive ones.
    quotient, remainder = divmod(abs(numerator), denominator)
    if 2 * remainder >= denominator:
        quotient += 1
    return -quotient if numerator < 0 else quotient


def format_whole_dollars(amount_cents: int) -> str:
    """Write an amount in whole dollars, such as `$13,200` or `\u2212$119`.

    For the large figures on Overview, where cents would only be noise. Each amount
    is rounded by itself, so a list can differ from its total by a dollar.

    Args:
        amount_cents: The amount in US cents (an integer, never a float).

    Returns:
        The minus sign (if below zero), the dollar sign and the rounded amount. Half
        a dollar rounds away from zero. An amount that rounds to 0 has no minus.
    """
    require_whole_cents(amount_cents, "amount")
    dollars = divide_rounding_half_away(amount_cents, CENTS_PER_UNIT)
    minus = MINUS_SIGN if dollars < 0 else ""
    return f"{minus}{CURRENCY_SIGNS['USD']}{abs(dollars):,}"


def cents_to_decimal(amount_cents: int) -> Decimal:
    """Turn whole cents into the exact amount in whole units, for charts.

    `12345` becomes `Decimal("123.45")`. No float is created, so nothing is
    rounded. Plotly only draws the number; it does no money math.

    Args:
        amount_cents: The amount in cents (an integer, never a float).

    Returns:
        The exact amount in whole units, as a `Decimal`.

    Raises:
        TypeError: If `amount_cents` is not a plain `int`.
    """
    require_whole_cents(amount_cents, "amount")

    # `scaleb` moves the decimal point exactly; there is no division at all.
    return Decimal(amount_cents).scaleb(-CENT_DECIMAL_PLACES)


def parse_decimal_text(text: str, decimal_places: int) -> int:
    """Turn number text such as `$1,234.56` into an exact whole integer.

    The result counts units of `10 ** -decimal_places`. With 2 decimal places
    that is cents (`"$1,234.56"` gives `123456`); with 4 it is ten-thousandths
    (`"10.5"` gives `105000`). Text with more decimal places than allowed is
    refused, never rounded, because rounding would quietly change the amount.

    Error messages never include the text itself: it comes from a bank file
    and may be private.

    Args:
        text: The number as written in the file. Surrounding spaces, a `$`,
            thousands commas, and one minus before or after the `$` are fine.
        decimal_places: How many digits after the point are allowed.

    Returns:
        The amount as an `int` in units of `10 ** -decimal_places`.

    Raises:
        ValueError: If the text is empty, is not a plain number (for example
            it has letters, parentheses, another currency symbol, or two
            minus signs), or has too many decimal places.
    """
    # Spaces around a value are common in exported files and carry no meaning.
    stripped_text = text.strip()
    if stripped_text == "":
        raise ValueError("amount is empty")

    # "$" and thousands commas are only decoration. Removing them leaves the
    # minus sign in front whether the file wrote "-$5" or "$-5".
    cleaned_text = stripped_text.replace("$", "").replace(",", "")

    # Refuse anything that is not a plain number, rather than guess at it.
    if PLAIN_NUMBER_PATTERN.fullmatch(cleaned_text) is None:
        raise ValueError("amount is not a plain number")

    # Count the digits after the point; too many would need rounding.
    digits_after_point = len(cleaned_text.partition(".")[2])
    if digits_after_point > decimal_places:
        raise ValueError(
            f"amount has more than {decimal_places} digits after the decimal point"
        )

    # Decimal does exact decimal arithmetic, unlike float, so multiplying
    # Decimal("1234.56") by 100 gives exactly 123456 with no tiny error.
    exact_value = Decimal(cleaned_text)
    return int(exact_value * (10**decimal_places))


def parse_cents(text: str) -> int:
    """Turn money text such as `-$1,234.56` into whole cents.

    Args:
        text: The amount as written in a bank file.

    Returns:
        The amount in cents, as an `int` (`"-$1,234.56"` gives `-123456`).

    Raises:
        ValueError: If the text cannot be read exactly as cents (see
            `parse_decimal_text`).
    """
    return parse_decimal_text(text, CENT_DECIMAL_PLACES)


# Shares and prices are stored as whole ten-thousandths (10.5 shares is
# 105000), so they have four digits after the decimal point.
TEN_THOUSANDTHS_PER_UNIT = 10_000
TEN_THOUSANDTHS_DECIMAL_PLACES = 4


def format_ten_thousandths(value: int, minimum_decimals: int = 0) -> str:
    """Write a share count or price stored in ten-thousandths as exact text.

    Only integer math is used (`divmod`), so no digit is ever rounded away.
    Trailing zeros are removed, then the text is padded back out to
    `minimum_decimals` places (prices want at least 2, like `100.00`).

    Examples: 105000 gives "10.5"; 1234567 gives "123.4567"; 1000000 with
    `minimum_decimals=2` gives "100.00".

    Args:
        value: Whole ten-thousandths (an integer, never a float).
        minimum_decimals: The fewest digits to show after the point (0 to 4).

    Returns:
        The number as text, with a leading `-` if negative.

    Raises:
        TypeError: If `value` is not a plain `int`.
    """
    require_whole_cents(value, "value")

    # Split into whole units and the four-digit fraction, on the size only.
    whole_units, fraction = divmod(abs(value), TEN_THOUSANDTHS_PER_UNIT)
    sign = "-" if value < 0 else ""
    fraction_text = f"{fraction:0{TEN_THOUSANDTHS_DECIMAL_PLACES}d}".rstrip("0")

    # Pad back out so a price always shows its cents.
    fraction_text = fraction_text.ljust(minimum_decimals, "0")
    if not fraction_text:
        return f"{sign}{whole_units}"
    return f"{sign}{whole_units}.{fraction_text}"


def has_misplaced_comma(text: str) -> bool:
    """Say whether typed text has a comma that is not a thousands separator.

    Args:
        text: The amount as typed.

    Returns:
        True for text such as `19,99`; False when there is no comma or every
        comma is in a thousands position.
    """
    if "," not in text:
        return False
    number_text = text.strip().replace("$", "")
    return GROUPED_THOUSANDS_PATTERN.fullmatch(number_text) is None


def is_too_large(text: str) -> bool:
    """Say whether typed text is a number above the largest allowed amount.

    It counts digits before converting anything, so even a number thousands of
    digits long is answered at once.

    Args:
        text: The amount as typed.

    Returns:
        True for a plain number above `MAXIMUM_TYPED_CENTS` in either
        direction; False otherwise, including for text that is not a number.
    """
    number_text = text.strip().replace("$", "").replace(",", "")
    if PLAIN_NUMBER_PATTERN.fullmatch(number_text) is None:
        return False

    # Leading zeros add no size, so they are not counted.
    whole_text, _, fraction_text = number_text.removeprefix("-").partition(".")
    whole_text = whole_text.lstrip("0")
    if len(whole_text) != MAXIMUM_TYPED_WHOLE_DIGITS:
        return len(whole_text) > MAXIMUM_TYPED_WHOLE_DIGITS

    # Only a number with exactly that many digits needs comparing in cents.
    cents_text = fraction_text[:CENT_DECIMAL_PLACES].ljust(CENT_DECIMAL_PLACES, "0")
    return int(whole_text + cents_text) > MAXIMUM_TYPED_CENTS


def typed_amount_advice(text: str) -> str | None:
    """Give the specific advice for a typed amount, when there is some.

    Screens use it to say what to do about a decimal comma or a huge number,
    and fall back to their own wording for anything else that can't be read.

    Args:
        text: The amount as typed.

    Returns:
        `COMMA_ADVICE`, `TOO_LARGE_ADVICE`, or None.
    """
    if has_misplaced_comma(text):
        return COMMA_ADVICE
    if is_too_large(text):
        return TOO_LARGE_ADVICE
    return None


def parse_typed_cents(text: str) -> int:
    """Turn an amount a PERSON typed into whole cents.

    It is stricter than `parse_cents`, which reads bank files and simply drops
    every comma. A person may write a comma for the decimal point, and dropping
    it would turn `19,99` into 1999.00, 100 times too large.

    Args:
        text: The amount as typed.

    Returns:
        The amount in cents, as an `int`.

    Raises:
        MisplacedCommaError: If a comma is not a thousands separator.
        ValueError: If the text cannot be read exactly as cents (empty, `nan`,
            `inf`, more than two decimal places, and so on).
        AmountTooLargeError: If the number is above `MAXIMUM_TYPED_CENTS`.
    """
    if has_misplaced_comma(text):
        raise MisplacedCommaError(COMMA_ADVICE)
    if is_too_large(text):
        raise AmountTooLargeError(TOO_LARGE_ADVICE)
    return parse_cents(text)
