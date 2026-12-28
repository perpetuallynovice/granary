// The Review list in the browser: its suggestion chip, the lines of its opened row and
// its columns. Dash loads every file in this folder by itself. The arrow and the panel
// are in `opened_row.js` and the fitting of the columns is in `list_columns.js`, which
// the Transactions list uses as well.
//
// Python writes every text and decides which lines a row has. This file only draws them
// and passes a choice back. The words "cell renderer" and `React.createElement` are
// explained at the top of `opened_row.js`.
//
// It also gives the page this tab's code (see `app/components/review_session.py`).

window.dashAgGridComponentFunctions = window.dashAgGridComponentFunctions || {};
window.dashAgGridFunctions = window.dashAgGridFunctions || {};

(function () {
  const element = React.createElement;
  const lineOfText = window.fernOpenedRow.lineOfText;

  // ---------- The cells ----------

  window.dashAgGridComponentFunctions.ReviewDescription = function (props) {
    const row = props.data || {};
    const parts = [
      element(
        "span",
        { className: "fern-desc-text", title: props.value || "", key: "text" },
        props.value
      ),
    ];
    [row.piece_mark, row.delayed_mark].forEach(function (mark) {
      if (mark) {
        parts.push(element("span", { className: "fern-piece", key: mark }, mark));
      }
    });
    return element("span", { className: "fern-desc" }, parts);
  };

  // "HARBOUR HARDWARE, 2026-12-03?": a long shop name is cut, the date never is.
  function purchaseParts(text) {
    const comma = text.lastIndexOf(", ");
    return [
      element("span", { key: "shop" }, text.slice(0, comma + 1)),
      element("span", { key: "date" }, text.slice(comma + 2)),
    ];
  }

  // A green chip with the category, grey words without one, or a likely purchase, which
  // is a button that opens the refund window.
  window.dashAgGridComponentFunctions.ReviewSuggestion = function (props) {
    const row = props.data || {};
    if (row.is_purchase) {
      return element(
        "button",
        {
          type: "button",
          className: "fern-suggestion fern-purchase",
          title: props.value,
          onClick: function (event) {
            event.stopPropagation();
            // The count makes every click a new value, so the same row can be asked
            // for twice.
            props.setData({ clicked: Date.now() });
          },
        },
        purchaseParts(props.value)
      );
    }
    if (!row.suggested_category) {
      return element("span", { className: "fern-review-quiet" }, props.value);
    }
    const extras = row.extras_count
      ? element("span", { className: "fern-extras-count" }, "+" + row.extras_count)
      : null;
    return element(
      "span",
      { title: row.extras_note || props.value, className: "fern-chip-holder" },
      element("span", { className: "fern-suggestion" }, props.value),
      extras
    );
  };

  // ---------- The opened row ----------

  function categoryBox(props) {
    const field = "chosen_category";
    const options = props.choices.map((name) =>
      element("option", { value: name, key: name }, name)
    );
    options.unshift(
      element("option", { value: "", key: "", disabled: true }, "Choose a category")
    );
    return element(
      "select",
      {
        className: "form-select fern-box",
        "aria-label": "Category",
        value: props.data[field] || "",
        onChange: function (event) {
          const chosen = event.target.value;
          // The page hears this change and saves it. The cell itself stays empty, so
          // the same choice can be made again after a refusal.
          props.node.setDataValue(field, chosen);
          props.node.updateData(Object.assign({}, props.data, { [field]: null }));
        },
      },
      options
    );
  }

  const openedRow = window.fernOpenedRow.make({
    lines: {
      full_text: ["Full text", (props) => lineOfText(props.data.description)],
      claude: ["Claude's note", (props) => lineOfText(props.data.claude_text)],
      category: ["Category", categoryBox],
      why: ["Waiting because", (props) => lineOfText(props.data.why)],
      note: ["Your note", (props) => lineOfText(props.data.notes)],
      account: ["Account", (props) => lineOfText(props.data.account_name)],
      place: ["Location", (props) => lineOfText(props.data.place_name)],
      date: ["Date", (props) => lineOfText(props.data.txn_date)],
    },
    groups: [{ title: null, holds: () => true }],
    columnOf: { place: "place_name", date: "txn_date" },
  });
  window.dashAgGridComponentFunctions.ReviewArrow = openedRow.Arrow;
  window.dashAgGridFunctions.reviewRowHeight = openedRow.rowHeight;
  window.dashAgGridFunctions.reviewRowKeys = openedRow.rowKeys;

  // ---------- Which columns fit ----------

  const PURCHASE_WIDTH = 190;
  const fitting = window.fernListColumns.make(
    {
      gridId: "review-grid",
      alsoId: "review-also",
      always: [
        { colId: "ag-Grid-SelectionColumn", wide: 48, narrow: 40 },
        { colId: "amount_cents", wide: 140, narrow: 122 },
        { colId: "suggestion", wide: 230, narrow: 150 },
        { colId: "txn_date", wide: 120, narrow: 108 },
        { colId: "place_name", wide: 170, narrow: 110 },
        { colId: "arrow", wide: 48, narrow: 40 },
      ],
      leavesBelow: { place_name: 890, txn_date: 760 },
      wider: [],
      descriptionKeeps: 0,
      ownOrder: true,
      // On Refunds there are no tick boxes, and a shop with a date needs more room.
      adjust: function (api, states) {
        if (api.getColumn("ag-Grid-SelectionColumn")) {
          return states;
        }
        return states.map((state) =>
          state.colId === "suggestion" && state.width < PURCHASE_WIDTH
            ? Object.assign({}, state, { width: PURCHASE_WIDTH })
            : state
        );
      },
    },
    openedRow
  );
  window.dashAgGridFunctions.fitReviewColumns = fitting.fitSoon;
  window.dashAgGridFunctions.afterReviewFilter = fitting.afterFilter;
  window.dashAgGridFunctions.afterReviewSort = fitting.afterSort;
  window.dashAgGridFunctions.afterReviewRows = function (params) {
    // A cell is only drawn again when its own value changes, but "delayed" or "+1" can
    // change while the text beside it stays.
    params.api.refreshCells({ columns: ["description", "suggestion"], force: true });
    fitting.afterRows(params);
  };

  // ---------- This tab's code ----------

  const STORED_AS = "fern-review-tab";
  // Used when the browser refuses its session storage. It lasts until a reload.
  let codeOfThisPage = null;

  function newCode() {
    const numbers = window.crypto.getRandomValues(new Uint32Array(4));
    return Array.from(numbers, (number) => number.toString(16)).join("");
  }

  function tabCode() {
    try {
      let code = window.sessionStorage.getItem(STORED_AS);
      if (!code) {
        code = newCode();
        window.sessionStorage.setItem(STORED_AS, code);
      }
      return code;
    } catch (refused) {
      codeOfThisPage = codeOfThisPage || newCode();
      return codeOfThisPage;
    }
  }

  // Writes the order of the cards into the address, so that a reload keeps it.
  // `replaceState` changes the address without loading the page again.
  function keepOrder(view) {
    const address = new URL(window.location.href);
    if (view.oldest_first) {
      address.searchParams.set("order", "oldest");
    } else {
      address.searchParams.delete("order");
    }
    window.history.replaceState(window.history.state, "", address);
  }

  window.dash_clientside = window.dash_clientside || {};
  window.dash_clientside.reviewPage = {
    keepOrder: keepOrder,
    // Review Mode has no list to fit.
    fitWhenDrawn: function (body, view) {
      if (!view.is_cards) {
        fitting.fitWhenRowsArrive();
      }
    },
    tabCode: tabCode,
  };
})();
