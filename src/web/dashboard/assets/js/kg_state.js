/* NUEVO badges for the Knowledge Garden tab (T-085).
 *
 * Mirrors video_state.js (spec 04 F5): rows and card wrappers carry
 * data-kg-date (ISO 8601, emitted by knowledge_garden_tab.py). On load the
 * script compares it with localStorage "wt_kg_last_visit": items newer than
 * the PREVIOUS visit get a small violet "NUEVO" pill, and the header chip
 * #kg-new-counter counts them across every subtab — including the subtabs
 * whose table is not rendered yet, through their data-kg-dates list. The
 * stored stamp is then bumped (debounced) so the next visit only badges what
 * arrived since. First visit ever: just record the baseline, no badges.
 *
 * Purely client-side; re-binds after Dash re-renders (subtab switches,
 * search, pagination, list/cards toggle) via a debounced MutationObserver —
 * see read_state.js for the same pattern.
 *
 * Star buttons (T-136). The stars are plain buttons: as callback inputs,
 * Dash ran the toggle callback once per star inserted (fifty no-op requests
 * whenever a subtab's table was built). A click is handled here instead. The
 * star flips at once — in every subtab showing that item — and the request
 * store #kg-save-request carries its hash to the server, which persists the
 * change and answers in the hidden #kg-save-outcome element ("n|hash|saved").
 * That answer is applied to the same stars, so the optimistic flip is undone
 * if the change did not stick. The Feeds tab (feeds_tab.py) uses the same
 * stars with a request store of its own, named on the star as data-kg-store.
 */
(function () {
  var LAST_VISIT_KEY = "wt_kg_last_visit";
  var ROW_SEL = "[data-kg-date]";
  var BADGE_CLASS = "wt-kg-new-badge";
  var COUNTER_ID = "kg-new-counter";
  // The fill and the text are !important: the blanket rules of style.css are too, and an inline
  // style they outrank leaves the pill as bare text.
  var BADGE_CSS =
    "display:inline-block;background:#A37FFF !important;color:#fff !important;font-size:0.62rem;" +
    "font-weight:700;letter-spacing:.03em;padding:1px 8px;border-radius:999px;" +
    "text-transform:uppercase;box-shadow:0 1px 4px rgba(0,0,0,.35);" +
    "pointer-events:none;";

  var scheduled = false;

  var STAR_SEL = "[data-kg-hash]";
  var SAVE_REQUEST_ID = "kg-save-request";
  // A tab whose layout is not in the page with the garden's (main tabs render one at a time) names its own
  // request store on each star, and answers in an outcome element of its own with this class.
  var STAR_STORE_ATTR = "data-kg-store";
  var OUTCOME_CLASS = "wt-save-outcome";
  var starRequests = 0;

  function showStar(star, saved) {
    star.textContent = saved ? "★" : "☆";
    star.title = saved ? "Quitar de guardados" : "Guardar para luego";
    star.classList.toggle("btn-warning", saved);
    star.classList.toggle("btn-outline-secondary", !saved);
    star.setAttribute("data-kg-saved", saved ? "1" : "0");
  }

  function starsOf(hash) {
    return document.querySelectorAll('[data-kg-hash="' + hash + '"]');
  }

  function onStarClick(event) {
    var star = event.target.closest ? event.target.closest(STAR_SEL) : null;
    var setProps = window.dash_clientside && window.dash_clientside.set_props;
    // Without set_props the request cannot be sent: leave the star as it is.
    if (!star || !setProps) return;
    var hash = star.getAttribute("data-kg-hash");
    var saved = star.getAttribute("data-kg-saved") !== "1";
    starsOf(hash).forEach(function (other) {
      showStar(other, saved);
    });
    starRequests += 1;
    setProps(star.getAttribute(STAR_STORE_ATTR) || SAVE_REQUEST_ID, { data: { hash: hash, n: starRequests } });
  }

  // The server's answer, applied once per answer (n makes each one unique).
  function applySaveOutcome(node) {
    if (!node.textContent || node.dataset.wtApplied === node.textContent) return;
    node.dataset.wtApplied = node.textContent;
    var parts = node.textContent.split("|");
    if (parts.length !== 3) return;
    var saved = parts[2] === "1";
    starsOf(parts[1]).forEach(function (star) {
      showStar(star, saved);
    });
  }

  // Read once per page load: badges for this whole session (subtab switches,
  // pagination, filters) compare against the PREVIOUS visit's stamp.
  var sessionBaseline = null;
  var visitStampScheduled = false;

  function stampLastVisit() {
    var raw = localStorage.getItem(LAST_VISIT_KEY);
    var parsed = raw ? Date.parse(raw) : NaN;
    if (isNaN(parsed)) {
      // First visit ever (or corrupt value): set the baseline, no badges.
      sessionBaseline = Date.now();
      localStorage.setItem(LAST_VISIT_KEY, new Date(sessionBaseline).toISOString());
      return;
    }
    sessionBaseline = parsed;
    // Debounced bump: keep showing this session's badges while the user
    // browses, but the next page load sees "now" as the last visit.
    if (!visitStampScheduled) {
      visitStampScheduled = true;
      setTimeout(function () {
        localStorage.setItem(LAST_VISIT_KEY, new Date().toISOString());
      }, 2500);
    }
  }

  function isNewRow(row) {
    var attr = row.getAttribute("data-kg-date");
    if (!attr) return false;
    var published = Date.parse(attr);
    return !isNaN(published) && published > sessionBaseline;
  }

  // A subtab whose table is not rendered yet (it is built when the subtab is
  // first opened, T-136) carries the dates of its first page in
  // data-kg-dates, comma-separated. Counted like rows, never badged: the
  // element goes away with the table's arrival, so nothing is counted twice.
  function countPending() {
    var fresh = 0;
    if (sessionBaseline === null) return fresh;
    document.querySelectorAll("[data-kg-dates]").forEach(function (node) {
      var attr = node.getAttribute("data-kg-dates");
      if (!attr) return;
      attr.split(",").forEach(function (iso) {
        var published = Date.parse(iso);
        if (!isNaN(published) && published > sessionBaseline) fresh++;
      });
    });
    return fresh;
  }

  function makePill() {
    var pill = document.createElement("span");
    pill.className = BADGE_CLASS;
    pill.textContent = "NUEVO";
    pill.style.cssText = BADGE_CSS;
    return pill;
  }

  function ensureBadge(row) {
    if (row.querySelector("." + BADGE_CLASS)) return;
    var pill = makePill();
    if (row.tagName === "TR") {
      // Table rows: inline pill right before the title link so it flows with
      // the text instead of breaking the first (save-button) column.
      var anchor = row.querySelector("td a");
      var host = anchor ? anchor.parentElement : row.querySelector("td");
      if (!host) return;
      pill.style.marginRight = "6px";
      pill.style.verticalAlign = "middle";
      host.insertBefore(pill, anchor || host.firstChild);
    } else {
      // Card wrappers: floating pill pinned to the card corner (videos style).
      row.style.position = row.style.position || "relative";
      pill.style.position = "absolute";
      pill.style.top = "8px";
      pill.style.right = "8px";
      pill.style.zIndex = "6";
      row.insertBefore(pill, row.firstChild);
    }
  }

  function applyNewBadges() {
    var fresh = countPending();
    document.querySelectorAll(ROW_SEL).forEach(function (row) {
      // Compute once per element so the badge survives Dash re-renders of the
      // same page (last_visit has been bumped by then, like video_state.js).
      if (row.dataset.wtNew === undefined) {
        row.dataset.wtNew = sessionBaseline !== null && isNewRow(row) ? "1" : "0";
      }
      if (row.dataset.wtNew !== "1") return;
      fresh++;
      ensureBadge(row);
    });
    var counter = document.getElementById(COUNTER_ID);
    if (counter) {
      var text = fresh > 0 ? fresh + " NUEVO" : "";
      // Change-guarded so the observer loop settles (our own DOM writes
      // would re-trigger it otherwise).
      if (counter.textContent !== text) {
        counter.textContent = text;
        counter.title = fresh > 0 ? fresh + " elementos nuevos desde tu última visita" : "";
      }
      counter.style.color = fresh > 0 ? "#A37FFF" : "";
      counter.style.fontWeight = fresh > 0 ? "700" : "";
    }
  }

  function refresh() {
    applyNewBadges();
    document.querySelectorAll("." + OUTCOME_CLASS).forEach(applySaveOutcome);
  }

  function scheduleRefresh() {
    if (scheduled) return;
    scheduled = true;
    setTimeout(function () {
      scheduled = false;
      refresh();
    }, 150);
  }

  function init() {
    // Delegated at the document: the stars are re-created by every render.
    document.addEventListener("click", onStarClick);
    refresh();
    var target = document.getElementById("tab-content") || document.body;
    if (!target.dataset.wtKgObserved) {
      target.dataset.wtKgObserved = "1";
      new MutationObserver(scheduleRefresh).observe(target, { childList: true, subtree: true });
    }
  }

  stampLastVisit();
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
