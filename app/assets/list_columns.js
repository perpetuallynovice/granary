// Which columns of a list fit the window, for every list with an opened row
// (Transactions and Review), and the line that names a filter on a column that left.
// It also holds the sorting by converted amount that both lists use.
//
// It never calculates money: amounts arrive as finished text, and the only numbers
// compared are whole cents, for sorting.

window.dashAgGridFunctions = window.dashAgGridFunctions || {};

(function () {
  // Below this list width every column is a little narrower.
  const NARROW_LIST = 900;

  // Compares two rows by their converted value. A row without an exchange rate goes
  // last in both directions: the grid turns the answer round when sorting downwards,
  // so the answer for a missing rate is turned round in advance.
  window.dashAgGridFunctions.byConverted = function (a, b, nodeA, nodeB, isDescending) {
    const centsA = nodeA.data.converted_cents;
    const centsB = nodeB.data.converted_cents;
    const missingA = centsA === null || centsA === undefined;
    const missingB = centsB === null || centsB === undefined;
    if (missingA && missingB) {
      return 0;
    }
    if (missingA) {
      return isDescending ? -1 : 1;
    }
    if (missingB) {
      return isDescending ? 1 : -1;
    }
    return centsA - centsB;
  };

  // Makes the fitting of one list. `settings` holds:
  // - `gridId`, and `alsoId`: the id of the "Also filtered by ..." line; its text and
  //   its Clear button have the same id with "-text" and "-clear".
  // - `always`: the columns that are there from the start, with their two widths.
  // - `leavesBelow`: the window width below which one of those leaves the list.
  // - `wider`: columns that join when there is room, in this order. One joins only
  //   while Description still keeps `descriptionKeeps` pixels.
  // - `ownOrder`: true for a list whose rows arrive in an order of their own. Then no
  //   sorting is put back when the last one is cleared.
  // - `adjust`: optional; may change the widths once more, given the grid's `api`.
  // `openedRow` is the list's own `window.fernOpenedRow.make(...)`.
  function makeFitting(settings, openedRow) {
    let waitingForEditor = false;

    function listWidth() {
      const list = document.getElementById(settings.gridId);
      if (!list) {
        return 0;
      }
      const bar = list.querySelector(".ag-body-vertical-scroll:not(.ag-hidden)");
      return list.clientWidth - (bar ? bar.offsetWidth : 0);
    }

    function columnStates(api, width, windowWidth) {
      const narrow = width < NARROW_LIST;
      let used = 0;
      const states = settings.always.map(function (column) {
        const size = narrow ? column.narrow : column.wide;
        const hide = windowWidth < (settings.leavesBelow[column.colId] || 0);
        used += hide ? 0 : size;
        return { colId: column.colId, width: size, hide: hide };
      });
      let room = true;
      // One person has no column "Paid by": a column that is not there takes no room.
      const wider = settings.wider.filter((column) => api.getColumn(column.colId));
      wider.forEach(function (column) {
        room = room && used + column.width + settings.descriptionKeeps <= width;
        used += room ? column.width : 0;
        states.push({ colId: column.colId, width: column.width, hide: !room });
      });
      return states;
    }

    // The list opens newest first. That sort hides no rows and you did not choose it,
    // so it is never named above the list.
    function isOwnSort(column) {
      const sort = column.getSort();
      const opening = column.getColId() === "txn_date" && sort === "desc";
      return Boolean(sort) && (settings.ownOrder || !opening);
    }

    // "Also filtered by Paid by. Clear": a filter or sort on a column that left stays
    // on, and without this line rows would be missing for no visible reason.
    function hiddenButActive(api) {
      const filtered = Object.keys(api.getFilterModel());
      return api
        .getColumns()
        .filter((column) => !column.isVisible())
        .filter((column) => filtered.includes(column.getColId()) || isOwnSort(column))
        .map((column) => column.getColDef().headerName);
    }

    function writeAlsoLine(api) {
      const names = hiddenButActive(api);
      const text = names.length ? "Also filtered by " + names.join(", ") + "." : "";
      if (window.dash_clientside.set_props && document.getElementById(settings.alsoId)) {
        window.dash_clientside.set_props(settings.alsoId + "-text", { children: text });
        window.dash_clientside.set_props(settings.alsoId, { hidden: !names.length });
      }
    }

    function fit(api) {
      // Removing the column being typed in would lose the typing, so wait.
      if (api.getEditingCells().length) {
        waitingForEditor = true;
        return;
      }
      waitingForEditor = false;
      const width = listWidth();
      if (!width) {
        return;
      }
      const states = columnStates(api, width, window.innerWidth);
      const adjust = settings.adjust || ((_api, same) => same);
      api.applyColumnState({ state: adjust(api, states) });
      openedRow.redrawArrows(api);
      writeAlsoLine(api);
    }

    // A row the search or a filter took away is unticked and closed.
    function dropHiddenRows(api) {
      const shown = new Set();
      api.forEachNodeAfterFilter((node) => shown.add(node.id));
      const lost = api.getSelectedNodes().filter((node) => !shown.has(node.id));
      if (lost.length) {
        api.setNodesSelected({ nodes: lost, newValue: false });
      }
      openedRow.closeUnlessShown(api, shown);
    }

    // Wait one moment, so the grid has its new size.
    function fitSoon(params) {
      setTimeout(() => fit(params.api), 0);
    }

    function afterEditing(params) {
      if (waitingForEditor) {
        fitSoon(params);
      }
    }

    function afterFilter(params) {
      dropHiddenRows(params.api);
      writeAlsoLine(params.api);
    }

    function afterSort(params) {
      writeAlsoLine(params.api);
    }

    function afterRows(params) {
      dropHiddenRows(params.api);
      params.api.resetRowHeights();
      fitSoon(params);
    }

    document.addEventListener("click", function (event) {
      if (!event.target.closest("#" + settings.alsoId + "-clear")) {
        return;
      }
      window.dash_ag_grid.getApiAsync(settings.gridId).then(function (api) {
        const hidden = api.getColumns().filter((column) => !column.isVisible());
        const filters = api.getFilterModel();
        hidden.forEach((column) => delete filters[column.getColId()]);
        api.setFilterModel(filters);
        api.applyColumnState({
          state: hidden.filter(isOwnSort).map((column) => ({ colId: column.getColId(), sort: null })),
        });
        // With no sort left, the list goes back to newest first.
        if (!settings.ownOrder && !api.getColumns().some((column) => column.getSort())) {
          api.applyColumnState({ state: [{ colId: "txn_date", sort: "desc" }] });
        }
        writeAlsoLine(api);
      });
    });

    return {
      afterEditing: afterEditing,
      afterFilter: afterFilter,
      afterRows: afterRows,
      afterSort: afterSort,
      fitSoon: fitSoon,
      // The grid's own first events can come before Dash listens, so the columns are
      // also fitted once the rows have arrived.
      fitWhenRowsArrive: function () {
        window.dash_ag_grid.getApiAsync(settings.gridId).then(function (api) {
          fitSoon({ api: api });
        });
      },
    };
  }

  window.fernListColumns = { make: makeFitting };
})();
