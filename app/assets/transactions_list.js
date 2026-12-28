// The Transactions list in the browser: the lines of its opened row, the small marks
// beside a description, and its columns. Dash loads every file in this folder by itself.
// The arrow and the panel are in `opened_row.js` and the fitting of the columns is in
// `list_columns.js`; the Review list uses both as well.
//
// Python decides what is true about a row and puts it on the row (which lines it has,
// what each line reads). This file only draws it and passes a choice back.
//
// Words for a beginner:
// - A *cell renderer* is a function that draws one cell of the grid.
// - `React.createElement(kind, settings, ...inside)` builds one piece of the page.
// - *State* is a value a drawn piece remembers; changing it draws the piece again.

window.dashAgGridComponentFunctions = window.dashAgGridComponentFunctions || {};
window.dashAgGridFunctions = window.dashAgGridFunctions || {};

(function () {
  const ADD_ANOTHER = "+ add another";

  const element = React.createElement;
  const lineOfText = window.fernOpenedRow.lineOfText;

  // ---------- Names ----------

  // Python hands the names over in the grid's `context` option (`people_names.py`):
  // `people` holds the single people in order, as [id, name], and `names` the name of
  // every set of people by its id. A cell keeps the id, so that is what gets saved.
  function nameOf(context, id) {
    const names = (context && context.names) || {};
    return Object.hasOwn(names, id) ? names[id] : id || "";
  }

  function peopleOf(props) {
    return (props.context && props.context.people) || [];
  }

  window.dashAgGridFunctions.personName = function (params, field) {
    // A transfer moves your own money, so nobody "paid" it.
    if (params.data && params.data.category === "transfer") {
      return "";
    }
    const value = field ? params.data[field] : params.value;
    return nameOf(params.context, value);
  };

  // ---------- The description ----------

  window.dashAgGridComponentFunctions.TransactionDescription = function (props) {
    const row = props.data || {};
    const parts = [
      element(
        "span",
        { className: "fern-desc-text", title: props.value || "", key: "text" },
        props.value
      ),
    ];
    if (row.piece_mark) {
      parts.push(element("span", { className: "fern-piece", key: "piece" }, row.piece_mark));
    }
    // In the list behind a "Who paid" dot: "Sent to Ana".
    if (row.paid_words) {
      parts.push(element("span", { className: "fern-piece", key: "paid" }, row.paid_words));
    }
    if (row.likely_refund) {
      parts.push(
        element(
          "button",
          {
            type: "button",
            className: "fern-likely",
            key: "likely",
            onClick: function (event) {
              // Only the refund window opens, not the row.
              event.stopPropagation();
              props.setData("refund");
            },
          },
          "Refund?"
        )
      );
    }
    return element("span", { className: "fern-desc" }, parts);
  };

  // ---------- The opened row ----------

  function linkButton(props, name, text, quiet) {
    return element(
      "button",
      {
        type: "button",
        className: quiet ? "fern-line-link fern-line-link-quiet" : "fern-line-link",
        onClick: function () {
          props.setData(name);
        },
      },
      text
    );
  }

  function choiceBox(props, label, field, value, choices) {
    // A joint account's rows name several people, which cannot be chosen. It is still shown,
    // or the box would show the first choice as if that were stored.
    const offered = choices.some((choice) => choice[0] === value);
    const options = choices.map((choice) =>
      element("option", { value: choice[0], key: choice[0] }, choice[1])
    );
    if (!offered) {
      options.unshift(
        element("option", { value: value, key: value, disabled: true }, nameOf(props.context, value))
      );
    }
    return element(
      "select",
      {
        className: "form-select fern-box",
        "aria-label": label,
        value: value,
        onChange: function (event) {
          // The same path as choosing in a cell: the page saves it and checks it.
          props.node.setDataValue(field, event.target.value);
        },
      },
      options
    );
  }

  // A line a linked refund takes from its purchase is plain text.
  function choiceOrText(props, label, field, value, choices) {
    if (!props.data.follows_purchase) {
      return choiceBox(props, label, field, value, choices);
    }
    const found = choices.find(function (choice) {
      return choice[0] === value;
    });
    return element(
      "span",
      { className: "fern-value" },
      found ? found[1] : nameOf(props.context, value),
      element("span", { className: "fern-beside" }, "from its purchase")
    );
  }

  // The note box. Enter or leaving it saves; Esc puts the old note back.
  function NoteBox(props) {
    const stored = props.data.notes || "";
    const [draft, setDraft] = React.useState(stored);
    const kept = React.useRef({ draft: stored, stored: stored });
    React.useEffect(
      function () {
        setDraft(stored);
        kept.current = { draft: stored, stored: stored };
      },
      [stored]
    );

    function save() {
      const note = kept.current;
      if (note.draft !== note.stored) {
        note.stored = note.draft;
        props.node.setDataValue("notes", note.draft);
      }
    }

    // A row that leaves the screen while a note is half typed saves it first.
    React.useEffect(function () {
      return save;
    }, []);

    return element("input", {
      type: "text",
      className: "form-control fern-box",
      "aria-label": "Note",
      value: draft,
      onChange: function (event) {
        kept.current.draft = event.target.value;
        setDraft(event.target.value);
      },
      onBlur: save,
      onKeyDown: function (event) {
        if (event.key === "Enter") {
          event.target.blur();
        }
        if (event.key === "Escape") {
          kept.current.draft = kept.current.stored;
          setDraft(kept.current.stored);
        }
      },
    });
  }

  function placeLine(props) {
    const row = props.data;
    const value = row.place_choice || "From your stays";
    const choices = props.places.map(function (name) {
      return [name, name];
    });
    const beside = row.follows_purchase ? "" : row.place_from;
    return element(
      React.Fragment,
      null,
      choiceOrText(props, "Place", "place_choice", value, choices),
      beside ? element("span", { className: "fern-beside" }, beside) : null
    );
  }

  function groupLine(props) {
    const row = props.data;
    if (!row.extras_count) {
      return lineOfText(row.category_group);
    }
    return element(
      "span",
      { className: "fern-value" },
      row.category_group,
      element("span", { className: "fern-beside" }, row.extras_note),
      element(
        "button",
        {
          type: "button",
          className: "fern-line-link",
          onClick: function () {
            // Choosing "+ add another" opens the Categories window.
            props.node.setDataValue("category", ADD_ANOTHER);
          },
        },
        "Change"
      )
    );
  }

  function countsAsLine(props) {
    const row = props.data;
    const note = row.income_note ? " (" + row.income_note + ")" : "";
    return choiceOrText(props, "Counts as", "money_in_kind", row.money_in_kind || "", [
      ["refund", "refund" + note],
      ["income", "income"],
      ["account default", "account default"],
    ]);
  }

  function breakUpLine(props) {
    const row = props.data;
    return element(
      React.Fragment,
      null,
      row.break_up_label ? linkButton(props, "break_up", row.break_up_label) : null,
      row.piece_label ? element("span", { className: "fern-beside" }, row.piece_label) : null
    );
  }

  function itemLine(props) {
    const row = props.data;
    if (row.follows_purchase) {
      return element(
        "span",
        { className: "fern-value" },
        row.item_line,
        element("span", { className: "fern-beside" }, "from its purchase")
      );
    }
    return linkButton(props, "item", row.item_line);
  }

  // For each line name: its label and how its value is drawn.
  const LINES = {
    full_text: ["Full text", (props) => lineOfText(props.data.description)],
    note: ["Note", (props) => element(NoteBox, props)],
    group: ["Group", groupLine],
    paid_by: [
      "Paid by",
      (props) => choiceOrText(props, "Paid by", "paid_by", props.data.paid_by, peopleOf(props)),
    ],
    funded_by: [
      "Funded by",
      (props) =>
        choiceOrText(props, "Funded by", "funded_by", props.data.funded_by || "", [
          ["", "whoever paid"],
          ...peopleOf(props),
        ]),
    ],
    for: ["For", (props) => window.fernCostFor.line(props, choiceBox)],
    counts_as: ["Counts as", countsAsLine],
    gift: ["Gift for", (props) => window.fernCostFor.giftLine(props, choiceBox)],
    own_gift: ["Gift", (props) => window.fernCostFor.ownGiftLine(props, choiceBox)],
    place: ["Place", placeLine],
    category_from: ["Category from", (props) => lineOfText(props.data.category_label)],
    converted: [(row) => "In " + row.reporting_currency, (props) => lineOfText(props.data.converted_text)],
    account: ["Account", (props) => lineOfText(props.data.account_name)],
    date: ["Date", (props) => lineOfText(props.data.txn_date)],
    refund: ["Refund", (props) => linkButton(props, "refund", props.data.refund_line)],
    item: ["Item", itemLine],
    break_up: ["Break up", breakUpLine],
    transfer: ["Transfer with", (props) => lineOfText(props.data.transfer_label)],
    // Money of a brokerage account; its mark is changed on its own page.
    marked: [
      "Marked on",
      () => element("a", { className: "fern-line-link", href: "/investments/money" }, "Brokerage money"),
    ],
    delete: ["Delete", (props) => linkButton(props, "delete", "Delete", true)],
  };
  const CONNECT = ["refund", "item", "break_up", "transfer"];

  const openedRow = window.fernOpenedRow.make({
    lines: LINES,
    groups: [
      { title: "Details", holds: (name) => name !== "delete" && !CONNECT.includes(name) },
      { title: "Connect", holds: (name) => CONNECT.includes(name) },
      { title: null, holds: (name) => name === "delete", quiet: true },
    ],
    columnOf: { account: "account_name", date: "txn_date" },
  });
  window.dashAgGridComponentFunctions.TransactionArrow = openedRow.Arrow;
  window.dashAgGridFunctions.openRowHeight = openedRow.rowHeight;
  window.dashAgGridFunctions.openedRowKeys = openedRow.rowKeys;

  // ---------- Which columns fit ----------

  const fitting = window.fernListColumns.make(
    {
      gridId: "transactions-grid",
      alsoId: "transactions-also",
      always: [
        { colId: "ag-Grid-SelectionColumn", wide: 48, narrow: 40 },
        { colId: "amount_cents", wide: 140, narrow: 122 },
        { colId: "txn_date", wide: 120, narrow: 108 },
        { colId: "category", wide: 190, narrow: 140 },
        { colId: "account_name", wide: 170, narrow: 112 },
        { colId: "arrow", wide: 48, narrow: 40 },
      ],
      leavesBelow: { account_name: 890, txn_date: 760 },
      // The order is fixed: a column never joins before the one above it.
      wider: [
        { colId: "category_group", width: 160 },
        { colId: "paid_by", width: 110 },
        { colId: "place_choice", width: 160 },
        { colId: "item_text", width: 190 },
        { colId: "notes", width: 260 },
      ],
      descriptionKeeps: 360,
    },
    openedRow
  );
  window.dashAgGridFunctions.fitColumns = fitting.fitSoon;
  window.dashAgGridFunctions.afterEditing = fitting.afterEditing;
  window.dashAgGridFunctions.afterFilter = fitting.afterFilter;
  window.dashAgGridFunctions.afterSort = fitting.afterSort;
  window.dashAgGridFunctions.afterRows = fitting.afterRows;

  window.dash_clientside = window.dash_clientside || {};
  window.dash_clientside.transactionsList = {
    fitWhenRowsArrive: fitting.fitWhenRowsArrive,
  };
})();
