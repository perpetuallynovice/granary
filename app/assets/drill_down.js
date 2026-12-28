// Removes a narrowing from the Transactions page address once it is cleared.
// Dash loads every file in the assets folder by itself.
//
// A "clientside callback" is a Dash callback that runs in the browser instead
// of in Python. This one has to: only the browser can change the address bar.
//
// When a chart bar is clicked, the address carries the narrowing, for example
// /transactions?kind=spending&category=rent&start=2026-01-01&end=2026-12-31.
// After "Show everything" (or a date change) the narrowing is gone from the
// page, so the address must forget it too; otherwise a reload would narrow the
// list again.

window.dash_clientside = window.dash_clientside || {};

window.dash_clientside.drillDown = {
  // narrowing: the narrowing Store's data (null once it is cleared).
  forgetNarrowedAddress: function (narrowing) {
    const addressHasNarrowing = new URLSearchParams(window.location.search).has("kind");
    if (narrowing === null && addressHasNarrowing) {
      // replaceState changes the address bar WITHOUT navigating, so the page
      // (and whatever is typed in the search box) stays exactly as it is.
      window.history.replaceState(null, "", window.location.pathname);
    }
    return window.dash_clientside.no_update;
  },
};
