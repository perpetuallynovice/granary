# Adding a visual

A **visual** is any chart, graphic or table on a page. This guide adds one from start to
finish. The example, "The largest groups", is real code: the tests run it
(`tests/invented_visual.py`), and one test checks that the code printed here is the same.

## What you write, and what you get for free

You write one file with two functions and one description:

- **read** gets the numbers, from a function in `finance/queries.py`.
- **draw** turns them into something to look at. It never opens the database.
- **VISUAL** describes the visual: its title, its widths, its switches.

You do not write a callback. The menu with dates, the person choice, the place it holds
while loading, the message when it fails, the selecting and the link to the transactions
are the same for all visuals (`app/visuals/frame.py` and `app/visuals/page.py`).

## Step 1: the numbers

Look in `finance/queries.py` for a function that already gives them. If there is none,
write one there, with tests on invented data. Every amount is in whole cents, and every
spending or income figure comes from the shared rows (`read_rows`), so transfers, split
receipts and refunds are treated the same everywhere.

## Step 2: the file

Make `app/visuals/largest_groups.py`:

```python
"""The three category groups with the most spending: a small worked example."""

from collections.abc import Mapping

from dash import html

from app.visuals.frame import part_note
from app.visuals.visual import HALF_OR_FULL, DrawContext, Source, Visual
from finance import queries
from finance.money import format_whole_dollars
from finance.queries import TARGET_SPENDING, ChartTarget

HOW_MANY = 3


def read(
    source: Source, filters: queries.Filters, _controls: Mapping[str, str]
) -> list[dict]:
    """Read the spending of each group and keep the largest few."""
    frame = queries.get_spending_by_group(source.connection, filters, source.read_rows)
    rows = [row for row in frame.to_dict("records") if row["spent_cents"] > 0]
    rows.sort(key=lambda row: row["spent_cents"], reverse=True)
    return rows[:HOW_MANY]


def draw(rows: list[dict], context: DrawContext) -> html.Div | None:
    """Draw one button per group. With no rows the frame shows its quiet sentence."""
    if not rows:
        return None
    lines = []
    for row in rows:
        # A part says what a button stands for. It is what makes hovering, clicking
        # and the link to the transactions work.
        part = ChartTarget(TARGET_SPENDING, category_group=row["category_group"])
        words = f"{row['category_group']}: {format_whole_dollars(row['spent_cents'])}"
        lines.append(html.Button(words, type="button", **part_note(part)))
    return html.Div([html.P(f"Largest groups {context.period_text}"), *lines])


VISUAL = Visual(
    key="largest-groups",
    title="The largest groups",
    widths=HALF_OR_FULL,
    height=240,
    read=read,
    draw=draw,
    has_person=True,
    can_follow=("category_group",),
)
```

Things to know:

- **`widths`** says how wide it can be. Every new visual is designed for both half and
  full width, like a widget with two sizes, and is pictured at both: `HALF_OR_FULL`.
  `FULL_ONLY` is the exception, for a visual that is unreadable at half width, and its
  spec says why.
- **Fill the width you get**, with nothing cut off or overlapping. The page decides
  whether your visual shares its row, so your code must not ask whether it has a
  neighbor. In a style sheet, let lines wrap (`flex-wrap`) and use percentages. A rule
  about the window (`@media`) does not help: half a row is narrow in a wide window too.
- **Return `None` from `draw` when there is nothing to show.** The frame then writes a
  quiet sentence (`empty_text`).
- **`part_note(...)`** makes something clickable. The `ChartTarget` says what it stands
  for. The transactions that open must add up to the figure you show.
- **`can_follow`** lists what the visual can highlight when something is clicked
  elsewhere. Here: a category group.
- **A Plotly chart?** Build the figure in `app/figures/`, put `ChartTarget(...).as_point()`
  in each point's `customdata`, and return `frame.chart(figure, height, VISUAL)`. Give it
  the hint `frame.CLICK_HINT`.
- **`height`** is the room held while it loads. Take the height it has when drawn.
- **Colors** come from `app/theme.py`. A group's color is
  `theme.group_color(name, context.group_numbers)`.
- **People** come from `context.household`: `household.people` in their order,
  `household.name_of(id)` for a name in a sentence, `people_names.owner_name(household,
  id)` for the owner of an account in a heading, key or line, and `theme.family_of(household, id)` for the
  shades. Never write a name or an id, and never assume two people. In `read`, use
  `people.read_household(source.connection)`. A visual that compares people gets
  `can_show=has_two_people`.
- **A switch** such as Groups / Categories is a `Control` in `controls`. Its value arrives
  in both functions.
- **`follows_refunds=False`** for figures that refunds do not change, such as transfers.
- **`can_show`** is a function that says whether the visual makes sense at all.

## More that a visual can ask of the frame

Account Totals (`app/visuals/account_totals.py`) uses all of these; read it for the code.

- **Its own dates.** `date_choices` lists what its date menu offers, and `usual_dates` what it
  starts with, such as `date_choices.LAST_12_MONTHS`. The other visuals keep their four.
- **A box to tick** instead of a row of choices: a `Control` with `is_tick_box=True` and the
  two values `False` and `True`. Its value arrives as `True` or `False`.
- **A choice that belongs to the dates**, such as "One bar per: Week / Month / Year": a
  `Control` with `is_in_date_menu=True`. With `button_word="by"` the date button reads
  "Last 12 months, by month".
- **A part without transactions.** A balance is not made of the rows of one period, so it
  cannot be a `ChartTarget`. Put `finance.account_totals.BalancePart(...).note()` in the
  element's `data-part`: it can be hovered and selected, its label has no link, and a
  double click opens nothing.
- **Words beside something while its part is bright:** give a hidden element
  `data-amount-for` with the same note. `visuals.js` shows it, without asking Python.
- **Focus.** `can_focus` lists the parts a visual can show alone, such as
  `("category_group", "category")`. After a click on such a part anywhere, `read` finds it in
  `source.focus` (without its month) and `draw` in `context.focus`. Draw the usual chart
  when the dates hold nothing for it. Income by month (`app/visuals/income_by_month.py`)
  does this. A switch that would change nothing meanwhile is a `Control` with
  `not_in_focus=True`; mark something in the drawing with `theme.FOCUSED_CLASS`.
- **"Everything" in the date menu.** Add `date_choices.EVERYTHING` to `date_choices`. The
  dates then start in 1990, so begin the drawing at the first data instead.
- **No dates at all.** `has_dates=False` hides the date menu, for a visual that always
  shows the newest day, such as What the money is for (`app/visuals/money_purpose.py`).
- **A window of its own.** `window` is a function that builds a `dbc.Modal`. The page adds it
  once, however often the visual stands there. Its callbacks live in a file that the visual
  imports. After saving, raise the turn number of every place that shows the visual, and it
  is drawn again (`app/components/split_window_callbacks.py`).
- **A whole line that stands for one part.** Give the Plotly trace the part's note as `meta`
  (`BalancePart(...).as_point()`). `visuals.js` then fades and selects the line as a whole.
  See `app/figures/value_over_time.py`.
- **A layout that depends on the width of the card.** Give the outermost element
  `container-type: inline-size` in `fern.css` and write `@container (max-width: ...)` rules.
  A `@media` rule sees only the window, not half a row.

## Step 3: the catalog

Add its `VISUAL` to `CATALOG` in `app/visuals/catalog.py`. Now it exists.

## Step 4: the page

Add a line to `app/components/overview_visuals.py`:

```python
PlacedVisual("overview-largest", "largest-groups"),
```

The first name is the place, the second the visual. To move a visual, move its line. To
hide it, remove the line. To show it twice, add a second line with another place name:
each has its own dates.

The first visual that is shown gives the page its heading: its title stands large above
its card instead of inside it. That goes by position only, so your visual needs nothing
for it and must not ask whether it is first.

Two `HALF_OR_FULL` visuals whose lines stand next to each other share a row in a wide
window. One without such a neighbor takes the whole row, so no order leaves a hole. A line
with `own_row=True` keeps a whole row although the visual could be half as wide, as the
Sankey does on Overview. The visual itself does not know it.

## Step 5: the checks

```
.venv/bin/python tools/run_tests.py changed test_app_overview test_app_selection
```

The tests go through the catalog, so they already draw your visual, hide it, move it and
show it twice. If its parts can be clicked, add it to the list `CLICKABLE` in
`tests/test_app_selection.py`, with a small function that says which amount each part
shows. The test then opens every part and compares the totals:

```python
def figures_of_largest(rows: list, _view: str) -> dict[ChartTarget, int]:
    """The three largest groups."""
    return {
        ChartTarget("spending", category_group=row["category_group"]): row["spent_cents"]
        for row in rows
    }

("largest-groups", {}, figures_of_largest),
```

Then take pictures of a `HALF_OR_FULL` visual at both widths:

```
.venv/bin/python tools/screenshots.py specs/NNN-name --page /
```

In a window of 1440 px it takes half a row while its line stands next to another
`HALF_OR_FULL` visual, and the whole row when you move its line away from it for a moment.
Rename the first pictures before you take the second ones, which get the same names.
Look at every switch, with many parts too: names and amounts need the most room.
