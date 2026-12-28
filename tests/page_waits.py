"""Waiting for a page in Chrome to stand still, for the browser tests.

A fixed wait ("half a second should do") is too short on a busy computer and too long on
a quiet one. So these helpers watch the page itself: nothing is being asked of the app,
nothing is moving, and nothing on the page has changed for a moment.
"""

# How long nothing may change before the page counts as still.
STILL_MS = 150
# Long enough to show a press that should have done nothing, and for the keyboard
# shortcuts to act again after a choice: `shortcuts.js` first looks four times, 40 ms
# apart, whether the saving is over.
KEYS_ACT_AGAIN_MS = 300

# Put into every tab before its page loads. Dash asks the app through `fetch`, so
# counting the calls without an answer yet tells whether something is under way.
COUNT_REQUESTS = """
window.requestsUnderWay = 0;
const realFetch = window.fetch;
window.fetch = (...all) => {
  window.requestsUnderWay += 1;
  return realFetch(...all).finally(() => { window.requestsUnderWay -= 1; });
};
"""

# A *MutationObserver* is told by the browser about every change on the page. The page
# must also have painted several times meanwhile: on a busy computer time passes without
# the page getting its turn. Spinners that turn for ever do not count as moving.
IS_STILL = """(stillMs) => new Promise((done) => {
  const LONGEST_MS = 15000;
  const started = performance.now();
  let since = started;
  let paints = 0;
  const startAgain = () => { since = performance.now(); paints = 0; };
  const watcher = new MutationObserver(startAgain);
  watcher.observe(document, {
    subtree: true, childList: true, attributes: true, characterData: true,
  });
  const isMoving = () => document.getAnimations().some((one) =>
    one.playState === "running"
    && Number.isFinite(one.effect.getComputedTiming().endTime));
  const isBusy = () => window.requestsUnderWay > 0
    || document.readyState !== "complete" || isMoving();
  const look = () => {
    if (isBusy()) startAgain();
    paints += 1;
    const now = performance.now();
    const isStill = now - since >= stillMs && paints > stillMs / 32;
    if (isStill || now - started > LONGEST_MS) {
      watcher.disconnect();
      done(isStill);
      return;
    }
    requestAnimationFrame(look);
  };
  requestAnimationFrame(look);
})"""


def wait_until_still(page: object, still_ms: int = STILL_MS) -> None:
    """Wait until the page has answered, finished moving and stopped changing.

    Args:
        page: A Playwright page whose tab was opened with `COUNT_REQUESTS`.
        still_ms: How long nothing may change.
    """
    assert page.evaluate(IS_STILL, still_ms), "the page never came to rest"


def wait_until(page: object, is_true: object) -> None:
    """Wait until a function without arguments says yes, for at most 15 seconds.

    The browser goes on meanwhile. Waiting in Python alone would stop it, because the
    test itself lets each of the browser's requests through.

    Args:
        page: The page to keep going.
        is_true: The question, such as `event.is_set`.
    """
    for _ in range(1500):
        if is_true():
            return
        page.wait_for_timeout(10)
    raise AssertionError("waited 15 seconds in vain")
