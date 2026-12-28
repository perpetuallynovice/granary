// Whom a cost is for: the line "For" of an opened row, and the column "For" of Break up.
// The line "Gift for" of an income is drawn the same way. Somebody who lives alone has
// the line "Gift" instead, with yes and no.
// Dash loads every file in this folder by itself, in alphabetical order, so this one is
// there before `transactions_list.js` uses it.
//
// A cell holds the ids of the people as one text, such as "J,M" ("" means nothing was
// chosen). Python writes that text and reads it back (`people_names.py`), and gives the
// words for the menu in the grid's `context` option.
//
// With two people there is a menu. From three people on there is a tick box for
// each person, because a menu with every possible group would be too long.

window.dashAgGridComponentFunctions = window.dashAgGridComponentFunctions || {};
window.dashAgGridFunctions = window.dashAgGridFunctions || {};

(function () {
  const LIKE_THE_RECEIPT = "Like the receipt";
  const NOT_A_GIFT = "Not a gift";
  const OWN_GIFT = "yes";
  const SEPARATOR = ",";

  const element = React.createElement;

  function peopleIn(value) {
    return value ? value.split(SEPARATOR) : [];
  }

  // The words for a choice of the menu. Anything else is said with the names.
  function wordsFor(context, value) {
    const known = (context.for_choices || []).find((choice) => choice[0] === value);
    if (known) {
      return known[1];
    }
    const chosen = peopleIn(value);
    const names = context.people
      .filter((person) => chosen.includes(person[0]))
      .map((person) => person[1]);
    return names.join(", ");
  }

  window.dashAgGridFunctions.forWords = function (params) {
    return params.value ? wordsFor(params.context, params.value) : LIKE_THE_RECEIPT;
  };

  // One tick box per person. Every tick is saved at once, so the row under the boxes
  // always says what is stored.
  function boxes(context, value, onChange) {
    const chosen = peopleIn(value);
    return context.people.map(function (person) {
      const [id, name] = person;
      return element(
        "label",
        { className: "fern-for-box", key: id },
        element("input", {
          type: "checkbox",
          className: "form-check-input",
          checked: chosen.includes(id),
          onChange: function (event) {
            const now = event.target.checked
              ? [...chosen, id]
              : chosen.filter((one) => one !== id);
            // In the order of the people, so the same choice is always the same text.
            const ordered = context.people.map((one) => one[0]).filter((one) => now.includes(one));
            onChange(ordered.join(SEPARATOR));
          },
        }),
        name
      );
    });
  }

  // The line "For" of an opened row. `choiceBox` draws a menu as the other lines have it.
  function line(props, choiceBox) {
    const row = props.data;
    if (row.follows_purchase) {
      return element("span", { className: "fern-value" }, row.for_words + ", like its purchase");
    }
    const save = (value) => props.node.setDataValue("for_people", value);
    const beside = row.for_is_default
      ? element("span", { className: "fern-beside" }, "default")
      : null;
    if (props.context.ticks) {
      return element(
        "div",
        { className: "fern-for-boxes", role: "group", "aria-label": "For" },
        boxes(props.context, row.for_people, save),
        beside
      );
    }
    const choice = choiceBox(props, "For", "for_people", row.for_people, props.context.for_choices);
    return element(React.Fragment, null, choice, beside);
  }

  // The line "Gift for" of an income. Nobody chosen means that it is no gift.
  function giftLine(props, choiceBox) {
    const value = props.data.gift_people;
    const save = (chosen) => props.node.setDataValue("gift_people", chosen);
    if (props.context.ticks) {
      return element(
        "div",
        { className: "fern-for-boxes", role: "group", "aria-label": "Gift for" },
        boxes(props.context, value, save),
        value ? null : element("span", { className: "fern-beside" }, NOT_A_GIFT)
      );
    }
    const choices = [["", NOT_A_GIFT], ...props.context.for_choices];
    return choiceBox(props, "Gift for", "gift_people", value, choices);
  }

  // The line "Gift" for one person. "yes" names nobody: Python finds out who it is
  // (`people_names.OWN_GIFT` is the same word).
  function ownGiftLine(props, choiceBox) {
    const value = props.data.gift_people ? OWN_GIFT : "";
    return choiceBox(props, "Gift", "gift_people", value, [["", "No"], [OWN_GIFT, "Yes"]]);
  }

  // The cell of Break up from three people on. Without a tick it is like the receipt.
  window.dashAgGridComponentFunctions.ForBoxes = function (props) {
    const save = (value) => props.node.setDataValue("for_people", value);
    return element(
      "div",
      { className: "fern-for-boxes", role: "group", "aria-label": "For" },
      boxes(props.context, props.value, save),
      props.value ? null : element("span", { className: "fern-beside" }, LIKE_THE_RECEIPT)
    );
  };

  window.fernCostFor = { line: line, giftLine: giftLine, ownGiftLine: ownGiftLine };
})();
