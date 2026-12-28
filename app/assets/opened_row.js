// The row that opens, for every list that has one (Transactions and Review). Dash loads
// every file in this folder by itself, in alphabetical order, so this one is there
// before `review_list.js` and `transactions_list.js` use it.
//
// Python decides which lines a row has and what each reads. A list says how its lines
// are drawn; this file has everything that is the same for all lists: the arrow, the
// panel that hangs under the row, how tall the row is, and what the keys do in it.
//
// Words for a beginner:
// - A *cell renderer* is a function that draws one cell of the grid.
// - `React.createElement(kind, settings, ...inside)` builds one piece of the page.
// - *State* is a value a drawn piece remembers; changing it draws the piece again.

(function () {
  // Sizes in pixels. A row's own line is the grid's usual row height.
  const LINE_HEIGHT = 42;
  const FIRST_GUESS_HEIGHT = 320;

  const element = React.createElement;

  function lineOfText(text) {
    return element("span", { className: "fern-value" }, text);
  }

  // Makes the opened row of one list. `settings` holds:
  // - `lines`: for each line name, its label (text, or a function of the row) and how
  //   its value is drawn.
  // - `groups`: `{title, holds, quiet}`, which lines stand together. `title` may be null.
  //   `quiet` puts the group last, under a thin line, without labels.
  // - `columnOf`: lines that repeat a column, with that column's id. They are drawn
  //   only while the column is not in the list.
  function makeOpenedRow(settings) {
    // Which row is open (its `row_key`), and how tall each opened panel came out. One
    // browser window shows a list once, so plain variables are enough.
    let openKey = null;
    // Set when the arrow is pressed: that opened row may be moved into view, once.
    let showOnce = false;
    const panelHeights = {};

    // ---------- Row height ----------

    function rowHeight(params) {
      if (!params.data || params.data.row_key !== openKey) {
        return LINE_HEIGHT;
      }
      return LINE_HEIGHT + (panelHeights[openKey] || FIRST_GUESS_HEIGHT);
    }

    function redrawArrows(api) {
      api.refreshCells({ columns: ["arrow"], force: true });
    }

    function setOpenRow(api, key) {
      openKey = key;
      api.resetRowHeights();
      redrawArrows(api);
    }

    // ---------- Keys ----------

    // The grid normally moves between cells with the keys. Inside an opened row the
    // keys belong to the boxes, so this tells the grid to leave them alone. On the
    // arrow cell itself, Enter and Space open the row, and Tab steps into it.
    function rowKeys(params) {
      const event = params.event;
      if (event.target.closest(".fern-opened")) {
        return true;
      }
      const cell = event.target.closest(".ag-cell");
      const button = cell && cell.querySelector(".fern-arrow");
      if (!button) {
        return false;
      }
      if (event.key === "Enter" || event.key === " ") {
        if (event.type === "keydown" && event.target !== button) {
          event.preventDefault();
          button.click();
        }
        return true;
      }
      if (event.key === "Tab" && !event.shiftKey) {
        return event.target === cell || params.data.row_key === openKey;
      }
      return false;
    }

    // ---------- The opened row ----------

    // Some lines repeat what a column shows, so they are drawn only while the list does
    // not already show it.
    function isNeeded(name, props, rowElement) {
      const column = settings.columnOf[name];
      if (column) {
        return !props.api.getColumn(column).isVisible();
      }
      if (name === "full_text") {
        const text = rowElement && rowElement.querySelector(".fern-desc-text");
        return Boolean(text) && text.scrollWidth > text.clientWidth;
      }
      return true;
    }

    function group(props, part, names) {
      const title = part.title;
      if (!names.length) {
        return null;
      }
      const lines = names.map(function (name) {
        const [label, draw] = settings.lines[name];
        return element(
          "div",
          { className: "fern-line", key: name, "data-line": name },
          part.quiet
            ? null
            : element(
                "span",
                { className: "fern-label" },
                typeof label === "function" ? label(props.data) : label
              ),
          element("div", { className: "fern-line-value" }, draw(props))
        );
      });
      return element(
        "div",
        {
          className: part.quiet ? "fern-group fern-group-quiet" : "fern-group",
          key: title || (part.quiet ? "quiet" : "lines"),
        },
        title ? element("h3", { className: "fern-group-title" }, title) : null,
        lines
      );
    }

    // A row opened near the bottom of the list is moved to the top, so its lines show.
    function showWholeRow(api, node) {
      const view = api.getVerticalPixelRange();
      if (node.rowTop + node.rowHeight > view.bottom) {
        api.ensureIndexVisible(node.rowIndex, "top");
      }
    }

    // The groups of an opened row. It measures itself, so the row can be made
    // exactly as tall as what is in it.
    function Panel(props) {
      const box = React.useRef(null);
      const [, setDrawing] = React.useState(0);
      const drawAgain = () => setDrawing((number) => number + 1);
      const key = props.data.row_key;

      React.useEffect(function () {
        // The stored row can change under the panel (a save, or a refused change).
        props.node.addEventListener("cellChanged", drawAgain);
        props.node.addEventListener("dataChanged", drawAgain);
        const observer = new ResizeObserver(function () {
          if (!box.current) {
            return;
          }
          const height = box.current.offsetHeight;
          if (height && panelHeights[key] !== height) {
            panelHeights[key] = height;
            props.api.resetRowHeights();
          }
          if (height && showOnce) {
            showOnce = false;
            setTimeout(() => showWholeRow(props.api, props.node), 0);
          }
          drawAgain();
        });
        observer.observe(box.current);
        // The first drawing happens before the row is on the page.
        drawAgain();
        return function () {
          observer.disconnect();
          props.node.removeEventListener("cellChanged", drawAgain);
          props.node.removeEventListener("dataChanged", drawAgain);
        };
      }, []);

      const rowElement = props.eGridCell && props.eGridCell.closest(".ag-row");
      const names = (props.data.opened_lines || "")
        .split(",")
        .filter((name) => settings.lines[name] && isNeeded(name, props, rowElement));
      const width = rowElement ? rowElement.clientWidth : undefined;
      // A click in the opened row is not a click on the row's cell.
      const stop = (event) => event.stopPropagation();
      return element(
        "div",
        {
          className: "fern-opened",
          ref: box,
          style: { width: width },
          onClick: stop,
          onDoubleClick: stop,
        },
        settings.groups.map(function (part) {
          return group(props, part, names.filter(part.holds));
        })
      );
    }

    function Arrow(props) {
      const key = props.data.row_key;
      const isOpen = key === openKey;
      const button = element(
        "button",
        {
          type: "button",
          className: "fern-arrow" + (isOpen ? " fern-arrow-open" : ""),
          "aria-label": isOpen ? "Close row" : "Open row",
          "aria-expanded": isOpen,
          onClick: function (event) {
            event.stopPropagation();
            showOnce = !isOpen;
            setOpenRow(props.api, isOpen ? null : key);
          },
        },
        element("span", { className: "fern-chevron-mark" })
      );
      return element(
        React.Fragment,
        null,
        button,
        isOpen ? element(Panel, Object.assign({ key: key }, props)) : null
      );
    }

    return {
      Arrow: Arrow,
      rowHeight: rowHeight,
      rowKeys: rowKeys,
      redrawArrows: redrawArrows,
      // Closes the open row when it is not among the rows shown.
      closeUnlessShown: function (api, shown) {
        if (openKey !== null && !shown.has(openKey)) {
          setOpenRow(api, null);
        }
      },
    };
  }

  window.fernOpenedRow = { make: makeOpenedRow, lineOfText: lineOfText };
})();
