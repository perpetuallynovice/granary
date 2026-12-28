// The browser half of the app's date box (`app/components/date_box.py`).
//
// The text box is the date: what it shows is what is sent. This file only
// 1. writes a day picked in the calendar into the box,
// 2. lets the calendar mark and show the day the box holds, and
// 3. makes Escape leave the box, so a box that saves when it is left does so,
// 4. opens the calendar with the down-arrow key, without one more stop for Tab.
//
// Words for a beginner: a *clientside callback* is a Dash callback whose function runs
// here in the browser instead of in Python.

(function () {
  const MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split(" ");
  // The box the keyboard opened the calendar from, to give the cursor back to.
  let openedFrom = null;

  // Rewrite "Nov 30, 2025" or "30 Nov 2025" as YYYY-MM-DD; other text stays.
  function asNumbers(text) {
    const monthFirst = /^([a-z]{3}) (\d{1,2}), (\d{4})$/i.exec(text);
    const dayFirst = /^(\d{1,2}) ([a-z]{3}) (\d{4})$/i.exec(text);
    if (!monthFirst && !dayFirst) {
      return text;
    }
    const name = monthFirst ? monthFirst[1] : dayFirst[2];
    const day = monthFirst ? monthFirst[2] : dayFirst[1];
    const year = (monthFirst || dayFirst)[3];
    const month = MONTHS.indexOf(name.toLowerCase()) + 1;
    return `${year}-${String(month).padStart(2, "0")}-${day.padStart(2, "0")}`;
  }

  // The text as a real day written YYYY-MM-DD, or null. "2025-02-31" is no day.
  function isoDay(typed) {
    const text = asNumbers((typed || "").trim());
    if (!/^\d{4}-\d{2}-\d{2}$/.test(text)) {
      return null;
    }
    const day = new Date(text + "T00:00:00Z");
    const isReal = !Number.isNaN(day.getTime()) && day.toISOString().startsWith(text);
    return isReal ? text : null;
  }

  // Returns [the box's text, the calendar's day, the month the calendar opens on].
  function keepTogether(text, picked) {
    const keep = window.dash_clientside.no_update;
    const fired = window.dash_clientside.callback_context.triggered;
    if (fired.some((one) => one.prop_id.endsWith(".date"))) {
      // The calendar also reports "no day"; that must never empty the box.
      if (picked && openedFrom) {
        const box = openedFrom;
        openedFrom = null;
        window.setTimeout(() => box.focus(), 0);
      }
      return picked ? [picked.slice(0, 10), keep, keep] : [keep, keep, keep];
    }
    const day = isoDay(text);
    return [keep, day, day || keep];
  }

  window.dash_clientside = window.dash_clientside || {};
  window.dash_clientside.dateBoxes = { keepTogether };

  // With the mouse in use, the cursor stays where the person puts it.
  document.addEventListener("pointerdown", () => {
    openedFrom = null;
  }, true);

  document.addEventListener("keydown", (event) => {
    const holder = event.target.closest(".fern-typed-date");
    if (!holder) {
      return;
    }
    const isTextBox = event.target.parentElement === holder;
    if (event.key === "Escape" && isTextBox) {
      event.target.blur();
    }
    if (event.key === "ArrowDown" && isTextBox) {
      event.preventDefault();
      openedFrom = event.target;
      holder.querySelector(".dash-datepicker-input-wrapper").click();
      // Once it is drawn, put the cursor on a day, where the arrows move around.
      window.setTimeout(() => {
        // The day in the box; for an empty box, the first day of the month shown.
        const calendar = ".dash-datepicker-calendar ";
        const day =
          holder.querySelector(calendar + "td.dash-datepicker-calendar-date-selected") ||
          holder.querySelector(calendar + "td.dash-datepicker-calendar-date-inside");
        if (day) {
          day.focus();
        }
      }, 100);
    }
  });
})();
