// The "Show all" button of a chart that can be zoomed.
//
// Dash loads every file in the assets folder by itself. This one runs in the
// browser only: a zoom changes nothing but the picture, so Python never hears of
// it. Plotly does the zooming itself (the figure says which way it may zoom);
// this file only shows the button while a chart is zoomed, and undoes the zoom.
//
// The two class names are `theme.TIME_ZOOM_CHART_CLASS` and
// `theme.SHOW_ALL_CLASS` in Python.
(function () {
  const CHART = ".time-zoom-chart .js-plotly-plot";
  const BUTTON = ".fern-show-all";
  // A part clicked this shortly before belongs to the same double click.
  const PART_CLICK_TIME = 600;

  function buttonOf(chart) {
    return chart.closest(".card").querySelector(BUTTON);
  }

  // Zoomed means: the bottom axis no longer shows what it showed when this
  // figure was first drawn.
  function isZoomed(chart) {
    const axis = chart._fullLayout.xaxis;
    const full = chart.fullView;
    if (!full || axis.autorange === true) return false;
    return String(axis.range) !== String(full.range);
  }

  // Runs after every drawing and every zoom. New data means a new figure (a
  // filter changed), which always starts whole, so remember that view.
  function update(chart) {
    const axis = chart._fullLayout && chart._fullLayout.xaxis;
    if (!axis) return;
    if (chart.drawnData !== chart.data) {
      chart.drawnData = chart.data;
      chart.fullView = { range: axis.range.slice(), autorange: axis.autorange };
    }
    buttonOf(chart).hidden = !isZoomed(chart);
  }

  function showAll(chart) {
    if (!isZoomed(chart)) return;
    const full = chart.fullView;
    // "autorange" lets Plotly fit the data; a chart that set its own ends
    // (the People chart) gets those ends back.
    const change = full.autorange === true
      ? { "xaxis.autorange": true }
      : { "xaxis.range": full.range.slice() };
    window.Plotly.relayout(chart, change);
  }

  // Start listening to any chart that has appeared since the last look.
  function watchNewCharts() {
    document.querySelectorAll(CHART).forEach(function (chart) {
      if (chart.watchedForZoom || !chart.on) return;
      chart.watchedForZoom = true;
      chart.on("plotly_afterplot", () => update(chart));
      chart.on("plotly_relayout", () => update(chart));
      // Plotly's own reset is switched off for these charts (`chart_card.py`),
      // because it can go back to an older figure's ends.
      chart.on("plotly_doubleclick", function () {
        // Two clicks on a bar or point open its transactions (`visuals.js`).
        const clickedPart = Date.now() - (chart.partClickedAt || 0) < PART_CLICK_TIME;
        if (!clickedPart) setTimeout(() => showAll(chart), 0);
      });
      update(chart);
    });
  }

  document.addEventListener("click", function (event) {
    const button = event.target.closest(BUTTON);
    if (button) showAll(button.closest(".card").querySelector(".js-plotly-plot"));
  });

  // A "MutationObserver" calls us whenever the page's contents change, which is
  // how charts drawn after this file loads are found.
  new MutationObserver(watchNewCharts).observe(document.documentElement, {
    childList: true,
    subtree: true,
  });
})();
