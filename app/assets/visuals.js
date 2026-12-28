// What the visuals of a page do in the browser, without asking Python.
//
// Dash loads every file in the assets folder by itself. `visual_loading.js` decides
// WHEN a chart is loaded; this file looks after the menus above it.

window.dash_clientside = window.dash_clientside || {};

window.dash_clientside.visuals = {
  // Makes a place's menus show the settings this browser tab remembers. Dash calls it
  // with the Store's new time and contents, and then what the menus show now. It
  // answers only for menus that are wrong, so a change never goes round in circles.
  showSettings: function (_time, kept, dates, start, end, controls) {
    const same = window.dash_clientside.no_update;
    if (!kept || typeof kept !== "object") return [same, same, same, controls.map(() => same)];
    const switches = kept.controls || {};
    // The switches come as a list. Dash says which one is which in `outputs_list`.
    const outputs = window.dash_clientside.callback_context.outputs_list[3];
    const values = outputs.map(function (output, index) {
      const key = output.id.control;
      const value = key === "person" ? kept.person : switches[key];
      return value === undefined || value === controls[index] ? same : value;
    });
    return [
      kept.dates && kept.dates !== dates ? kept.dates : same,
      kept.start && kept.start !== start ? kept.start : same,
      kept.end && kept.end !== end ? kept.end : same,
      values,
    ];
  },
};

// The date menus: only one is open at a time, and a click elsewhere, Escape or a
// choice closes it. "Custom range" keeps it open, because two dates come next.
(function () {
  const MENU = "details.fern-date-menu";
  // With the arrow keys you pass by other choices, so only the mouse closes the menu.
  let usedKeys = false;

  function closeMenus(except) {
    document.querySelectorAll(MENU + "[open]").forEach(function (menu) {
      if (menu !== except) menu.open = false;
    });
  }

  document.addEventListener("pointerdown", () => { usedKeys = false; });
  document.addEventListener("click", function (event) {
    closeMenus(event.target.closest ? event.target.closest(MENU) : null);
  });
  document.addEventListener("keydown", function (event) {
    usedKeys = true;
    if (event.key !== "Escape") return;
    const menu = document.querySelector(MENU + "[open]");
    if (!menu) return;
    menu.open = false;
    menu.querySelector("summary").focus();
  });
  document.addEventListener("change", function (event) {
    if (usedKeys || event.target.type !== "radio" || event.target.value === "custom") return;
    const menu = event.target.closest(MENU);
    if (menu) menu.open = false;
  });
})();

// Selecting: hover a part of a chart to see it in every chart, click to keep it.
//
// A "part" is a small note such as {kind: "spending", category_group: "Food"}. Buttons
// carry it as `data-part`; the bars, points and bubbles of Plotly charts carry it as
// `customdata`. A line that stands for one account as a whole carries it as `meta`; it
// then fades as a whole, dots and all. A chart follows a part from another chart only when it can show it: its
// place lists the fields it knows in `data-can-follow`.
(function () {
  const PLACE = "[data-place]";
  const CHART = ".js-plotly-plot";
  const BRIGHT = "fern-part-bright";
  const DIM = "fern-part-dim";
  // `theme.POINTER_OVER_POINT_CLASS` in Python; `clickable_charts.css` draws the hand.
  const HAND = "pointer-over-point";
  // How strong everything else stays while a part is selected.
  const DIM_STRENGTH = 0.35;
  // Two clicks on one part within this time open its transactions.
  const TWO_CLICKS = 500;

  // Both are null or {place: <the place's key>, part: <the note>}.
  let selected = null;
  let hovered = null;
  let lastClick = null;
  let lastPage = null;

  // ----- Which parts belong to a selection -----

  function fieldsOf(part) {
    return Object.keys(part).filter((name) => part[name] !== null && part[name] !== undefined);
  }

  // Says whether a part of a chart belongs to the selected part: it holds everything
  // the selection names, with the same values. `canFollow` lists the fields the chart
  // knows; null means the chart where the click happened, which knows them all.
  function matches(part, selection, canFollow) {
    return fieldsOf(selection).every(function (name) {
      const isKnown = name === "kind" || canFollow === null || canFollow.includes(name);
      return isKnown && part[name] === selection[name];
    });
  }
  window.dash_clientside.visuals.matches = matches;

  function isSame(one, other) {
    return fieldsOf(one).length === fieldsOf(other).length && matches(one, other, null);
  }

  // ----- Reading the page -----

  function readNote(text) {
    try {
      return JSON.parse(text);
    } catch (_error) {
      return null;
    }
  }

  // Flight lines and the savings line stand for nothing, so they are not parts.
  function isPart(note) {
    return !!note && typeof note === "object" && !!note.kind;
  }

  function chartsOf(place) {
    return Array.from(place.querySelectorAll(CHART)).filter((chart) => chart.data && chart.on);
  }

  function partTraces(chart) {
    const found = [];
    chart.data.forEach(function (trace, index) {
      if (isPart(trace.meta)) {
        found.push({ index: index, parts: [trace.meta], trace: trace, isWhole: true });
      } else if (Array.isArray(trace.customdata) && trace.customdata.some(isPart)) {
        found.push({ index: index, parts: trace.customdata, trace: trace });
      }
    });
    return found;
  }

  // ----- Changing the look -----

  function strengthOf(trace) {
    const own = trace.marker && trace.marker.opacity;
    return typeof own === "number" ? own : 1;
  }

  // Plotly calls the bright points "selected". Each call draws the chart again, so it
  // only happens when the look really changes.
  function lookOfChart(chart, test) {
    const traces = partTraces(chart);
    if (!traces.length) return;
    const bright = traces.map(function (one) {
      if (!test) return null;
      return one.parts.map((part, i) => (isPart(part) && test(part) ? i : -1)).filter((i) => i >= 0);
    });
    const look = JSON.stringify(bright);
    const isNew = chart.lookedData !== chart.data;
    if (isNew ? !test : chart.look === look) return;
    chart.lookedData = chart.data;
    chart.look = look;
    const whole = traces.filter((one) => one.isWhole);
    if (whole.length) {
      const isDim = (one) => !!test && !one.parts.some(test);
      window.Plotly.restyle(
        chart,
        { opacity: whole.map((one) => (isDim(one) ? DIM_STRENGTH : 1)) },
        whole.map((one) => one.index)
      );
    }
    const pointed = traces.filter((one) => !one.isWhole);
    if (!pointed.length) return;
    window.Plotly.restyle(
      chart,
      {
        selectedpoints: bright.filter((_points, i) => !traces[i].isWhole),
        "selected.marker.opacity": pointed.map((one) => strengthOf(one.trace)),
        "unselected.marker.opacity": pointed.map((one) => strengthOf(one.trace) * DIM_STRENGTH),
      },
      pointed.map((one) => one.index)
    );
  }

  // Shows one place with some parts bright and the others pale. `test` null: as usual.
  // `kept` is the test for what is selected, which a screen reader hears as "pressed".
  // "Everything else" stands for the parts it holds (`data-holds`).
  function partsOf(element) {
    if (element.dataset.part) return [readNote(element.dataset.part)];
    return readNote(element.dataset.holds) || [];
  }

  function lookOfPlace(place, test, kept) {
    place.querySelectorAll("[data-part], [data-holds]").forEach(function (element) {
      const parts = partsOf(element);
      const isBright = !!test && parts.some(test);
      element.classList.toggle(BRIGHT, isBright);
      element.classList.toggle(DIM, !!test && !isBright);
      if (element.hasAttribute("aria-pressed")) {
        element.setAttribute("aria-pressed", String(!!kept && parts.some(kept)));
      }
    });
    chartsOf(place).forEach((chart) => lookOfChart(chart, test));
  }

  // The words in the middle of the ring: the selected group's, or the usual ones.
  function lookOfMiddle(place, test) {
    let found = false;
    place.querySelectorAll("[data-only-for]").forEach(function (element) {
      const isShown = !found && !!test && test(readNote(element.dataset.onlyFor));
      element.hidden = !isShown;
      found = found || isShown;
    });
    place.querySelectorAll("[data-when-none]").forEach((element) => { element.hidden = found; });
  }

  // Gives the test for one place, or null when the place stays as it is: it cannot
  // show such a part, or has none in its dates.
  function testFor(place, active) {
    if (!active) return null;
    const isOrigin = place.dataset.place === active.place;
    const canFollow = isOrigin ? null : readNote(place.dataset.canFollow) || [];
    const test = (part) => isPart(part) && matches(part, active.part, canFollow);
    const elements = Array.from(place.querySelectorAll("[data-part], [data-holds]"));
    if (elements.some((element) => partsOf(element).some(test))) return test;
    const inChart = chartsOf(place).some((chart) =>
      partTraces(chart).some((one) => one.parts.some(test))
    );
    return inChart ? test : null;
  }

  // The amount beside each total of Account Totals: the one for exactly the part that
  // is bright here. A person's amount is not the sum of the account notes that happen to
  // match, so the note has to be the same, not only fit.
  function lookOfAmounts(place, active) {
    place.querySelectorAll("[data-amount-for]").forEach(function (element) {
      const note = readNote(element.dataset.amountFor);
      element.hidden = !(active && note && isSame(note, active));
    });
  }

  function updateLook() {
    document.querySelectorAll(PLACE).forEach(function (place) {
      const kept = testFor(place, selected);
      let test = hovered ? testFor(place, hovered) || kept : kept;
      // Plotly already marks the bar under the pointer. Drawing the chart again at that
      // moment would make it flicker.
      if (hovered && hovered.place === place.dataset.place && hovered.inChart) test = kept;
      lookOfPlace(place, test, kept);
      lookOfMiddle(place, kept);
      let bright = kept ? selected.part : null;
      if (hovered && testFor(place, hovered)) bright = hovered.part;
      lookOfAmounts(place, bright);
    });
  }

  // ----- Selecting -----

  // ----- Focusing -----

  // The part a focusing place is to show alone: the selected group or category without
  // its month. null: it shows everything. `fields` are what that place can focus on.
  function focusOf(selection, fields) {
    const part = selection && selection.part;
    if (!part || part.kind !== "spending" || part.counted_person) return null;
    if (!fields.some((name) => part[name])) return null;
    const focus = { kind: part.kind };
    ["category_group", "category"].forEach(function (name) {
      if (part[name]) focus[name] = part[name];
    });
    return focus;
  }
  window.dash_clientside.visuals.focusOf = focusOf;

  // Tells every focusing place what to show. A Store is only written when it changes,
  // so a chart is drawn again only then.
  function focusPlaces() {
    document.querySelectorAll(PLACE).forEach(function (place) {
      const fields = readNote(place.dataset.canFocus) || [];
      if (!fields.length) return;
      const focus = focusOf(selected, fields);
      const written = JSON.stringify(focus);
      if ((place.focusWritten || "null") === written) return;
      place.focusWritten = written;
      const id = { type: "visual-focus", place: place.dataset.place };
      window.dash_clientside.set_props(id, { data: focus });
    });
  }

  function select(next) {
    selected = next;
    window.dash_clientside.set_props("visual-selection", { data: next });
    focusPlaces();
    updateLook();
  }

  // A click on a month of a focused chart selects "Food, March". The whole part and
  // where it was selected are remembered, so a second click goes back to it.
  let whole = null;

  function withoutMonth(part) {
    const rest = Object.assign({}, part);
    delete rest.month;
    return rest;
  }

  function isMonthOfAPart(part) {
    return !!part.month && !!(part.category || part.category_group);
  }

  function rememberWhole(place, part) {
    if (!isMonthOfAPart(part)) return;
    const rest = withoutMonth(part);
    if (selected && isSame(selected.part, rest)) whole = selected;
    else if (!whole || !isSame(whole.part, rest)) whole = { place: place, part: rest };
  }

  // The whole part, at the place where it was selected if that place still has it.
  function wholeOf(place, part) {
    const origin = whole && Array.from(document.querySelectorAll(PLACE)).find(
      (one) => one.dataset.place === whole.place
    );
    if (origin && testFor(origin, whole)) return whole;
    return { place: place, part: withoutMonth(part) };
  }

  function openRows(place, part) {
    // The time makes each request a new one, also for the same part twice.
    window.dash_clientside.set_props("visual-open", {
      data: { place: place, part: part, at: Date.now() },
    });
  }

  function click(place, part, isByHand) {
    const now = Date.now();
    const isSecond =
      isByHand && lastClick && lastClick.place === place &&
      now - lastClick.at < TWO_CLICKS && isSame(lastClick.part, part);
    lastClick = isSecond || !isByHand ? null : { place: place, part: part, at: now };
    // A balance has no transactions, so two clicks open nothing and it stays selected.
    if (isSecond && part.kind === "balance") {
      select({ place: place, part: part });
    } else if (isSecond) {
      select({ place: place, part: part });
      openRows(place, part);
    } else if (selected && isSame(selected.part, part)) {
      select(isMonthOfAPart(part) ? wholeOf(place, part) : null);
    } else {
      rememberWhole(place, part);
      select({ place: place, part: part });
    }
  }

  // After a chart was drawn again, the selected part may be gone (other dates, or the
  // refund switch). Then nothing is selected any more.
  function forgetWhatIsGone() {
    if (!selected) return;
    const place = Array.from(document.querySelectorAll(PLACE)).find(
      (one) => one.dataset.place === selected.place
    );
    if (!place) return;
    const isDrawn = !place.querySelector('[data-state="outline"]');
    // A Plotly chart needs a moment after its place has arrived.
    const isDrawing = Array.from(place.querySelectorAll(".dash-graph")).some(
      (graph) => !graph.querySelector(CHART) || !graph.querySelector(CHART).data
    );
    if (isDrawn && !isDrawing && !testFor(place, selected)) {
      // A month of a part may be gone while the part itself is still there, so go back
      // to the whole part; a focused chart then stays focused.
      const part = selected.part;
      select(isMonthOfAPart(part) ? wholeOf(selected.place, part) : null);
    }
  }

  // ----- Listening -----

  function hover(next) {
    const isSameHover =
      (!next && !hovered) ||
      (next && hovered && next.place === hovered.place && isSame(next.part, hovered.part));
    if (isSameHover) return;
    hovered = next;
    updateLook();
  }

  function partOfElement(target) {
    const element = target && target.closest ? target.closest(PLACE + " [data-part]") : null;
    const part = element ? readNote(element.dataset.part) : null;
    return isPart(part) ? { place: element.closest(PLACE).dataset.place, part: part } : null;
  }

  function partOfEvent(chart, event) {
    const point = event && event.points && event.points[0];
    if (!point) return null;
    const line = point.data && point.data.meta;
    const part = isPart(line) ? line : point.customdata;
    if (!isPart(part)) return null;
    return { place: chart.closest(PLACE).dataset.place, part: part, inChart: true };
  }

  document.addEventListener("pointerover", function (event) {
    // A finger has no hover.
    if (event.pointerType !== "mouse" || !lastPage) return;
    // Plotly charts tell by themselves (below) which of their parts is under the pointer.
    const isOnChart = event.target.closest && event.target.closest(CHART);
    if (isOnChart && hovered && hovered.inChart) return;
    hover(partOfElement(event.target));
  });

  // The pointer left the window.
  document.documentElement.addEventListener("pointerleave", () => hover(null));

  // "Everything else" shows all the streams; "Show fewer" closes them again. Both
  // drawings are already on the page, so nothing is asked of Python.
  function openDrawing(button) {
    const chart = button.closest(PLACE);
    chart.querySelectorAll("[data-flow-state]").forEach(function (drawing) {
      drawing.hidden = drawing.dataset.flowState !== button.dataset.opens;
    });
    updateLook();
  }

  document.addEventListener("click", function (event) {
    const opener = event.target.closest && event.target.closest(PLACE + " [data-opens]");
    if (opener) {
      openDrawing(opener);
      return;
    }
    if (event.target.closest && event.target.closest(".fern-selection-clear")) {
      select(null);
      return;
    }
    const found = partOfElement(event.target);
    // `detail` counts the clicks of a mouse or finger; Enter on a button gives 0.
    if (found) click(found.place, found.part, event.detail > 0);
  });

  function watchCharts() {
    document.querySelectorAll(PLACE + " " + CHART).forEach(function (chart) {
      if (chart.watchedForParts || !chart.on) return;
      chart.watchedForParts = true;
      chart.on("plotly_hover", function (event) {
        const found = partOfEvent(chart, event);
        chart.classList.toggle(HAND, !!found);
        hover(found);
      });
      chart.on("plotly_unhover", function () {
        chart.classList.remove(HAND);
        hover(null);
      });
      chart.on("plotly_click", function (event) {
        const found = partOfEvent(chart, event);
        if (!found) return;
        // `time_zoom.js` reads this: two clicks on a part do not undo a zoom.
        chart.partClickedAt = Date.now();
        click(found.place, found.part, true);
      });
    });
  }

  // A redraw may remove the "open" drawing and keep the "closed" one as it was here,
  // still hidden: Dash only changes what differs from its own last drawing.
  function showWhatIsLeft() {
    document.querySelectorAll(PLACE).forEach(function (place) {
      const drawings = Array.from(place.querySelectorAll("[data-flow-state]"));
      if (!drawings.every((drawing) => drawing.hidden)) return;
      drawings.forEach(function (drawing) {
        if (drawing.dataset.flowState === "closed") drawing.hidden = false;
      });
    });
  }

  function lookAgain() {
    const page = document.querySelector(".fern-visuals");
    if (page !== lastPage) {
      // Another page, or a new visit: what was selected is forgotten.
      lastPage = page;
      selected = hovered = lastClick = whole = null;
    }
    if (!page) return;
    showWhatIsLeft();
    watchCharts();
    forgetWhatIsGone();
    updateLook();
  }

  // Many changes at once ask for one look, just before the browser paints.
  let planned = false;
  new MutationObserver(function () {
    if (planned) return;
    planned = true;
    requestAnimationFrame(function () {
      planned = false;
      lookAgain();
    });
  }).observe(document.documentElement, { childList: true, subtree: true });
})();
