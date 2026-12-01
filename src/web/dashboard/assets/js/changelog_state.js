/* Changelog state (T-089): auto-open the 🆕 Novedades modal once per deploy.
 *
 * The server renders the current changelog version into the hidden div
 * #changelog-data ({"version": "..."}). On load we compare it with
 * localStorage "wt_changelog_version":
 *  - different -> show the unread dot on the 🆕 button and programmatically
 *    click it once. The click routes through the guarded Dash open/close
 *    callback (n_clicks >= 1 + prevent_initial_call), so the modal can never
 *    self-open from a callback — the known modal bug class in this repo.
 *    The version is stored BEFORE the click, so a reload does not re-open:
 *    auto-open happens at most once per deploy version.
 *  - same -> keep the dot hidden.
 * Manual clicks on the 🆕 button also mark the version as seen.
 */
(function () {
  var VERSION_KEY = "wt_changelog_version";

  function currentVersion() {
    var holder = document.getElementById("changelog-data");
    if (!holder) return null;
    try {
      return (JSON.parse(holder.textContent || "{}") || {}).version || null;
    } catch (e) {
      return null;
    }
  }

  function markSeen(version) {
    try {
      localStorage.setItem(VERSION_KEY, version);
    } catch (e) {
      /* private mode / storage full — auto-open still at most once per load */
    }
  }

  function setDot(visible) {
    var dot = document.getElementById("changelog-new-dot");
    if (dot) dot.style.display = visible ? "block" : "none";
  }

  function init() {
    var version = currentVersion();
    if (!version) return;
    var seen = null;
    try {
      seen = localStorage.getItem(VERSION_KEY);
    } catch (e) {
      /* ignore unreadable storage */
    }
    if (seen === version) {
      setDot(false);
      return;
    }
    setDot(true);
    var btn = document.getElementById("changelog-open-button");
    if (btn) {
      markSeen(version); // store BEFORE opening: a reload must not re-open
      btn.click();
    }
  }

  // User opens manually -> mark seen + clear the dot.
  document.addEventListener(
    "click",
    function (e) {
      var target = e.target;
      if (!target || !target.closest) return;
      if (!target.closest("#changelog-open-button")) return;
      var version = currentVersion();
      if (version) markSeen(version);
      setDot(false);
    },
    true
  );

  // Dash hydrates asynchronously: the button may not exist at DOMContentLoaded.
  // Wait for it with a MutationObserver (same idea as read_state.js) plus a
  // safety timeout, then run init exactly once.
  var done = false;

  function ready() {
    if (done) return;
    if (!document.getElementById("changelog-open-button")) return;
    done = true;
    init();
  }

  function start() {
    ready();
    if (done) return;
    var observer = new MutationObserver(ready);
    observer.observe(document.body, { childList: true, subtree: true });
    setTimeout(function () {
      observer.disconnect();
      ready();
    }, 10000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();

/* Idle reload after a deploy (T-191), and the notice for the page in front (T-238).
 *
 * A page keeps the layout and the callbacks it was loaded with. After a deploy it asks for callbacks that
 * no longer exist, and the tab answers nothing until someone reloads it. The server renders the build it
 * runs on into <meta name="wt-layout-build"> and serves the same token at /layout-build.
 *
 * T-191: a page that is not in front asks for it every fifteen seconds and each time it goes to the
 * background; when the two differ and the page is idle (no pointer, key, wheel or scroll for a minute, no Dash
 * request on its way, no component loading) it reloads. At most one such reload every ten minutes, so a
 * server that keeps answering another build cannot turn a tab into a loop.
 *
 * T-238: a page in front never reloads on its own. It asks every two minutes; when the two differ it shows
 * the notice "Hay una versión nueva · Recargar" that changelog_modal.py renders hidden next to the Novedades
 * button, and hides it again when the server runs the build of the page once more. Clicking the notice
 * reloads once. The pair of builds goes to sessionStorage before that reload, so a page that comes back of
 * the same build against the same server does not show the notice again. The idle reload keeps its own
 * guard (LAST_KEY) and is not touched by the click.
 *
 * WT_RELOAD_POLL_MS, WT_IDLE_MS and WT_VISIBLE_POLL_MS are for the tests.
 */
(function () {
  var POLL_MS = window.WT_RELOAD_POLL_MS || 15000;
  var IDLE_MS = window.WT_IDLE_MS || 60000;
  var VISIBLE_POLL_MS = window.WT_VISIBLE_POLL_MS || 120000;
  var AGAIN_MS = 10 * 60 * 1000;
  var LAST_KEY = "wt_idle_reload_at";
  var NOTICE_ID = "changelog-reload-button";
  var NOTICE_KEY = "wt_new_version_reloaded";
  var lastInteraction = Date.now();
  var inFlight = 0;
  var stale = false;
  var serverBuild = "";
  var reloading = false;

  function pageBuild() {
    var meta = document.querySelector('meta[name="wt-layout-build"]');
    return meta ? meta.content : "";
  }

  // Dash talks to the server through window.fetch, looked up at each call: count what is on its way.
  var send = window.fetch;
  if (send) {
    window.fetch = function (input) {
      var url = typeof input === "string" ? input : (input && input.url) || "";
      var dash = url.indexOf("_dash-") !== -1;
      if (dash) inFlight += 1;
      return send.apply(this, arguments).then(
        function (response) {
          if (dash) inFlight -= 1;
          return response;
        },
        function (error) {
          if (dash) inFlight -= 1;
          throw error;
        }
      );
    };
  }

  ["pointerdown", "pointermove", "keydown", "wheel", "touchstart", "scroll", "input"].forEach(function (type) {
    document.addEventListener(type, function () {
      lastInteraction = Date.now();
    }, true);
  });

  function idle() {
    return (
      document.visibilityState === "hidden" &&
      Date.now() - lastInteraction >= IDLE_MS &&
      inFlight === 0 &&
      !document.querySelector("._dash-loading")
    );
  }

  function reload() {
    var now = Date.now();
    var last = Number(sessionStorage.getItem(LAST_KEY) || 0);
    if (now - last < AGAIN_MS) return;
    try {
      sessionStorage.setItem(LAST_KEY, String(now));
    } catch (e) {
      /* storage full or forbidden: the reload goes ahead all the same */
    }
    window.location.reload();
  }

  function stored(key) {
    try {
      return sessionStorage.getItem(key) || "";
    } catch (e) {
      return "";
    }
  }

  // Shown while the page is of another build than the server, unless this pair was already reloaded from.
  function showNotice() {
    var button = document.getElementById(NOTICE_ID);
    if (!button) return;
    var pair = pageBuild() + ">" + serverBuild;
    button.style.display = stored(NOTICE_KEY) === pair ? "none" : "";
  }

  function hideNotice() {
    var button = document.getElementById(NOTICE_ID);
    if (button) button.style.display = "none";
  }

  function check() {
    if (!pageBuild()) return;
    fetch("/layout-build", { credentials: "same-origin", cache: "no-store" })
      .then(function (response) {
        return response.ok ? response.json() : null;
      })
      .then(function (data) {
        if (!data || !data.build) return;
        serverBuild = data.build;
        stale = serverBuild !== pageBuild();
        if (!stale) {
          hideNotice();
          return;
        }
        showNotice();
        if (idle()) reload(); // only ever true of a page that is not in front
      })
      .catch(function () {
        /* the server is being swapped: the next round asks again */
      });
  }

  function tick() {
    if (document.visibilityState !== "hidden") return;
    if (stale) {
      if (idle()) reload();
    } else {
      check();
    }
  }

  // T-238: the page in front asks every two minutes, and only ever shows the notice.
  function noticeTick() {
    if (document.visibilityState !== "visible") return;
    check();
  }

  // The notice reloads the page once, and only because it was clicked. The pair of builds is stored first:
  // the page that comes back of the same build against the same server keeps the notice hidden.
  document.addEventListener(
    "click",
    function (e) {
      var target = e.target;
      if (!target || !target.closest || !target.closest("#" + NOTICE_ID)) return;
      e.preventDefault();
      if (reloading) return;
      reloading = true;
      try {
        sessionStorage.setItem(NOTICE_KEY, pageBuild() + ">" + serverBuild);
      } catch (err) {
        /* storage full or forbidden: the reload goes ahead all the same */
      }
      window.location.reload();
    },
    true
  );

  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "hidden") tick();
  });
  setInterval(tick, POLL_MS);
  setInterval(noticeTick, VISIBLE_POLL_MS);
})();
