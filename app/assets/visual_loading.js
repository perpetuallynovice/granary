// Gives the charts of a page their turn, one after the other.
//
// Dash loads every file in the assets folder by itself. A page of visuals opens with
// pale outlines only. This file then asks for the topmost chart, waits until it has
// arrived, and asks for the next. Charts further down wait until they come near the
// window, so opening the page never reads what nobody looks at.
//
// It finds its way by notes in the page (`data-...` attributes, written by
// `app/visuals/frame.py`): a place has `data-place`, and what is inside its body has
// `data-state`: "outline" until the chart is there, then "drawn", "empty" or "failed".
// A place with `data-plotly` holds a chart that needs the library Plotly.
(function () {
  const PLACE = "[data-place]";
  const OUTLINE = '[data-state="outline"]';
  // A chart is asked for when it is this many pixels away from the window.
  const NEAR = 300;
  // If an answer never comes (the app was stopped, say), go on after this long.
  const PATIENCE = 20000;
  // The room left above a chart that an address such as /#map leads to.
  const GAP = 8;

  const asked = new WeakSet();
  let waitingFor = null;
  let waitingSince = 0;
  let wanted = null;
  // Until when the wanted chart is kept in place. It ends early when the person moves
  // the page: then a chart must not be pulled back.
  const HOLD_TIME = 4000;
  let holdUntil = 0;
  let lastPage = null;

  function hasOutline(place) {
    return place.querySelector(OUTLINE) !== null;
  }

  function isNear(place) {
    const box = place.getBoundingClientRect();
    return box.bottom > -NEAR && box.top < window.innerHeight + NEAR;
  }

  // The place whose turn it is: the one an address leads to, else the topmost near one.
  function nextPlace() {
    const open = Array.from(document.querySelectorAll(PLACE)).filter(
      (place) => !asked.has(place) && hasOutline(place)
    );
    if (open.includes(wanted)) return wanted;
    return open.find(isNear) || null;
  }

  function isWaiting() {
    if (!waitingFor || !waitingFor.isConnected || !hasOutline(waitingFor)) return false;
    return Date.now() - waitingSince < PATIENCE;
  }

  function askForNext() {
    if (isWaiting() || !window.dash_clientside || !window.dash_clientside.set_props) return;
    waitingFor = nextPlace();
    if (!waitingFor) return;
    asked.add(waitingFor);
    waitingSince = Date.now();
    // `set_props` changes a Dash component from a script. The changed Store makes
    // Python draw this one place (`draw_place` in `app/visuals/page.py`).
    window.dash_clientside.set_props(
      { type: "visual-turn", place: waitingFor.dataset.place },
      { data: 1 }
    );
    setTimeout(askForNext, PATIENCE);
  }

  // Plotly, the library behind the line and bar charts, is a large file. Dash asks for it
  // only when such a chart has arrived. When one is near the window, the browser may
  // fetch the file at once, while Python still works on the charts. "preload" means:
  // fetch it and keep it, but do not run it. Dash runs it when it needs it.
  let libraryIsAsked = false;

  function fetchLibrary() {
    const address = window._dashPlotlyJSURL;
    if (libraryIsAsked || window.Plotly || !address) return;
    const places = Array.from(document.querySelectorAll(PLACE));
    if (!places.some((one) => one.dataset.plotly && isNear(one))) return;
    libraryIsAsked = true;
    const link = document.createElement("link");
    link.rel = "preload";
    link.as = "script";
    link.href = address;
    document.head.append(link);
  }

  // Charts above the wanted one may turn out a little higher or lower than their
  // outlines, so this is repeated after each change of the page.
  function goToWanted() {
    if (Date.now() > holdUntil || !wanted || !wanted.isConnected) return;
    // The first chart's title stands above it, as the page's heading.
    const isFirst = wanted === document.querySelector(PLACE);
    const heading = isFirst ? document.querySelector(".fern-page-heading") : null;
    const move = (heading || wanted).getBoundingClientRect().top - GAP;
    if (Math.abs(move) > 1) window.scrollBy({ top: move });
  }

  // An address such as /#map leads to the place that is called "map".
  function followAddress() {
    // The names are plain words, so nothing has to be decoded.
    const name = window.location.hash.slice(1);
    if (!name) return;
    const place = Array.from(document.querySelectorAll(PLACE)).find(
      (one) => one.dataset.anchor === name
    );
    if (!place) return;
    wanted = place;
    holdUntil = Date.now() + HOLD_TIME;
    goToWanted();
    // Forget the "#map", so that following the same link again works.
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
  }

  function lookAgain() {
    const page = document.querySelector(".fern-visuals");
    if (page !== lastPage) {
      lastPage = page;
      wanted = null;
      if (page) followAddress();
    }
    if (page) {
      fetchLibrary();
      goToWanted();
      askForNext();
    }
  }

  // Many changes at once ask for one look, just before the browser paints.
  let planned = false;
  function planLook() {
    if (planned) return;
    planned = true;
    requestAnimationFrame(() => {
      planned = false;
      lookAgain();
    });
  }

  // Clicking the name of the page you are on goes back to its top.
  document.addEventListener("click", function (event) {
    const link = event.target.closest && event.target.closest(".fern-tab a");
    if (link && lastPage && link.getAttribute("href") === window.location.pathname) {
      window.scrollTo({ top: 0 });
    }
  });

  // Any of these means: the person takes over.
  ["wheel", "touchstart", "pointerdown", "keydown"].forEach((name) =>
    window.addEventListener(name, () => { holdUntil = 0; }, { passive: true })
  );

  window.addEventListener("hashchange", () => {
    followAddress();
    planLook();
  });
  window.addEventListener("scroll", planLook, { passive: true });
  window.addEventListener("resize", planLook);
  // A "MutationObserver" calls us whenever the page's contents change: a page was
  // opened, or a chart has arrived.
  new MutationObserver(planLook).observe(document.documentElement, {
    childList: true,
    subtree: true,
  });
})();
