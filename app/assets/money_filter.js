// Lets the money columns' filter boxes understand amounts typed as money.
// Dash loads every file in the assets folder by itself.
//
// Each money column filters on the row's whole-cents number (`amount_cents`,
// for example -8450 for -84.50), so "Greater than 0" finds money coming in.
// People type money, not cents, so these two helpers translate:
//
// - typedMoneyToCents("-84.50") gives -8450 (what the filter compares with).
// - centsToTypedMoney(-8450) gives "-84.50" (what the filter box shows back).
//
// Both work on the TEXT of the number, digit by digit, and only ever hold
// whole numbers. Money never becomes a fraction like 84.5, which a computer
// cannot always store exactly (money is never a float in this app).
//
// `window.dashAgGridFunctions` is where dash-ag-grid looks up a function named
// in a Python column definition, such as {"function": "typedMoneyToCents(params)"}.

window.dashAgGridFunctions = window.dashAgGridFunctions || {};

// The rules are the same as for typed amounts (`parse_typed_cents` in
// `finance/money.py`), so a change there must be made here too. A comma may
// only separate thousands: "1,999.00" is read, "19,99" is not.
// A plain number: optional minus, digits, then an optional "." and one or two
// digits. A "regular expression" like this describes the shape of a text.
const PLAIN_MONEY_PATTERN = /^(-?)(\d+)(?:\.(\d{1,2}))?$/;
// Text with commas must also fit this: 1 to 3 digits, then groups of three.
const GROUPED_THOUSANDS_PATTERN = /^-?[1-9]\d{0,2}(,\d{3})+(\.\d*)?$/;
const CENTS_PER_UNIT = 100;
// The largest amount accepted, the same as MAXIMUM_TYPED_CENTS in Python. It
// is far below the size where JavaScript starts losing whole numbers.
const MAXIMUM_TYPED_CENTS = 10000000000000;

// text: whatever is in the filter box. Returns whole cents, or null when the
// text is empty or is not an accepted amount (the filter then ignores the box).
window.dashAgGridFunctions.typedMoneyToCents = function (text) {
  if (text === null || text === undefined) {
    return null;
  }
  // As in Python: spaces at the ends and "$" signs are only decoration.
  const trimmed = String(text).trim().replace(/\$/g, "");
  if (trimmed.includes(",") && !GROUPED_THOUSANDS_PATTERN.test(trimmed)) {
    return null;
  }
  const match = PLAIN_MONEY_PATTERN.exec(trimmed.replace(/,/g, ""));
  if (match === null) {
    return null;
  }

  // "84.5" means 84 units and 50 cents: pad the cents to two digits.
  const wholeUnits = parseInt(match[2], 10);
  const extraCents = parseInt(((match[3] || "") + "00").slice(0, 2), 10);
  const totalCents = wholeUnits * CENTS_PER_UNIT + extraCents;
  if (totalCents > MAXIMUM_TYPED_CENTS) {
    return null;
  }
  return match[1] === "-" ? -totalCents : totalCents;
};

// cents: the whole-cents number the filter holds. Returns it as typed money
// ("-84.50"), built from the digits so no division happens.
window.dashAgGridFunctions.centsToTypedMoney = function (cents) {
  if (cents === null || cents === undefined) {
    return "";
  }
  const sign = cents < 0 ? "-" : "";
  // At least three digits, so 5 cents becomes "005" and splits as "0" + "05".
  const digits = String(Math.abs(cents)).padStart(3, "0");
  return sign + digits.slice(0, -2) + "." + digits.slice(-2);
};
