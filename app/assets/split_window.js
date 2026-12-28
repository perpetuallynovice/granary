// The window that divides an account: of a holding's two boxes only one can be on.
//
// Dash loads every file in the assets folder by itself. The boxes are "Current use" and
// "Short-term savings" (`app/components/split_window.py`). A second click on the same box
// takes the mark away, which the browser does by itself. This only takes the older one
// away when the other is ticked. Dash puts the newest at the end of the list.
window.dash_clientside = window.dash_clientside || {};

window.dash_clientside.splitWindow = {
  keepNewest: function (ticked) {
    if (!ticked || ticked.length < 2) return window.dash_clientside.no_update;
    return [ticked[ticked.length - 1]];
  },
};
