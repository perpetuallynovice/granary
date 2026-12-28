// How much of the window the pinned filter bar takes, for the height of the long lists.
//
// A list of transactions on a full page is as tall as the window less that room
// (`PAGE_LIST_HEIGHT` in `app/theme.py`). On Transactions and Review it also leaves
// room for the "ticked / Change category" line above it (`LINE_LIST_HEIGHT`). The bar's height is not fixed: on a narrower
// window its choices wrap onto a second line, the Review page hides it, and on a phone
// it is not pinned at all. So it is measured here and handed to the style sheet.
//
// Words for a beginner:
// - A *sticky* element scrolls with the page until it reaches the top of the window, and
//   then stays there. We call that "pinned".
// - A *CSS variable* is a named value (`--fern-pinned-room`) that style rules can read.
// - `requestAnimationFrame` asks the browser to run a function just before it next
//   draws the screen.
// - A *ResizeObserver* calls a function whenever an element it watches changes size.

(function () {
  // Pixels: the page color around the pinned bar, and a margin under the list.
  const HALO = 8;
  const BOTTOM_MARGIN = 8;

  let watchedBar = null;
  let watchedLine = null;
  let waiting = false;

  // The room at the top and bottom of the window that a list must leave free.
  function pinnedRoom(bar) {
    const isPinned =
      bar !== null && bar.offsetHeight > 0 && getComputedStyle(bar).position === "sticky";
    if (!isPinned) {
      return HALO + BOTTOM_MARGIN;
    }
    const pinnedAt = parseFloat(getComputedStyle(bar).top) || 0;
    return pinnedAt + bar.offsetHeight + HALO + BOTTOM_MARGIN;
  }

  // The height of the line above the list, with the gap under it.
  function lineRoom(line) {
    return line.offsetHeight + (parseFloat(getComputedStyle(line).marginBottom) || 0);
  }

  // Tell the style sheet a value, if it has changed.
  function tell(name, pixels) {
    const style = document.documentElement.style;
    if (style.getPropertyValue(name) !== pixels + "px") {
      style.setProperty(name, pixels + "px");
    }
  }

  // Read the bar as it is now and tell the style sheet, if the room has changed.
  function measure() {
    waiting = false;
    const bar = document.querySelector(".fern-filter-bar");
    // Dash draws the bar after this file has run, so start watching it once it is there.
    if (bar !== null && bar !== watchedBar) {
      watchedBar = bar;
      observer.observe(bar);
    }
    tell("--fern-pinned-room", pinnedRoom(bar));

    // The line wraps on a narrow window, so its height is watched too.
    const line = document.querySelector(".fern-transactions-line");
    if (line !== null && line !== watchedLine) {
      watchedLine = line;
      observer.observe(line);
    }
    if (line !== null) {
      tell("--fern-line-room", lineRoom(line));
    }
  }

  // Measure just before the next repaint. Changing a size from inside the observer
  // itself makes the browser report an error.
  function measureSoon() {
    if (!waiting) {
      waiting = true;
      window.requestAnimationFrame(measure);
    }
  }

  const observer = new ResizeObserver(measureSoon);
  // The page's body changes size when a page is drawn or swapped; the window when it is
  // resized.
  observer.observe(document.body);
  window.addEventListener("resize", measureSoon);
})();
