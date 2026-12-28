// Draws the Map and moves it, without asking Python.
//
// Dash loads every file in the assets folder by itself. Python writes an empty element,
// `.fern-map`, with a note on it (`data-map`, built in `app/visuals/map_places.py`):
// where the places and flights are, and what to write beside them. This file draws from
// that note:
//
//   * the land on a <canvas> (a picture that is painted afresh, so that thousands of
//     border points cost little),
//   * the flight lines in one <svg>,
//   * bubbles and words as ordinary buttons and boxes on top.
//
// A position is a point of a flat "world": 0 to 1 from the date line eastward and 0 to 1
// from top to bottom. The *view* says which part is on screen: `k` is how many pixels a
// world is wide, and (`x`, `y`) is the world point at the top left corner.
//
// Bubbles carry `data-part`, so hovering, selecting and opening work as in every other
// chart (`visuals.js`).

(function () {
  const SVG = "http://www.w3.org/2000/svg";
  // The most pixels a world may be wide: how far in the Map zooms. (Zooming out stops
  // when the world would be lower than the Map.)
  const CLOSEST = 60000;
  // The smallest part of a world that a first view shows, so one trip is not zoomed
  // in on absurdly.
  const LEAST_SPAN = 0.06;
  const FIT_EDGE = { across: 90, down: 45 };
  const BUTTON_ZOOM = 1.6;
  const WHEEL_SPEED = 0.0015;
  const KEY_STEP = 60;
  // A pointer that moved further than this while pressed was dragging, not clicking.
  const DRAG_PIXELS = 4;
  // The words are placed again this long after the last step of a zoom.
  const SETTLE = 150;
  // Close up (more pixels per world than this) the finer outlines are drawn.
  const FINE_FROM = 5000;
  // How far a second bubble on one spot is moved aside.
  const SPOT_STEP = 14;
  const GAP = 6;
  const ALONG = [0.5, 0.35, 0.65, 0.22, 0.78];

  // What is remembered while the page is open, by the key of the place on the page.
  const views = new Map();
  const openBundles = new Map();
  let outlineRequest = null;

  // ----- Small helpers -----

  function make(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function makeSvg(tag, className) {
    const element = document.createElementNS(SVG, tag);
    if (className) element.setAttribute("class", className);
    return element;
  }

  const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

  function placeOf(element) {
    const place = element.closest("[data-place]");
    return place ? place.dataset.place : "";
  }

  // "Show upcoming flights" is kept until the tab is closed.
  const upcomingKey = (place) => "fern-map-upcoming-" + place;

  function showsUpcoming(place) {
    try {
      return window.sessionStorage.getItem(upcomingKey(place)) !== "no";
    } catch (_error) {
      return true;
    }
  }

  function keepUpcoming(place, shown) {
    try {
      window.sessionStorage.setItem(upcomingKey(place), shown ? "yes" : "no");
    } catch (_error) {
      // A browser that keeps nothing still shows the choice until the chart is redrawn.
    }
  }

  function loadOutline(address) {
    if (!outlineRequest) {
      outlineRequest = window.fetch(address)
        .then((reply) => (reply.ok ? reply.json() : null))
        .then(function (file) {
          if (!file) return null;
          // Each country piece becomes a ready-made shape, once.
          file.levels.forEach((level) => level.shapes.forEach(function (shape) {
            const path = new Path2D();
            shape.rings.forEach(function (ring) {
              path.moveTo(ring[0], ring[1]);
              for (let i = 2; i < ring.length; i += 2) path.lineTo(ring[i], ring[i + 1]);
              path.closePath();
            });
            shape.path = path;
          }));
          return file;
        })
        .catch(function () {
          // Without the outlines the places still show, on plain water.
          outlineRequest = null;
          return null;
        });
    }
    return outlineRequest;
  }

  // ----- Positions -----

  // The copy of a world position that lies nearest to the middle of the view.
  function near(x, middle) {
    return x + Math.round(middle - x);
  }

  function toScreen(map, x, y) {
    const view = map.view;
    return { x: (x - view.x) * view.k, y: (y - view.y) * view.k };
  }

  // A position on the Map's screen, taking the copy of the world nearest the middle.
  function screenOf(map, x, y) {
    return toScreen(map, near(x, map.view.x + map.width / map.view.k / 2), y);
  }

  // How many whole worlds to move a curve so that its point at `t` is the copy of the
  // world nearest the middle of the view.
  function shiftOf(map, curve, t) {
    const middle = map.view.x + map.width / map.view.k / 2;
    const x = curvePoint(curve, t).x;
    return near(x, middle) - x;
  }

  // The three points of a curve on screen, moved by `shift` whole worlds.
  function curveOnScreen(map, curve, shift = shiftOf(map, curve, 0.5)) {
    const points = [];
    for (let i = 0; i < 6; i += 2) points.push(toScreen(map, curve[i] + shift, curve[i + 1]));
    return points;
  }

  function curvePoint(curve, t) {
    const mix = (a, b, c) => (1 - t) * (1 - t) * a + 2 * (1 - t) * t * b + t * t * c;
    return { x: mix(curve[0], curve[2], curve[4]), y: mix(curve[1], curve[3], curve[5]) };
  }

  // ----- The first view -----

  // Every position the first view should show.
  function positionsOf(note) {
    const found = note.places.map((place) => ({ x: place.x, y: place.y }));
    note.airports.forEach((airport) => found.push({ x: airport.x, y: airport.y }));
    note.routes.forEach(function (route) {
      route.flown.concat(route.upcoming).forEach(function (line) {
        [0, 0.5, 1].forEach((t) => found.push(curvePoint(line.curve, t)));
      });
    });
    return found;
  }

  // Where to cut the world so that everything lies close together: after the widest
  // stretch that holds nothing.
  function cutOf(positions) {
    const across = positions.map((p) => p.x - Math.floor(p.x)).sort((a, b) => a - b);
    let widest = -1;
    let start = 0;
    across.forEach(function (x, i) {
      const next = i + 1 < across.length ? across[i + 1] : across[0] + 1;
      if (next - x > widest) {
        widest = next - x;
        start = next;
      }
    });
    return start - Math.floor(start);
  }

  function fitView(map) {
    const positions = positionsOf(map.note);
    if (!positions.length) return limit(map, { k: map.height, x: 0, y: 0 });
    const cut = cutOf(positions);
    const xs = positions.map((p) => {
      const x = p.x - Math.floor(p.x);
      return x < cut - 1e-9 ? x + 1 : x;
    });
    const ys = positions.map((p) => p.y);
    const span = (values) => Math.max(...values) - Math.min(...values);
    const middle = (values) => (Math.max(...values) + Math.min(...values)) / 2;
    const k = Math.min(
      (map.width - 2 * FIT_EDGE.across) / Math.max(span(xs), 1e-9),
      (map.height - 2 * FIT_EDGE.down) / Math.max(span(ys), 1e-9),
      map.width / LEAST_SPAN
    );
    const view = { k: clamp(k, map.height, CLOSEST) };
    view.x = middle(xs) - map.width / view.k / 2;
    view.y = middle(ys) - map.height / view.k / 2;
    return limit(map, view);
  }

  // Keeps a view inside the world from top to bottom. Across, the world goes round.
  function limit(map, view) {
    view.k = clamp(view.k, map.height, CLOSEST);
    view.x -= Math.floor(view.x);
    view.y = clamp(view.y, 0, Math.max(0, 1 - map.height / view.k));
    return view;
  }

  // ----- Building what stands on the Map -----

  function build(element) {
    const note = JSON.parse(element.dataset.map);
    const place = placeOf(element);
    element.removeAttribute("data-ready");
    element.textContent = "";
    element.tabIndex = 0;
    const map = {
      element: element,
      note: note,
      place: place,
      wrapper: element.closest(".fern-map-visual"),
      canvas: make("canvas", "fern-map-canvas"),
      lines: makeSvg("svg", "fern-map-lines"),
      layer: make("div", "fern-map-layer"),
      card: make("div", "fern-map-card"),
      items: [],
      outline: null,
    };
    // Two layers, so that every upcoming line lies on top of every flown one.
    map.flownLines = makeSvg("g");
    map.upcomingLines = makeSvg("g");
    map.lines.append(map.flownLines, map.upcomingLines);
    map.card.hidden = true;
    map.card.setAttribute("role", "tooltip");
    element.fernMap = map;
    element.append(map.canvas, map.lines, map.layer, map.card);

    const open = openBundles.get(place + note.dates) || new Set();
    openBundles.set(place + note.dates, open);
    map.open = open;

    buildRoutes(map);
    note.airports.forEach((airport) => addAirport(map, airport));
    note.places.forEach((one) => addPlace(map, one));
    buildTick(map);
    listen(map);

    measure(map);
    const kept = views.get(place);
    map.moved = !!kept && kept.dates === note.dates && kept.moved;
    map.view = map.moved ? limit(map, Object.assign({}, kept.view)) : fitView(map);
    paint(map);
    placeAllWords(map);

    loadOutline(note.outline).then(function (outline) {
      if (element.fernMap !== map) return;
      map.outline = outline;
      drawLand(map);
      element.setAttribute("data-ready", "");
    });
  }

  function addPlace(map, one) {
    const part = JSON.stringify(one.part);
    const bubble = make("button", "fern-map-bubble");
    bubble.type = "button";
    bubble.dataset.part = part;
    bubble.setAttribute("aria-pressed", "false");
    bubble.setAttribute("aria-label", one.name + ", " + one.amount);
    bubble.style.width = bubble.style.height = one.across + "px";
    const words = make("div", "fern-map-words fern-map-place-words");
    words.dataset.part = part;
    words.append(make("strong", "", one.name), make("span", "", one.amount));
    map.layer.append(bubble, words);
    const item = { kind: "place", data: one, mark: bubble, words: words };
    bubble.fernCard = words.fernCard = one.card;
    map.items.push(item);
  }

  function addAirport(map, airport) {
    const dot = make("span", "fern-map-airport");
    const words = make("div", "fern-map-words fern-map-airport-words", airport.code);
    map.layer.append(dot, words);
    map.items.push({ kind: "airport", data: airport, mark: dot, words: words });
  }

  function addLine(map, data, className, label) {
    const group = makeSvg("g", className);
    const path = makeSvg("path", "fern-map-line");
    const hit = makeSvg("path", "fern-map-hit");
    hit.setAttribute("tabindex", "0");
    hit.setAttribute("aria-label", label);
    group.append(path, hit);
    const isUpcoming = className === "fern-map-upcoming";
    (isUpcoming ? map.upcomingLines : map.flownLines).append(group);
    const words = make("div", "fern-map-words fern-map-line-words " + className, data.words);
    map.layer.append(words);
    hit.fernCard = words.fernCard = data.card;
    hit.fernCurve = data.curve;
    return { kind: "line", data: data, group: group, path: path, hit: hit, words: words };
  }

  function buildRoutes(map) {
    map.note.routes.forEach(function (route) {
      const flown = route.flown.map((line) =>
        addLine(map, line, "fern-map-flown", line.card.title + ", " + line.words)
      );
      if (route.bundle) buildBundle(map, route, flown);
      else map.items.push(...flown);
      map.items.push(...route.upcoming.map((line) =>
        addLine(map, line, "fern-map-upcoming", line.card.title + ", " + line.words)
      ));
    });
  }

  function buildBundle(map, route, flown) {
    const bundle = addLine(map, route.bundle, "fern-map-bundle", route.bundle.card.title);
    bundle.kind = "bundle";
    bundle.hit.setAttribute("role", "button");
    bundle.hit.setAttribute("aria-expanded", String(map.open.has(route.key)));
    bundle.hit.fernBundle = bundle.words.fernBundle = route.key;
    flown.forEach(function (line) {
      line.hit.fernBundle = line.words.fernBundle = route.key;
      line.inBundle = route.key;
    });
    bundle.opens = route.key;
    map.items.push(bundle, ...flown);
  }

  // Which lines of a bundle show depends on whether it is open.
  function isShown(map, item) {
    if (item.opens) return !map.open.has(item.opens);
    if (item.inBundle) return map.open.has(item.inBundle);
    if (item.kind === "line" && item.group.classList.contains("fern-map-upcoming")) {
      return showsUpcoming(map.place);
    }
    return true;
  }

  function buildTick(map) {
    const room = map.wrapper && map.wrapper.querySelector(".fern-map-tick");
    map.wrapper.classList.toggle("fern-map-no-upcoming", !showsUpcoming(map.place));
    if (!room) return;
    room.textContent = "";
    if (!map.note.hasUpcoming) return;
    const label = make("label", "fern-map-tick-label");
    const box = make("input");
    box.type = "checkbox";
    box.checked = showsUpcoming(map.place);
    box.addEventListener("change", function () {
      keepUpcoming(map.place, box.checked);
      map.wrapper.classList.toggle("fern-map-no-upcoming", !box.checked);
      hideCard(map);
      paint(map);
      placeAllWords(map);
    });
    label.append(box, document.createTextNode(" Show upcoming flights"));
    room.append(label);
  }

  // ----- Painting -----

  function measure(map) {
    map.width = Math.max(map.element.clientWidth, 1);
    map.height = Math.max(map.element.clientHeight, 1);
    map.lines.setAttribute("width", map.width);
    map.lines.setAttribute("height", map.height);
    const sharp = window.devicePixelRatio || 1;
    map.canvas.width = Math.round(map.width * sharp);
    map.canvas.height = Math.round(map.height * sharp);
  }

  function drawLand(map) {
    const context = map.canvas.getContext("2d");
    const style = window.getComputedStyle(map.element);
    const sharp = map.canvas.width / map.width;
    context.setTransform(1, 0, 0, 1, 0, 0);
    context.fillStyle = style.getPropertyValue("--fern-map-water");
    context.fillRect(0, 0, map.canvas.width, map.canvas.height);
    if (!map.outline) return;
    context.fillStyle = style.getPropertyValue("--fern-map-land");
    context.strokeStyle = style.getPropertyValue("--fern-map-border");

    const view = map.view;
    const steps = map.outline.steps;
    const level = map.outline.levels[view.k < FINE_FROM ? 0 : 1];
    const scale = view.k / steps;
    const right = view.x + map.width / view.k;
    const bottom = view.y + map.height / view.k;
    // The world repeats to the east and west: draw each copy that is in view.
    // A country on the date line reaches past its world, so one more on each side.
    for (let copy = Math.floor(view.x) - 1; copy <= Math.floor(right) + 1; copy += 1) {
      context.setTransform(
        sharp * scale, 0, 0, sharp * scale,
        sharp * (copy - view.x) * view.k, -sharp * view.y * view.k
      );
      context.lineWidth = 1 / scale;
      const left = (view.x - copy) * steps;
      const end = (right - copy) * steps;
      level.shapes.forEach(function (shape) {
        const [x0, y0, x1, y1] = shape.box;
        if (x1 < left || x0 > end || y1 < view.y * steps || y0 > bottom * steps) return;
        context.fill(shape.path);
        context.stroke(shape.path);
      });
    }
  }

  // The path of a line. Far out, two copies of the world are in view, and a bubble
  // stands at the copy nearest the middle. So the curve is drawn at every copy that
  // one of its ends (or its own middle) stands at, and no bubble lacks its line.
  function pathOf(map, curve) {
    const shifts = new Set([0.5, 0, 1].map((t) => shiftOf(map, curve, t)));
    return Array.from(shifts, function (shift) {
      const [a, b, c] = curveOnScreen(map, curve, shift);
      return `M${a.x} ${a.y}Q${b.x} ${b.y} ${c.x} ${c.y}`;
    }).join("");
  }

  // Where an item is tied to the world: its words move with this point.
  function anchorOf(map, item) {
    if (item.kind === "place") {
      const spot = screenOf(map, item.data.x, item.data.y);
      return { x: spot.x + item.data.n * SPOT_STEP, y: spot.y };
    }
    if (item.kind === "airport") return screenOf(map, item.data.x, item.data.y);
    const [start, control, end] = curveOnScreen(map, item.data.curve);
    return curvePoint([start.x, start.y, control.x, control.y, end.x, end.y], item.at || 0.5);
  }

  function paintItem(map, item) {
    const shown = isShown(map, item);
    if (item.group) item.group.style.display = shown ? "" : "none";
    if (item.hit) {
      const d = pathOf(map, item.data.curve);
      item.path.setAttribute("d", d);
      item.hit.setAttribute("d", d);
    }
    if (item.mark) {
      const spot = anchorOf(map, item);
      item.mark.style.transform = `translate(${spot.x}px, ${spot.y}px) translate(-50%, -50%)`;
    }
    const isPlaced = shown && !!item.offset;
    item.words.style.visibility = isPlaced ? "visible" : "hidden";
    if (isPlaced) {
      const anchor = anchorOf(map, item);
      const x = anchor.x + item.offset.x;
      const y = anchor.y + item.offset.y;
      item.words.style.transform = `translate(${x}px, ${y}px)`;
    }
  }

  function paint(map) {
    drawLand(map);
    map.items.forEach((item) => paintItem(map, item));
  }

  // ----- Words -----

  // The spots an item's words may take, best first, with the point of its line that
  // each belongs to.
  function spotsOf(map, item, size) {
    if (item.kind === "place" || item.kind === "airport") {
      const anchor = anchorOf(map, item);
      const reach = (item.kind === "place" ? item.data.across / 2 : 4) + GAP;
      return [
        { x: anchor.x + reach, y: anchor.y - size.h / 2 },
        { x: anchor.x - reach - size.w, y: anchor.y - size.h / 2 },
        { x: anchor.x - size.w / 2, y: anchor.y - reach - size.h },
        { x: anchor.x - size.w / 2, y: anchor.y + reach },
      ];
    }
    const spots = [];
    const [start, control, end] = curveOnScreen(map, item.data.curve);
    const curve = [start.x, start.y, control.x, control.y, end.x, end.y];
    ALONG.forEach(function (t) {
      const on = curvePoint(curve, t);
      [-size.h / 2, -size.h - GAP, GAP].forEach(function (down) {
        spots.push({ x: on.x - size.w / 2, y: on.y + down, t: t });
      });
    });
    return spots;
  }

  const ORDER = { place: 0, upcoming: 1, flown: 2, bundle: 3, airport: 4 };

  function rank(item) {
    if (item.kind !== "line") return ORDER[item.kind];
    return item.group.classList.contains("fern-map-upcoming") ? ORDER.upcoming : ORDER.flown;
  }

  function placeAllWords(map) {
    const shown = map.items.filter((item) => isShown(map, item));
    shown.sort((a, b) => rank(a) - rank(b));
    const boxes = shown.map(function (item) {
      const size = { w: item.words.offsetWidth, h: item.words.offsetHeight };
      return Object.assign({ spots: spotsOf(map, item, size) }, size);
    });
    // Words must not cover a bubble or an airport's dot.
    const taken = map.items.filter((item) => item.mark).map(function (item) {
      const anchor = anchorOf(map, item);
      const across = item.kind === "place" ? item.data.across : 8;
      return { x: anchor.x - across / 2, y: anchor.y - across / 2, w: across, h: across };
    });
    const room = { width: map.width, height: map.height, taken: taken };
    const spots = window.fernMap.placeWords(boxes, room);
    map.items.forEach((item) => { item.offset = null; });
    shown.forEach(function (item, i) {
      const spot = spots[i];
      if (!spot) return;
      item.at = spot.t;
      const anchor = anchorOf(map, item);
      item.offset = { x: spot.x - anchor.x, y: spot.y - anchor.y };
    });
    map.items.forEach((item) => paintItem(map, item));
  }

  // ----- Moving -----

  function remember(map) {
    views.set(map.place, { dates: map.note.dates, view: map.view, moved: map.moved });
  }

  // Many moves at once are painted once, just before the screen is redrawn.
  function moveTo(map, view) {
    map.view = limit(map, view);
    map.moved = true;
    remember(map);
    hideCard(map);
    if (map.planned) return;
    map.planned = true;
    requestAnimationFrame(function () {
      map.planned = false;
      paint(map);
    });
  }

  function settleSoon(map) {
    clearTimeout(map.settling);
    map.settling = setTimeout(() => placeAllWords(map), SETTLE);
  }

  // Zooms so that the world point under (px, py) stays there.
  function zoom(map, factor, px, py) {
    const view = map.view;
    const k = clamp(view.k * factor, map.height, CLOSEST);
    moveTo(map, {
      k: k,
      x: view.x + px / view.k - px / k,
      y: view.y + py / view.k - py / k,
    });
    settleSoon(map);
  }

  function zoomMiddle(map, factor) {
    zoom(map, factor, map.width / 2, map.height / 2);
  }

  function showAll(map) {
    map.moved = false;
    map.view = fitView(map);
    remember(map);
    paint(map);
    placeAllWords(map);
  }

  function pan(map, across, down) {
    const view = map.view;
    moveTo(map, { k: view.k, x: view.x - across / view.k, y: view.y - down / view.k });
  }

  // ----- The card shown when something is pointed at -----

  function hideCard(map) {
    map.card.hidden = true;
  }

  // The middle of something on the Map, in the Map's pixels. A line may be drawn at
  // two copies of the world, so the middle of its box can lie where no line is: take
  // the middle of the copy its words go with.
  function middleOf(map, target) {
    if (target.fernCurve) {
      const [a, b, c] = curveOnScreen(map, target.fernCurve);
      return curvePoint([a.x, a.y, b.x, b.y, c.x, c.y], 0.5);
    }
    const room = map.element.getBoundingClientRect();
    const box = target.getBoundingClientRect();
    return { x: box.left + box.width / 2 - room.left, y: box.top + box.height / 2 - room.top };
  }

  // `pointer` is where the mouse is, or nothing when the keyboard asked.
  function showCard(map, target, pointer) {
    const card = target.fernCard;
    map.card.textContent = "";
    map.card.append(make("strong", "", card.title));
    card.lines.forEach((line) => map.card.append(make("span", "", line)));
    if (card.who) {
      const who = make("span", "fern-map-who");
      card.dots.forEach(function (color) {
        const dot = make("i", "fern-map-dot");
        dot.style.background = color;
        who.append(dot);
      });
      who.append(document.createTextNode(card.who));
      map.card.append(who);
    }
    if (card.foot) map.card.append(make("em", "", card.foot));
    map.card.hidden = false;

    const room = map.element.getBoundingClientRect();
    const box = target.getBoundingClientRect();
    const own = { w: map.card.offsetWidth, h: map.card.offsetHeight };
    // A line's card stands by the pointer or its middle; anything else's by its box.
    let spot = { x: box.left + box.width / 2 - room.left, top: box.top - room.top,
      bottom: box.bottom - room.top };
    if (target.fernCurve) {
      const at = pointer
        ? { x: pointer.clientX - room.left, y: pointer.clientY - room.top }
        : middleOf(map, target);
      spot = { x: at.x, top: at.y - GAP, bottom: at.y + GAP };
    }
    const x = clamp(spot.x - own.w / 2, 4, map.width - own.w - 4);
    let y = spot.top - own.h - GAP;
    if (y < 4) y = spot.bottom + GAP;
    map.card.style.transform = `translate(${x}px, ${clamp(y, 4, map.height - own.h - 4)}px)`;
  }

  function cardOwner(target) {
    let element = target;
    while (element && !element.fernCard) element = element.parentNode;
    return element;
  }

  // ----- Listening -----

  function toggleBundle(map, key) {
    if (map.open.has(key)) map.open.delete(key);
    else map.open.add(key);
    map.items.forEach(function (item) {
      if (item.opens === key) item.hit.setAttribute("aria-expanded", String(map.open.has(key)));
    });
    hideCard(map);
    placeAllWords(map);
  }

  // The keyboard must not lose its place: after a bundle opened, the focus moves to
  // one of its lines, and back again when it closes.
  function toggleByKey(map, key) {
    toggleBundle(map, key);
    const next = map.items.find(function (item) {
      return (item.opens === key || item.inBundle === key) && isShown(map, item);
    });
    if (next) next.hit.focus();
  }

  // `now` gives the Map that is drawn at the moment.
  function listenForDrag(element, now) {
    let press = null;

    element.addEventListener("pointerdown", function (event) {
      now().dragged = false;
      if (event.button !== 0) return;
      press = { id: event.pointerId, x: event.clientX, y: event.clientY };
    });
    element.addEventListener("pointermove", function (event) {
      if (!press || event.pointerId !== press.id) return;
      // A button that was let go outside the window.
      if (event.buttons === 0) {
        press = null;
        return;
      }
      const map = now();
      const across = event.clientX - press.x;
      const down = event.clientY - press.y;
      if (!map.dragged) {
        if (Math.hypot(across, down) <= DRAG_PIXELS) return;
        map.dragged = true;
        element.setPointerCapture(press.id);
        element.classList.add("fern-map-dragging");
      }
      press.x = event.clientX;
      press.y = event.clientY;
      pan(map, across, down);
    });
    const end = function () {
      if (!press) return;
      press = null;
      element.classList.remove("fern-map-dragging");
      if (now().dragged) settleSoon(now());
    };
    element.addEventListener("pointerup", end);
    element.addEventListener("pointercancel", end);
  }

  function listen(map) {
    const element = map.element;
    // React may keep this element from one drawing to the next, so listeners are
    // added once and always ask for the Map that is drawn now.
    if (element.fernListening) return;
    element.fernListening = true;
    const now = () => element.fernMap;

    listenForDrag(element, now);

    // A click that ends a drag is not a click: nobody else hears of it.
    element.addEventListener("click", function (event) {
      if (now().dragged) {
        now().dragged = false;
        event.stopPropagation();
        return;
      }
      if (event.target.fernBundle) toggleBundle(now(), event.target.fernBundle);
    }, true);

    element.addEventListener("dblclick", function (event) {
      const isOnSomething = event.target.closest("[data-part], .fern-map-words") ||
        event.target.classList.contains("fern-map-hit");
      if (!isOnSomething) showAll(now());
    });

    element.addEventListener("wheel", function (event) {
      event.preventDefault();
      const room = element.getBoundingClientRect();
      const factor = Math.exp(-event.deltaY * WHEEL_SPEED);
      zoom(now(), factor, event.clientX - room.left, event.clientY - room.top);
    }, { passive: false });

    element.addEventListener("keydown", function (event) {
      const map = now();
      const bundle = event.target.fernBundle;
      if (bundle && (event.key === "Enter" || event.key === " ")) {
        event.preventDefault();
        toggleByKey(map, bundle);
        return;
      }
      if (event.key === "Escape") return hideCard(map);
      // Cmd or Ctrl with + or - zooms the whole page: that is the browser's.
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      const steps = {
        ArrowLeft: () => pan(map, KEY_STEP, 0),
        ArrowRight: () => pan(map, -KEY_STEP, 0),
        ArrowUp: () => pan(map, 0, KEY_STEP),
        ArrowDown: () => pan(map, 0, -KEY_STEP),
        "+": () => zoomMiddle(map, BUTTON_ZOOM),
        "=": () => zoomMiddle(map, BUTTON_ZOOM),
        "-": () => zoomMiddle(map, 1 / BUTTON_ZOOM),
        "0": () => showAll(map),
      };
      if (!steps[event.key]) return;
      event.preventDefault();
      steps[event.key]();
      settleSoon(map);
    });

    element.addEventListener("pointerover", function (event) {
      const map = now();
      const owner = event.buttons ? null : cardOwner(event.target);
      if (owner && owner !== element) showCard(map, owner, event);
    });
    element.addEventListener("pointerout", function (event) {
      if (cardOwner(event.target)) hideCard(now());
    });
    element.addEventListener("focusin", function (event) {
      const map = now();
      const owner = cardOwner(event.target);
      // Only for the keyboard. A mouse press also focuses, and then neither the
      // view nor the card under the pointer may jump.
      if (!owner || !owner.matches(":focus-visible")) return;
      bringIntoView(map, owner);
      showCard(map, owner);
    });
    element.addEventListener("focusout", () => hideCard(now()));
  }

  // Something reached with the keyboard may lie outside the view: move to it.
  function bringIntoView(map, target) {
    const { x, y } = middleOf(map, target);
    if (x >= 0 && x <= map.width && y >= 0 && y <= map.height) return;
    pan(map, map.width / 2 - x, map.height / 2 - y);
    paint(map);
    settleSoon(map);
  }

  // The year menu and the three buttons stand beside the Map, not in it.
  document.addEventListener("click", function (event) {
    if (!event.target.closest) return;
    const year = event.target.closest(".fern-map-year");
    if (year) return chooseYear(year);
    const button = event.target.closest("[data-map-action]");
    if (!button) return;
    const element = button.closest(".fern-map-visual").querySelector(".fern-map");
    const map = element && element.fernMap;
    if (!map) return;
    if (button.dataset.mapAction === "reset") return showAll(map);
    zoomMiddle(map, button.dataset.mapAction === "in" ? BUTTON_ZOOM : 1 / BUTTON_ZOOM);
  });

  // Puts the year's dates into the place's Store; Python then draws the chart again.
  function chooseYear(button) {
    const menu = button.closest("details");
    menu.open = false;
    menu.querySelector("summary").focus();
    const settings = JSON.parse(button.dataset.settings);
    // The button was made with the drawing. "Cities / Countries" may have been
    // pressed since, while a new drawing was on its way, so read the switch now.
    const radios = button.closest("[data-place]").querySelectorAll('[aria-label="Places"] input');
    const pressed = Array.from(radios).findIndex((radio) => radio.checked);
    if (pressed >= 0) settings.controls.level = JSON.parse(menu.dataset.levels)[pressed];
    window.dash_clientside.set_props(
      { type: "visual-settings", place: placeOf(button) },
      { data: settings }
    );
  }

  // A window of another width: keep the middle of the view, or fit afresh.
  const resizing = new ResizeObserver(function (entries) {
    entries.forEach(function (entry) {
      const map = entry.target.fernMap;
      if (!map || !entry.target.isConnected) return;
      const { width, height, view } = map;
      if (entry.target.clientWidth === width && entry.target.clientHeight === height) return;
      const middle = { x: view.x + width / view.k / 2, y: view.y + height / view.k / 2 };
      measure(map);
      map.view = map.moved
        ? limit(map, {
          k: view.k,
          x: middle.x - map.width / view.k / 2,
          y: middle.y - map.height / view.k / 2,
        })
        : fitView(map);
      paint(map);
      placeAllWords(map);
    });
  });

  // A "MutationObserver" calls us when the page's contents change. It runs before the
  // browser paints and before `visuals.js` looks for the selected part, so a redrawn
  // Map has its bubbles by then.
  function lookForMaps() {
    document.querySelectorAll(".fern-map[data-map]").forEach(function (element) {
      if (element.fernNote === element.dataset.map) return;
      element.fernNote = element.dataset.map;
      build(element);
      resizing.observe(element);
    });
  }

  new MutationObserver(lookForMaps).observe(document.documentElement, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ["data-map"],
  });

  // Words are measured with the app's font, which may arrive after the Map.
  if (document.fonts) {
    document.fonts.ready.then(() => document.querySelectorAll(".fern-map").forEach(
      (element) => element.fernMap && placeAllWords(element.fernMap)
    ));
  }
})();
