"""The Savings projections page: where the household's savings are heading.

Like every page file, this only arranges pieces and holds short callbacks. A
*callback* is a function Dash runs when an input changes. The math is in
`finance/projections.py`, the chart in `app/figures/savings_projection.py`, and the
sentences in `app/components/savings_view.py`.

Nothing on this page writes to the database, and no what-if value is saved anywhere,
so a reload always starts from the baseline. The what-if values live only in
the on-screen controls.
"""

import datetime
import sqlite3

import dash
import dash_bootstrap_components as dbc
import pandas as pd
import plotly.graph_objects as go
from dash import dcc, html

from app import theme
from app.components import page_heading, savings_view
from app.components.chart_card import chart_card
from app.components.filter_bar import SETTINGS_ID, person_from_settings
from app.components.grid import build_grid
from app.components.messages import warning_alert
from app.components.transactions_grid import left_out_message
from app.database import open_connection, read_household
from app.figures.savings_projection import build_savings_projection_figure
from finance import projections, queries

GRAPH_ID = "savings-graph"
LEFT_OUT_ID = "savings-left-out"
SUMMARY_ID = "savings-summary"
WARNINGS_ID = "savings-warnings"
HORIZON_TEXT_ID = "savings-horizon-text"
NOTES_ID = "savings-notes"
INCOME_SLIDER_ID = "savings-income-slider"
INCOME_LABEL_ID = "savings-income-label"
SPENDING_SLIDER_ID = "savings-spending-slider"
SPENDING_LABEL_ID = "savings-spending-label"
ONE_OFF_ID = "savings-one-off"
ONE_OFF_PROBLEM_ID = "savings-one-off-problem"
RESET_ID = "savings-reset"
HORIZON_ID = "savings-horizon"
RESALE_SWITCH_ID = "savings-resale-switch"
RESALE_SECTION_ID = "savings-resale-section"
RESALE_SUMMARY_ID = "savings-resale-summary"

INCOME_NAME = "Monthly income"
SPENDING_NAME = "Monthly spending"

# menu_tab: the main tab this page sits under in the menu.
dash.register_page(
    __name__,
    path="/savings",
    name="Savings projections",
    order=8,
    menu_tab="/investments",
    menu_label="Savings projections",
    # Hidden from the menu: Goals will replace this page. The address works.
    in_side_bar=False,
    menu_icon="savings",
)


def _slider(slider_id: str, label_id: str) -> html.Div:
    """Build one what-if slider with the sentence above it.

    `show_slider_limits` fills in the real range once the baseline is known.
    `mouseup` redraws when the slider is let go, because `drag` would read the
    database on every small movement. `allow_direct_input=False` hides the typing
    box, so only whole steps can be chosen.

    Args:
        slider_id: The slider's component ID.
        label_id: The ID of the sentence stating the slider's result.

    Returns:
        The label and the slider.
    """
    return html.Div(
        [
            html.Div(id=label_id, className="fw-semibold"),
            dcc.Slider(
                id=slider_id,
                min=0,
                max=projections.MINIMUM_SLIDER_RANGE_UNITS,
                step=projections.SLIDER_STEP_UNITS,
                value=0,
                updatemode="mouseup",
                allow_direct_input=False,
                # 0 is the middle of the range, so a bar filled from the left end
                # would suggest an amount, when the position is really a change.
                included=False,
            ),
        ],
        className="mb-3",
    )


def _what_if_controls() -> dbc.Card:
    """Build the card of what-if controls.

    The one-off box is text, not a number box, because a number box would hand
    Python a float. `debounce=True` waits for Enter or leaving the box, so the chart
    doesn't redraw on every key press.

    Returns:
        The two sliders, the one-off amount, and the reset button.
    """
    return dbc.Card(
        dbc.CardBody(
            [
                html.Div("What if?", className=theme.CARD_TITLE_CLASS + " mb-2"),
                _slider(INCOME_SLIDER_ID, INCOME_LABEL_ID),
                _slider(SPENDING_SLIDER_ID, SPENDING_LABEL_ID),
                dbc.Label("One-off amount", html_for=ONE_OFF_ID),
                dbc.Input(
                    id=ONE_OFF_ID,
                    type="text",
                    value="",
                    debounce=True,
                    placeholder="Such as 3,000.00 or -1000",
                ),
                html.Div(id=ONE_OFF_PROBLEM_ID, className=theme.PROBLEM_TEXT_CLASS),
                dbc.Button("Reset", id=RESET_ID, className="mt-3"),
            ]
        ),
        className=theme.CHART_CARD_CLASS,
    )


def _resale_controls() -> dbc.Card:
    """Build the default-off switch and the section it opens.

    Returns:
        The switch, the list of held items, and the sentence saying what counted.
    """
    return dbc.Card(
        dbc.CardBody(
            [
                dbc.Switch(
                    id=RESALE_SWITCH_ID,
                    label="Include expected resale of held items",
                    value=False,
                ),
                dbc.Collapse(
                    [
                        html.P(
                            savings_view.RESALE_HELP_TEXT,
                            className=f"small {theme.MUTED_TEXT_CLASS}",
                        ),
                        build_grid(
                            savings_view.RESALE_GRID_ID,
                            savings_view.RESALE_COLUMNS,
                            savings_view.NO_HELD_ITEMS_TEXT,
                            plain=True,
                            height=theme.WINDOW_GRID_HEIGHT,
                        ),
                        html.Div(id=RESALE_SUMMARY_ID, className="mt-2"),
                    ],
                    id=RESALE_SECTION_ID,
                    is_open=False,
                ),
            ]
        ),
        className=theme.CHART_CARD_CLASS,
    )


def _horizon_control() -> html.Div:
    """Build the page's own choice of how far ahead to look.

    It isn't stored anywhere, so a fresh visit starts from the default again.

    Returns:
        A label and the row of choices.
    """
    return html.Div(
        [
            dbc.Label("How far ahead", html_for=HORIZON_ID, className="me-3 mb-0"),
            dbc.RadioItems(
                id=HORIZON_ID,
                options=savings_view.HORIZON_CHOICES,
                value=savings_view.DEFAULT_HORIZON_MONTHS,
                inline=True,
            ),
        ],
        className="d-flex align-items-center mb-2",
    )


def layout() -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Returns:
        The summary, the warnings, the horizon choice, the chart, where each line
        ends, the what-if and resale controls, and the notes.
    """
    return html.Div(
        [
            page_heading.heading("Savings projections"),
            page_heading.card(
                html.Div(id=LEFT_OUT_ID, className="mb-2"),
                html.P(id=SUMMARY_ID, className="fw-bold"),
                html.Div(id=WARNINGS_ID),
                _horizon_control(),
            ),
            chart_card(
                "Cumulative savings",
                GRAPH_ID,
                subtitle="Solid: what happened. Dashed: carrying on at the average.",
                time_zoom=True,
            ),
            page_heading.card(
                html.P(id=HORIZON_TEXT_ID, className="fw-bold"),
                _what_if_controls(),
                _resale_controls(),
                html.Div(id=NOTES_ID, className=f"small {theme.MUTED_TEXT_CLASS}"),
            ),
        ]
    )


def _read_baseline(connection: sqlite3.Connection, settings: dict) -> tuple:
    """Read the history for the selected person and work out the baseline.

    Only `person` and `currency` are read from the Store. The date range is ignored
    on purpose, because this page always uses every complete month.

    Args:
        connection: The callback's open connection.
        settings: The filter Store's data.

    Returns:
        The history table and its baseline.
    """
    currency = settings["currency"]
    person = person_from_settings(settings, read_household())
    history = queries.get_saving_history(connection, person, currency)
    return history, projections.compute_baseline(history, currency)


def _warnings(baseline: projections.Baseline, accounts_behind: pd.DataFrame) -> list:
    """Build a warning box for each thing that could mislead.

    Args:
        baseline: From `projections.compute_baseline`.
        accounts_behind: From `queries.get_accounts_behind`.

    Returns:
        The warning boxes; a note with no words gets no box.
    """
    alerts = []
    for text in (
        savings_view.reliability_note(baseline),
        savings_view.falling_note(baseline),
        savings_view.stale_account_note(accounts_behind),
    ):
        if text:
            alerts.append(warning_alert(text))
    return alerts


def _slider_labels(
    baseline: projections.Baseline, income_change: int, spending_change: int
) -> tuple[str, str]:
    """Write the sentence above each slider.

    Args:
        baseline: From `projections.compute_baseline`.
        income_change: The income change, in cents.
        spending_change: The spending change, in cents.

    Returns:
        The income sentence and the spending sentence.
    """
    income = projections.adjusted_monthly_cents(
        baseline.monthly_income_cents, income_change
    )
    spending = projections.adjusted_monthly_cents(
        baseline.monthly_spending_cents, spending_change
    )
    currency = baseline.currency
    return (
        savings_view.slider_label(INCOME_NAME, income, income_change, currency),
        savings_view.slider_label(SPENDING_NAME, spending, spending_change, currency),
    )


@dash.callback(
    dash.Output(GRAPH_ID, "figure"),
    dash.Output(SUMMARY_ID, "children"),
    dash.Output(LEFT_OUT_ID, "children"),
    dash.Output(WARNINGS_ID, "children"),
    dash.Output(HORIZON_TEXT_ID, "children"),
    dash.Output(NOTES_ID, "children"),
    dash.Output(INCOME_LABEL_ID, "children"),
    dash.Output(SPENDING_LABEL_ID, "children"),
    dash.Output(ONE_OFF_PROBLEM_ID, "children"),
    dash.Output(RESALE_SUMMARY_ID, "children"),
    dash.Input(SETTINGS_ID, "data"),
    dash.Input(HORIZON_ID, "value"),
    dash.Input(INCOME_SLIDER_ID, "value"),
    dash.Input(SPENDING_SLIDER_ID, "value"),
    dash.Input(ONE_OFF_ID, "value"),
    dash.Input(RESALE_SWITCH_ID, "value"),
    dash.Input(savings_view.RESALE_GRID_ID, "virtualRowData"),
    dash.Input(savings_view.RESALE_GRID_ID, "cellValueChanged"),
)
def show_projection(
    settings: dict,
    horizon_months: int,
    income_slider: int,
    spending_slider: int,
    one_off_text: str | None,
    resale_on: bool,
    grid_rows: list[dict] | None,
    _grid_edit: list[dict] | None = None,
) -> tuple[go.Figure, str, str, list, str, list, str, str, str | None, str]:
    """Read the history and draw the baseline, what-if, and with-resale lines.

    This reads the grid's rows and never writes back to them, because writing would
    run this callback again in a loop.

    `cellValueChanged` is an Input only to run this callback after a typed edit. The
    grid changes its rows in place, so to Dash the `virtualRowData` looks the same as
    before and doesn't count as a change. The rows themselves do hold the new value.

    Args:
        settings: The filter Store's data.
        horizon_months: How many months to project.
        income_slider: The income slider's position, in whole units.
        spending_slider: The spending slider's position, in whole units.
        one_off_text: What was typed in the one-off box.
        resale_on: Whether the resale switch is on.
        grid_rows: The resale grid's rows; None before the grid has reported any.
        _grid_edit: The grid's latest edit. Only the fact that it changed matters.

    Returns:
        The chart, the summary, the left-out note, the warnings, where each line
        ends, the notes, both slider sentences, any problem with the one-off, and
        the sentence saying which held items counted.
    """
    person = person_from_settings(settings, read_household())
    with open_connection() as connection:
        history, baseline = _read_baseline(connection, settings)
        accounts_behind = queries.get_accounts_behind(
            connection, person, baseline.last_month
        )
    income_change = projections.change_to_cents(income_slider)
    spending_change = projections.change_to_cents(spending_slider)
    one_off_cents, one_off_problem = projections.read_one_off(one_off_text)
    scenario = projections.Scenario(
        horizon_months,
        income_change,
        spending_change,
        one_off_cents,
    )
    choices = []
    if resale_on:
        months = projections.projected_months(baseline, horizon_months)
        choices = projections.read_resale_choices(grid_rows or [], months)
    projection = projections.build_projection(history, baseline, scenario, choices)
    ends = projections.line_ends(projection, baseline.start_cents)
    notes = savings_view.info_notes(baseline, datetime.date.today())
    return (
        build_savings_projection_figure(projection),
        savings_view.baseline_text(baseline),
        left_out_message(baseline.rows_left_out, baseline.currency),
        _warnings(baseline, accounts_behind),
        savings_view.horizon_text(ends, baseline.currency),
        [html.P(note, className="mb-1") for note in notes],
        *_slider_labels(baseline, income_change, spending_change),
        one_off_problem,
        savings_view.resale_summary(choices, baseline.currency) if resale_on else "",
    )


@dash.callback(
    dash.Output(INCOME_SLIDER_ID, "min"),
    dash.Output(INCOME_SLIDER_ID, "max"),
    dash.Output(INCOME_SLIDER_ID, "marks"),
    dash.Output(INCOME_SLIDER_ID, "value"),
    dash.Output(SPENDING_SLIDER_ID, "min"),
    dash.Output(SPENDING_SLIDER_ID, "max"),
    dash.Output(SPENDING_SLIDER_ID, "marks"),
    dash.Output(SPENDING_SLIDER_ID, "value"),
    dash.Input(SETTINGS_ID, "data"),
    dash.State(INCOME_SLIDER_ID, "value"),
    dash.State(SPENDING_SLIDER_ID, "value"),
)
def show_slider_limits(
    settings: dict, income_slider: int, spending_slider: int
) -> tuple[int, int, dict, int, int, int, dict, int]:
    """Set each slider's range from the selected person's averages.

    The slider positions are State, meaning they are read but changing them doesn't
    run this callback. Otherwise each slider move would set its own value again.

    Args:
        settings: The filter Store's data.
        income_slider: The income slider's position, in whole units.
        spending_slider: The spending slider's position, in whole units.

    Returns:
        For each slider: its lowest and highest position, its marks, and a position
        kept inside that range.
    """
    with open_connection() as connection:
        _, baseline = _read_baseline(connection, settings)
    income_low, income_high = projections.slider_limits(baseline.monthly_income_cents)
    spending_low, spending_high = projections.slider_limits(
        baseline.monthly_spending_cents
    )
    return (
        income_low,
        income_high,
        savings_view.slider_marks(income_low, income_high),
        projections.keep_inside_limits(income_slider, income_low, income_high),
        spending_low,
        spending_high,
        savings_view.slider_marks(spending_low, spending_high),
        projections.keep_inside_limits(spending_slider, spending_low, spending_high),
    )


# `allow_duplicate=True` is needed because `show_slider_limits` also sets the two
# slider values, and Dash refuses two callbacks setting one value unless told it is
# on purpose. That setting in turn needs `prevent_initial_call=True`, which here
# also means the callback runs only after a real press of the button.
@dash.callback(
    dash.Output(INCOME_SLIDER_ID, "value", allow_duplicate=True),
    dash.Output(SPENDING_SLIDER_ID, "value", allow_duplicate=True),
    dash.Output(ONE_OFF_ID, "value"),
    dash.Output(RESALE_SWITCH_ID, "value"),
    dash.Input(RESET_ID, "n_clicks"),
    prevent_initial_call=True,
)
def reset_to_baseline(_clicks: int) -> tuple[int, int, str, bool]:
    """Return the what-if controls to no change.

    Args:
        _clicks: How many times the button was pressed (only its change matters).

    Returns:
        Both slider positions at 0, a blank one-off amount, and the switch off.
    """
    return 0, 0, "", False


@dash.callback(
    dash.Output(RESALE_SECTION_ID, "is_open"),
    dash.Input(RESALE_SWITCH_ID, "value"),
)
def toggle_resale_section(resale_on: bool) -> bool:
    """Show the list of held items only while the switch is on.

    Args:
        resale_on: Whether the switch is on.

    Returns:
        Whether the section is open.
    """
    return resale_on


@dash.callback(
    dash.Output(savings_view.RESALE_GRID_ID, "rowData"),
    dash.Input(SETTINGS_ID, "data"),
)
def fill_resale_grid(settings: dict) -> list[dict]:
    """List the held items for the selected person and currency.

    A separate callback, so moving a slider doesn't pay for this second read.
    It refills the grid when the settings change, which clears any
    typed amounts; those are unsaved what-ifs.

    Args:
        settings: The filter Store's data.

    Returns:
        The grid's rows.
    """
    person = person_from_settings(settings, read_household())
    with open_connection() as connection:
        estimates = queries.get_held_item_estimates(
            connection, person, settings["currency"]
        )
    return savings_view.resale_rows(estimates)
