// Draws a category cell: the name, and a small grey "+1" when the row also belongs to
// other categories. Dash loads every file in this folder by itself.
//
// The cell's value stays the plain category name. Python puts two extra fields on the
// row (`fill_extras` in app/components/grid.py): `extras_count` and `extras_note`,
// such as "Also: Subscriptions", which shows when the mouse rests on the cell.
//
// `window.dashAgGridComponentFunctions` is where dash-ag-grid looks up a drawing
// function named in a column's `cellRenderer`. `React.createElement` builds one piece
// of the page: its kind, its settings, and what is inside it.

window.dashAgGridComponentFunctions = window.dashAgGridComponentFunctions || {};
window.dashAgGridFunctions = window.dashAgGridFunctions || {};

window.dashAgGridComponentFunctions.CategoryWithExtras = function (props) {
  const row = props.data || {};
  if (!props.value || !row.extras_count) {
    // No extras: exactly the text the cell always showed.
    return props.value === undefined ? null : props.value;
  }
  const count = React.createElement(
    "span",
    { className: "fern-extras-count" },
    "+" + row.extras_count
  );
  return React.createElement("span", { title: row.extras_note }, props.value, count);
};

// Runs when a grid gets new rows: draws the cells above again, because AG Grid skips a
// cell whose own value did not change.
window.dashAgGridFunctions.redrawCategoryCells = function (params) {
  const columns = params.api
    .getColumns()
    .filter((column) => column.getColDef().cellRenderer);
  params.api.refreshCells({ columns: columns, force: true });
};

// The window slides in for about 300 ms; a list opened sooner would sit in the wrong
// place.
const WINDOW_SLIDES_IN_MS = 400;

window.dash_clientside = window.dash_clientside || {};
window.dash_clientside.categoryWindow = {
  // Opens the "Also" list when the Categories window opens. For a transfer the box is
  // hidden (`offsetParent` is empty then), so nothing opens.
  openExtrasList: function (isOpen, boxId) {
    if (isOpen) {
      setTimeout(function () {
        const box = document.getElementById(boxId);
        if (box && box.offsetParent) {
          box.click();
        }
      }, WINDOW_SLIDES_IN_MS);
    }
  },
};
