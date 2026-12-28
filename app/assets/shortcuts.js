// Keyboard shortcuts: a key presses a button. Dash loads this file by itself.
//
// Python puts the key on the button (`data-shortcut="Enter"`, see
// `app/components/shortcut_keys.py`) and marks the place where shortcuts work
// (`data-shortcut-area`). This file looks for the button with the typed key and clicks
// it. It knows no action by name, and it can do nothing that the button could not.
//
// Most of the file is about when a key must NOT act: `mayAct` has one line per reason.
//
// The second half is for the Settings page: after a click on a key it waits for the
// next key and hands it to Python, which decides whether it may be used.

(function () {
  const AREA = "[data-shortcut-area]";
  // Where keys belong to what is being typed or chosen.
  const TYPING =
    "input, textarea, select, [contenteditable='true'], [role='combobox']," +
    " [role='listbox'], [role='option'], .dash-dropdown, .dash-dropdown-content";
  // Things that have an Enter and a space bar of their own.
  const PRESSABLE = "button, a[href], summary, [role='button']";
  // An open window, or the open list of a drop-down.
  const OPEN_ABOVE = ".modal, .modal-backdrop, .dash-dropdown-content";

  // How a key is written: what it types, in small letters, or its name.
  function nameOf(event) {
    return event.key.length === 1 ? event.key.toLowerCase() : event.key;
  }

  function hasModifier(event) {
    return event.metaKey || event.ctrlKey || event.altKey;
  }

  function focusIsIn(selector) {
    const focused = document.activeElement;
    return Boolean(focused && focused.closest(selector));
  }

  // ---------- One press at a time ----------

  // After a press the shortcuts wait until its work is done. Dash switches the whole
  // area off while it saves (it is a "fieldset") and on again when the answer is there,
  // also after a failure. The area must have been on for a moment, because it takes an
  // instant until the saving starts, and another until the next card is drawn.
  const LOOK_EVERY_MS = 40;
  const QUIET_LOOKS = 4;
  let isLocked = false;

  function isSaving(area) {
    return area.matches(":disabled") || area.hasAttribute("data-saving");
  }

  function lockUntilQuiet() {
    if (isLocked) {
      return;
    }
    isLocked = true;
    let quiet = 0;
    const timer = window.setInterval(function () {
      const area = document.querySelector(AREA);
      quiet = area && isSaving(area) ? 0 : quiet + 1;
      if (quiet >= QUIET_LOOKS) {
        window.clearInterval(timer);
        isLocked = false;
      }
    }, LOOK_EVERY_MS);
  }

  // A choice made with the mouse locks the keys as well.
  document.addEventListener(
    "click",
    function (event) {
      const button = event.target.closest && event.target.closest("button");
      if (button && button.closest(AREA)) {
        lockUntilQuiet();
      }
    },
    true
  );

  // ---------- May this key act? ----------

  function mayAct(event, area) {
    if (event.repeat) return false; // The key is held down.
    if (hasModifier(event)) return false; // Cmd, Ctrl and Alt belong to the browser.
    if (event.isComposing) return false; // An accent is being typed.
    if (focusIsIn(TYPING)) return false;
    if (document.querySelector(OPEN_ABOVE)) return false;
    // A button that was reached with Tab keeps its own Enter and space bar.
    const isOwnKey = event.key === "Enter" || event.key === " ";
    if (isOwnKey && focusIsIn(PRESSABLE)) return false;
    return !isLocked && !isSaving(area);
  }

  function buttonFor(area, key) {
    const buttons = Array.from(area.querySelectorAll("[data-shortcut]"));
    return buttons.find(
      (button) =>
        button.dataset.shortcut === key &&
        !button.matches(":disabled") &&
        button.getClientRects().length > 0
    );
  }

  // A held Enter or space bar presses a focused button again and again. On a page with
  // shortcuts that would decide one card after the other, so repeats are stopped there.
  function stopRepeats(event, area) {
    const isShortcut = Boolean(
      area.querySelector(`[data-shortcut="${CSS.escape(nameOf(event))}"]`)
    );
    const pressesButtons = event.key === "Enter" || event.key === " ";
    if (event.repeat && !hasModifier(event) && !focusIsIn(TYPING)) {
      if (isShortcut || pressesButtons) {
        event.preventDefault();
      }
    }
  }

  document.addEventListener("keydown", function (event) {
    const area = document.querySelector(AREA);
    if (!area || !event.key) {
      return;
    }
    stopRepeats(event, area);
    if (!mayAct(event, area)) {
      return;
    }
    const button = buttonFor(area, nameOf(event));
    if (button) {
      // Else the space bar would also scroll the page.
      event.preventDefault();
      button.click();
    }
  });

  // ---------- The focus goes back to the card ----------

  const LONGEST_WAIT_MS = 2000;

  // After a choice the focus is on the card, not on a button, so Enter means "accept"
  // again. A closing window gives the focus to the button that opened it, so this
  // waits until the window is gone.
  function focusCard() {
    const started = Date.now();
    (function look() {
      if (document.querySelector(".modal")) {
        if (Date.now() - started < LONGEST_WAIT_MS) {
          window.setTimeout(look, LOOK_EVERY_MS);
        }
        return;
      }
      const card = document.querySelector(AREA + " [data-shortcut-focus]");
      if (card && !focusIsIn(TYPING)) {
        card.focus({ preventScroll: true });
      }
    })();
  }

  // ---------- Choosing a key on Settings ----------

  const KEY_BUTTON = "[data-shortcut-action]";
  const WAITING = "fern-key-waiting";
  const LONE_KEYS = ["Shift", "Control", "Alt", "Meta", "AltGraph", "Fn", "CapsLock"];
  let waiting = null;
  let sent = 0;

  function stopWaiting() {
    if (waiting) {
      waiting.classList.remove(WAITING);
    }
    waiting = null;
  }

  // A click on a key starts the waiting; a click anywhere else ends it.
  document.addEventListener("click", function (event) {
    const button = event.target.closest && event.target.closest(KEY_BUTTON);
    stopWaiting();
    if (button && !button.disabled) {
      waiting = button;
      button.classList.add(WAITING);
    }
  });

  document.addEventListener(
    "keydown",
    function (event) {
      if (!waiting) {
        return;
      }
      if (!waiting.isConnected) {
        stopWaiting();
        return;
      }
      // The key only answers the question: it must not also press or move anything.
      event.preventDefault();
      event.stopPropagation();
      // Shift on its way to a "?" is not the answer yet; nor is the key still held
      // from the press that started the waiting.
      if (event.repeat || LONE_KEYS.includes(event.key)) {
        return;
      }
      const answer = {
        action: waiting.dataset.shortcutAction,
        key: event.key,
        with_modifier: hasModifier(event),
        // Makes the same key pressed twice two different answers for Dash.
        number: ++sent,
      };
      stopWaiting();
      window.dash_clientside.set_props("settings-pressed-key", {
        children: JSON.stringify(answer),
      });
    },
    true
  );

  window.dash_clientside = window.dash_clientside || {};
  window.dash_clientside.shortcuts = { focusCard: focusCard };
})();
