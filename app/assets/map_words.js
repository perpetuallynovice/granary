// Where the words on the Map go, so that none covers another or is cut off.
//
// Dash loads every file in the assets folder by itself. `map.js` asks this one function,
// which looks at nothing but what it is given: it is *pure*, so it can be tried out with
// a few invented boxes.

window.fernMap = window.fernMap || {};

(function () {
  function overlaps(one, other) {
    return (
      one.x < other.x + other.w && other.x < one.x + one.w &&
      one.y < other.y + other.h && other.y < one.y + one.h
    );
  }

  function isInside(box, room) {
    return box.x >= 0 && box.y >= 0 && box.x + box.w <= room.width && box.y + box.h <= room.height;
  }

  // boxes: in the order of their importance, each {w, h, spots: [{x, y}, ...]}, where a
  //   spot is a top-left corner to try, the best first.
  // room: {width, height, taken: [{x, y, w, h}, ...]}: the Map, and what words must not
  //   cover.
  // Gives one spot for each box, or null when none of its spots is free.
  window.fernMap.placeWords = function (boxes, room) {
    const taken = room.taken.slice();
    return boxes.map(function (box) {
      for (const spot of box.spots) {
        const here = { x: spot.x, y: spot.y, w: box.w, h: box.h };
        if (isInside(here, room) && !taken.some((one) => overlaps(here, one))) {
          taken.push(here);
          return spot;
        }
      }
      return null;
    });
  };
})();
