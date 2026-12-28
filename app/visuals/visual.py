"""What a visual is: any chart, graphic or table that a page can show.

How it fits the app: each visual is one module that describes itself with a `Visual`.
The description says what data it needs, how to draw it and which menus stand above it.
Everything else (loading, dates, menus, selecting) is done once for all visuals, in
`frame.py` and `page.py`. So a new chart needs no callback of its own, and no chart can
break another.

Three words used everywhere here:

- A **visual** exists once, in the catalog.
- A **placed visual** is one appearance of it on a page. The same visual can be placed
  twice; each place has its own key, and with it its own dates and switches.
- The **settings** of a place are what a person chose there: dates, person, switches.
  The browser tab remembers them. They are filter settings only, never data.
"""

import dataclasses
import datetime
import re
import sqlite3
from collections.abc import Callable, Mapping

from dash.development.base_component import Component

from finance import date_choices, queries, refund_choice
from finance.people import Household, can_compare_people, read_household

# The widths a visual is made for. Most are readable at half the page's width and at all
# of it. "Full only" is the exception, for one that is unreadable at half width. Which
# width it gets is decided by the page (`page.shares_row`), never by the visual.
HALF_OR_FULL = "half or full"
FULL_ONLY = "full only"
WIDTHS = (HALF_OR_FULL, FULL_ONLY)

# Every date choice a visual may offer.
ALL_DATE_CHOICES = (
    date_choices.LAST_12_MONTHS,
    *date_choices.DATE_CHOICES,
    date_choices.EVERYTHING,
)

# The person choice is a switch like any other, under this key.
PERSON_CONTROL = "person"

_PLACE_PATTERN = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


def _always(_asked: object) -> bool:
    """Say yes: the usual answer to "can this be shown?"."""
    return True


@dataclasses.dataclass(frozen=True)
class Control:
    """A switch above a chart, such as Groups / Categories.

    Attributes:
        key: Its short name, unique within the visual.
        label: The words in front of it.
        options: The choices, as (value, words shown).
        usual: The value it starts with.
        is_tick_box: True for one box to tick instead of a row of choices. Its two
            values are False (not ticked) and True, and `label` stands beside it.
        is_in_date_menu: True when the choice belongs to the dates, such as "One bar
            per: Week / Month". It is then shown inside the date menu.
        button_word: For a switch in the date menu: the word the date button puts in
            front of the chosen option, as in "Last 12 months, by month". "" adds
            nothing.
        shows_label: True writes `label` in front of the switch, for two switches that
            would otherwise be hard to tell apart.
        not_in_focus: True hides the switch while the visual shows one part only,
            where it would change nothing.
        can_show: Whether the switch makes sense for these people. `can_compare_people`
            hides it from somebody who lives alone.
        when_hidden: The value that counts while it is hidden; None means the usual one.
    """

    key: str
    label: str
    options: tuple[tuple[object, str], ...]
    usual: object
    is_tick_box: bool = False
    is_in_date_menu: bool = False
    button_word: str = ""
    shows_label: bool = False
    not_in_focus: bool = False
    can_show: Callable[[Household], bool] = _always
    when_hidden: object = None

    def __post_init__(self) -> None:
        """Refuse a description that cannot work.

        Raises:
            ValueError: If `usual` or `when_hidden` is not one of the options, a tick
                box has other values than False and True or stands in the date menu, a
                switch outside the date menu asks for words on the date button, or one
                inside it can be hidden (the menu does not know the people).
        """
        if self.when_hidden is not None and self.when_hidden not in self.values():
            raise ValueError(f"{self.key}: {self.when_hidden!r} is not an option")
        if self.is_in_date_menu and self.can_show is not _always:
            raise ValueError(f"{self.key}: a switch in the date menu always shows")
        if self.usual not in self.values():
            raise ValueError(f"{self.key}: {self.usual!r} is not one of the options")
        if self.is_tick_box and self.values() != (False, True):
            raise ValueError(f"{self.key}: a tick box has the values False and True")
        if self.is_tick_box and self.is_in_date_menu:
            raise ValueError(f"{self.key}: a tick box cannot stand in the date menu")
        if self.button_word and not self.is_in_date_menu:
            raise ValueError(f"{self.key}: only the date menu writes on the button")

    def values(self) -> tuple:
        """List the values that can be chosen."""
        return tuple(value for value, _words in self.options)

    def allowed(self, value: object) -> object:
        """Give `value` when it can be chosen, else the usual one.

        The kind must fit too: to Python `1 == True`, and a list would not even
        compare.
        """
        if type(value) is type(self.usual) and value in self.values():
            return value
        return self.usual

    def value_when_hidden(self) -> object:
        """Give the value that counts while nobody can see or change the switch."""
        return self.usual if self.when_hidden is None else self.when_hidden


@dataclasses.dataclass(frozen=True)
class Source:
    """Where a visual's `read` function gets its data.

    Attributes:
        connection: An open connection, for this read only.
        read_rows: Gives the converted rows for some filters. Pass it on to the
            functions of `finance/queries.py`: visuals that need the same rows then
            share one read.
        focus: The group or category a chart that can focus is asked to show, or None.
    """

    connection: sqlite3.Connection
    read_rows: queries.RowReader
    focus: queries.ChartTarget | None = None


@dataclasses.dataclass(frozen=True)
class DrawContext:
    """What a visual's `draw` function may know besides its data.

    Attributes:
        place: The key of the place it is drawn in.
        title: The visual's title.
        period_text: The dates in words, such as "in 2026".
        filters: The dates, person, currency and refund choice the data was read with.
        controls: The value of each switch, by its key.
        group_numbers: The color number of each category group, for `theme.group_color`.
        household: The people: their names, their order and their colors.
        focus: As in `Source`; `data` was read with it.
    """

    place: str
    title: str
    period_text: str
    filters: queries.Filters
    controls: Mapping[str, object]
    group_numbers: Mapping[str, int]
    household: Household
    focus: queries.ChartTarget | None = None


def has_two_people(connection: sqlite3.Connection) -> bool:
    """Say whether a chart that compares people can be shown."""
    return can_compare_people(read_household(connection))


@dataclasses.dataclass(frozen=True)
class Visual:
    """One chart that exists, described so that any page can show it.

    Attributes:
        key: Its unique name in the catalog.
        title: The heading.
        widths: The widths it is made for: `HALF_OR_FULL` or `FULL_ONLY`.
        height: The room its outline holds before it is drawn, in pixels. A good value
            keeps the page from jumping.
        read: Reads its data: `read(source, filters, controls)`. The only part that may
            touch the database.
        draw: Turns the data into something to show: `draw(data, context)`. None means
            "nothing to show", and the frame then writes `empty_text`.
        empty_text: The quiet sentence for that case.
        subtitle: A quiet line under the title, or None.
        hint: How to click it, or None when there is no such line.
        time_zoom: True for a chart with time along the bottom that a drag zooms into.
        controls: Its switches.
        has_person: True when it has the choice Everyone / each person.
        follows_refunds: True when the refund switch changes its figures.
        can_follow: Which fields of a selected part it can highlight, such as
            `("category_group",)`. Empty: it ignores what is selected elsewhere.
        can_focus: Which fields of a clicked part make it show only that part, such
            as `("category_group", "category")`. Empty: it never focuses. A visual that
            focuses reads `Source.focus`, and draws as usual when the part holds nothing
            in its dates.
        can_show: Whether it makes sense for this household, asked when the page is
            built. A visual that says no leaves no gap.
        window: Builds the window that a button in this visual opens, or None when it
            has none. A page adds it once, however often the visual stands there.
        has_dates: False for a visual that always shows the newest day, or counts from
            a stored day on. It then has no date menu.
        first_day: Reads that stored day, or None when there is none. The refund switch
            asks it whether it could change anything.
        usual_dates: The date choice it starts with.
        date_choices: The choices its date menu offers, in their order.
    """

    key: str
    title: str
    widths: str
    height: int
    read: Callable[[Source, queries.Filters, Mapping[str, object]], object]
    draw: Callable[[object, DrawContext], Component | None]
    empty_text: str = "Nothing in these dates."
    subtitle: str | None = None
    hint: str | None = None
    time_zoom: bool = False
    controls: tuple[Control, ...] = ()
    has_person: bool = False
    follows_refunds: bool = True
    can_follow: tuple[str, ...] = ()
    can_focus: tuple[str, ...] = ()
    can_show: Callable[[sqlite3.Connection], bool] = _always
    window: Callable[[], Component] | None = None
    has_dates: bool = True
    first_day: Callable[[sqlite3.Connection], datetime.date | None] | None = None
    # `usual_dates` stands first on purpose: below the next line, the name
    # `date_choices` in this class means the list and no longer the module.
    usual_dates: str = date_choices.THIS_YEAR
    date_choices: tuple[str, ...] = date_choices.DATE_CHOICES

    def __post_init__(self) -> None:
        """Refuse a description that cannot work.

        Raises:
            ValueError: If the widths are unknown, a switch takes the person's key,
                or the date choices do not fit.
        """
        if self.widths not in WIDTHS:
            raise ValueError(f"{self.key}: widths must be one of {WIDTHS}")
        if any(control.key == PERSON_CONTROL for control in self.controls):
            raise ValueError(f"{self.key}: use has_person for the person choice")
        if not set(self.date_choices) <= set(ALL_DATE_CHOICES):
            raise ValueError(f"{self.key}: dates must be among {ALL_DATE_CHOICES}")
        if self.usual_dates not in self.date_choices:
            raise ValueError(f"{self.key}: the usual dates are not offered")


@dataclasses.dataclass(frozen=True)
class PlacedVisual:
    """One appearance of a visual on a page.

    Attributes:
        place: The place's key, unique on its page: small letters, digits and "-".
        visual: The visual's key in the catalog.
        anchor: The address that leads to it (`map` for `/#map`), or None.
        own_row: True keeps it from sharing a row, on this page only. The visual does
            not know it.
    """

    place: str
    visual: str
    anchor: str | None = None
    own_row: bool = False

    def __post_init__(self) -> None:
        """Refuse a place key that could not be used in an id.

        Raises:
            ValueError: If it holds anything but small letters, digits and "-".
        """
        if _PLACE_PATTERN.fullmatch(self.place) is None:
            raise ValueError(f"{self.place!r} is not a good key for a place")


def _day(text: object) -> datetime.date | None:
    """Read a stored date, or None when it is not one."""
    if not isinstance(text, str):
        return None
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        return None


@dataclasses.dataclass(frozen=True)
class PlaceSettings:
    """What a person chose at one place.

    Attributes:
        dates: One of the visual's `date_choices`. The choice is kept, not its dates,
            so "this year" is right again on January 1.
        start: The first day of a custom range, else None.
        end: The last day of a custom range, else None.
        person: Everyone, or one person's id.
        controls: The value of each switch, by its key.
    """

    dates: str = date_choices.THIS_YEAR
    start: datetime.date | None = None
    end: datetime.date | None = None
    person: str = queries.EVERYONE
    controls: Mapping[str, object] = dataclasses.field(default_factory=dict)

    @classmethod
    def usual(cls, visual: Visual) -> PlaceSettings:
        """Give the settings a visual starts with."""
        controls = {control.key: control.usual for control in visual.controls}
        return cls(dates=visual.usual_dates, controls=controls)

    @classmethod
    def from_store(
        cls, visual: Visual, data: object, household: Household
    ) -> PlaceSettings:
        """Read what the browser kept. Anything damaged counts as the usual setting.

        Args:
            visual: The visual at this place (it knows its switches).
            data: What the browser sent; it may be anything.
            household: The people; somebody it does not know counts as everyone.

        Returns:
            Settings that are safe to use.
        """
        if not isinstance(data, dict):
            return cls.usual(visual)
        dates, start, end = data.get("dates"), None, None
        if not isinstance(dates, str) or dates not in visual.date_choices:
            dates = visual.usual_dates
        if dates == date_choices.CUSTOM:
            start, end = _day(data.get("start")), _day(data.get("end"))
            if start is None or end is None or start > end:
                dates, start, end = visual.usual_dates, None, None

        person = data.get("person")
        if not visual.has_person or not household.is_person(person):
            person = queries.EVERYONE

        kept = data.get("controls")
        kept = kept if isinstance(kept, dict) else {}
        controls = {
            control.key: control.allowed(kept.get(control.key))
            for control in visual.controls
        }
        return cls(dates, start, end, person, controls)

    def in_effect(self, visual: Visual, household: Household) -> PlaceSettings:
        """Give the settings that count now, which may differ from the ones kept.

        A switch that is hidden from one person must not go on counting: a chart that
        was set to "Ben" would stay narrowed with nothing to change it back. But the
        choice itself stays kept, for when a second person is there again. So only
        reading, drawing and links use this answer, and it is never stored.

        Args:
            visual: The visual at this place.
            household: The people, who decide what is hidden.

        Returns:
            The same settings, with the value that counts for each hidden switch.
        """
        controls = dict(self.controls)
        for control in visual.controls:
            if not control.can_show(household):
                controls[control.key] = control.value_when_hidden()
        person = self.person if can_compare_people(household) else queries.EVERYONE
        return dataclasses.replace(self, person=person, controls=controls)

    def as_store(self) -> dict:
        """Write the settings as the small dict the browser keeps."""
        return {
            "dates": self.dates,
            "start": self.start.isoformat() if self.start else None,
            "end": self.end.isoformat() if self.end else None,
            "person": self.person,
            "controls": dict(self.controls),
        }

    def date_range(self, today: datetime.date) -> tuple[datetime.date, datetime.date]:
        """Give the first and last day the chosen dates stand for today."""
        return date_choices.dates_of(self.dates, today, self.start, self.end)

    def filters(
        self, visual: Visual, today: datetime.date, refunds: str
    ) -> queries.Filters:
        """Turn the settings into the filters `finance/` takes.

        Args:
            visual: The visual at this place.
            today: Today's date.
            refunds: The page's refund choice. A visual that does not follow it always
                counts refunds the usual way.

        Returns:
            The filters, in US dollars.
        """
        start, end = self.date_range(today)
        return queries.Filters(
            start_date=start,
            end_date=end,
            person=self.person,
            refunds=refunds if visual.follows_refunds else refund_choice.WITH_PURCHASE,
        )
