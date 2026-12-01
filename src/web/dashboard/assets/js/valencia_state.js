/* "Nuevos desde tu última visita" for the Valencia Events tab (T-143), and what the tab remembers (T-219).
 *
 * Same shape as kg_state.js (T-085), with one difference that matters: a visit
 * is an opening of THIS tab, not a page load. The moment the tab was last
 * opened lives in localStorage ("wt_valencia_last_visit"). When the tab is
 * rendered, the script reads that stamp, hands it to the server through the
 * store #valencia-last-visit (window.dash_clientside.set_props) and records
 * this opening as the new stamp. The server answers with the events first
 * detected after the previous visit: the notice in #valencia-new-notice. A
 * dashboard reloaded ten times in between therefore changes nothing.
 *
 * Rows carry data-valencia-detected (the ISO first detection, emitted by
 * valencia_events_new_tab.py); those newer than the previous visit get a small
 * violet "NUEVO" pill before the title.
 *
 * #valencia-mark-seen hands "now" to the server, which answers with an empty
 * notice, and moves the baseline of this page, which removes the pills.
 *
 * A day of the calendar (the "Calendario" view, T-219) is a button that carries
 * its day in data-day. A click on it hands {day: "YYYY-MM-DD", n: n} to the
 * server through the store #valencia-day-picked, and the list shows that day.
 * The buttons are not Inputs of the controller: they exist in the calendar view
 * only, and a pattern Input that matches nothing in the page silences the whole
 * callback in the list view.
 *
 * What the user chose for the tab and did not ask to forget (the switch of the
 * permanent offers, "Mostrar ofertas permanentes"; the page size, "Por
 * página"; the view, "Lista", "Calendario", "Para ti" or "Mapa"; and the
 * choice of «Para ti», its categories and zones) lives in localStorage too
 * ("wt_valencia_prefs", a JSON object). The tab always renders with its
 * opening state; when the tab is rendered and something remembered differs
 * from it, the script hands the whole object over ONCE through the store
 * #valencia-prefs, and the controller renders the remembered state in one
 * call. The script writes the object when the user moves a control, never
 * when the server does.
 *
 * «Para ti» (T-219): its chips (a button with data-wt-pick="categories|zones"
 * and data-wt-value) are not Inputs of the controller, they are re-created on
 * every render; a click toggles the value in the stored choice, and the whole
 * choice travels through the preferences store, like the rest. The stars of the
 * rows are the garden's (kg_state.js, T-136): they write to the store named in
 * data-kg-store and read the server's answer in the hidden #valencia-save-outcome.
 * A star in «Para ti» changes that view (a starred event joins, an unstarred one
 * leaves), so when an answer lands and the view is «Para ti», the view is asked
 * for again through the preferences store.
 *
 * Purely client-side glue; re-applied after Dash re-renders (tab switches,
 * filters, pagination) through a debounced MutationObserver on the tab
 * content, see read_state.js for the same pattern.
 *
 * The script also serves the «Hoy en València» block of the Digest tab: a
 * link that carries data-wt-open-tab="tab-valencia" selects that tab in the
 * dashboard's bar (T-219).
 */
(function () {
  var LAST_VISIT_KEY = "wt_valencia_last_visit";
  var PREFS_KEY = "wt_valencia_prefs";
  var ANCHOR_ID = "valencia-new-box";
  var STORE_ID = "valencia-last-visit";
  var PREFS_STORE_ID = "valencia-prefs";
  var MARK_SEEN_ID = "valencia-mark-seen";
  var PERMANENT_ID = "valencia-show-permanent";
  var PER_PAGE_ID = "valencia-per-page";
  var DEFAULT_PER_PAGE = 25; // what the tab renders with; any other size is worth restoring
  var VIEW_ID = "valencia-view";
  var DEFAULT_VIEW = "list"; // the tab renders with the list; the calendar, «Para ti» and the map are worth restoring
  var FOR_YOU_VIEW = "for_you";
  var PICK_ATTR = "data-wt-pick";
  var PICK_SEL = "[data-wt-pick]";
  var SAVE_OUTCOME_ID = "valencia-save-outcome";
  var ON_CLASS = "is-on";
  var DAY_STORE_ID = "valencia-day-picked";
  var DAY_SEL = "button.valencia-cal-day[data-day]";
  var ROW_SEL = "[data-valencia-detected]";
  var OPEN_TAB_ATTR = "data-wt-open-tab";
  var BADGE_CLASS = "wt-valencia-new-badge";
  // The fill and the text are !important: the blanket rules of style.css are too, and an inline
  // style they outrank leaves the pill as bare text.
  var BADGE_CSS =
    "display:inline-block;background:#A37FFF !important;color:#fff !important;font-size:0.62rem;" +
    "font-weight:700;letter-spacing:.03em;padding:1px 8px;border-radius:999px;" +
    "text-transform:uppercase;margin-right:6px;vertical-align:middle;" +
    "pointer-events:none;";

  var scheduled = false;
  // The stamp of the previous visit, for the tab rendering now.
  var baseline = null;
  var pushes = 0;
  var prefPushes = 0;
  var dayPicks = 0;
  var outcomeSeen = "";

  function readStamp() {
    try {
      var raw = localStorage.getItem(LAST_VISIT_KEY);
      var parsed = raw ? Date.parse(raw) : NaN;
      return isNaN(parsed) ? null : parsed;
    } catch (e) {
      return null;
    }
  }

  function writeStamp(moment) {
    try {
      localStorage.setItem(LAST_VISIT_KEY, new Date(moment).toISOString());
    } catch (e) {
      /* No storage (private mode): this visit cannot be remembered. */
    }
  }

  function push(moment) {
    var setProps = window.dash_clientside && window.dash_clientside.set_props;
    if (!setProps) return;
    pushes += 1; // a value the server has not seen yet, even when the stamp repeats
    setProps(STORE_ID, { data: { stamp: new Date(moment).toISOString(), n: pushes } });
  }

  // The tab was rendered (or rendered again): its anchor node is new. Compare
  // with the previous visit, then record this one.
  function openVisit() {
    var anchor = document.getElementById(ANCHOR_ID);
    if (!anchor || anchor.dataset.wtValenciaOpened) return;
    anchor.dataset.wtValenciaOpened = "1";
    baseline = readStamp();
    if (baseline === null) {
      writeStamp(Date.now()); // First visit ever: nothing to compare with.
    } else {
      push(baseline);
      writeStamp(Date.now());
    }
    restorePrefs();
  }

  // --- what the tab remembers -----------------------------------------------------------------

  function readPrefs() {
    try {
      var parsed = JSON.parse(localStorage.getItem(PREFS_KEY) || "{}");
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch (e) {
      return {};
    }
  }

  function writePrefs(patch) {
    try {
      var next = {};
      var current = readPrefs();
      for (var key in current) {
        if (Object.prototype.hasOwnProperty.call(current, key)) next[key] = current[key];
      }
      for (var name in patch) {
        if (Object.prototype.hasOwnProperty.call(patch, name)) next[name] = patch[name];
      }
      localStorage.setItem(PREFS_KEY, JSON.stringify(next));
    } catch (e) {
      /* No storage: this choice lasts until the page is reloaded. */
    }
  }

  // The choice of «Para ti» as the server reads it: {categories: [...], zones: [...]}, and only
  // while it names a category (zones alone narrow nothing).
  function readChoice(prefs) {
    var raw = prefs.for_you;
    if (!raw || typeof raw !== "object") return null;
    function values(list) {
      return Array.isArray(list) ? list.filter(function (value) { return !!value; }).map(String) : [];
    }
    var categories = values(raw.categories);
    return categories.length ? { categories: categories, zones: values(raw.zones) } : null;
  }

  // Only what differs from the opening state is worth a call: the tab renders the offers
  // hidden, 25 per page, the list and no choice. Every choice travels in one object, so one call
  // restores all. The choice travels even outside «Para ti»: the store keeps the last object, and
  // the view must find it there when the user switches to it (the radio is an Input of its own).
  function restorePrefs() {
    var prefs = readPrefs();
    var data = {};
    if (prefs.show_permanent === true) data.show_permanent = true;
    var size = Number(prefs.per_page);
    if (prefs.per_page !== undefined && isFinite(size) && size !== DEFAULT_PER_PAGE) data.per_page = size;
    if (typeof prefs.view === "string" && prefs.view !== DEFAULT_VIEW) data.view = prefs.view;
    var choice = readChoice(prefs);
    if (choice) data.for_you = choice;
    if (!Object.keys(data).length) return;
    var setProps = window.dash_clientside && window.dash_clientside.set_props;
    if (!setProps) return;
    data.n = ++prefPushes; // a value the server has not seen yet, even when the choices repeat
    setProps(PREFS_STORE_ID, { data: data });
  }

  // The user moved a control the tab remembers. "change" comes from the user only: the server
  // setting a prop through a callback does not fire it. The switch's checkbox and the radio of
  // the view carry private ids of their own, so they are found through the container that holds
  // the tab's id; the select of the page size carries the tab's id itself.
  function onPrefsChange(event) {
    var input = event.target;
    if (!input || !input.closest) return;
    if (input.closest("#" + PERMANENT_ID)) {
      writePrefs({ show_permanent: !!input.checked });
    } else if (input.closest("#" + VIEW_ID)) {
      writePrefs({ view: input.value });
    } else if (input.id === PER_PAGE_ID || input.closest("#" + PER_PAGE_ID)) {
      var size = Number(input.value);
      if (isFinite(size)) writePrefs({ per_page: size });
    }
  }

  function makePill() {
    var pill = document.createElement("span");
    pill.className = BADGE_CLASS;
    pill.textContent = "NUEVO";
    pill.title = "Detectado después de tu última visita";
    pill.style.cssText = BADGE_CSS;
    return pill;
  }

  function applyNewBadges() {
    document.querySelectorAll(ROW_SEL).forEach(function (row) {
      var detected = Date.parse(row.getAttribute("data-valencia-detected") || "");
      var isNew = baseline !== null && !isNaN(detected) && detected > baseline;
      var pill = row.querySelector("." + BADGE_CLASS);
      if (isNew && !pill) {
        var host = row.querySelector("a") || row.firstChild;
        if (host && host.parentElement) host.parentElement.insertBefore(makePill(), host);
      } else if (!isNew && pill && pill.parentNode) {
        pill.parentNode.removeChild(pill);
      }
    });
  }

  // "Marcar como vistos": nothing was detected after "now", so the server
  // empties the notice; the pills of this page go with the moved baseline.
  function onMarkSeen(event) {
    var target = event.target;
    var btn = target && target.closest ? target.closest("#" + MARK_SEEN_ID) : null;
    if (!btn) return;
    event.preventDefault();
    baseline = Date.now();
    writeStamp(baseline);
    push(baseline);
    applyNewBadges();
  }

  // A link that opens the tab from elsewhere (the «Hoy en València» block of the Digest, T-219):
  // the link carries data-wt-open-tab="<tab id>", and the dashboard's tab bar is told to select it.
  // A plain <a href="#"> keeps working without the script: the tab is one click away in the bar.
  function onOpenTab(event) {
    var target = event.target;
    var link = target && target.closest ? target.closest("[" + OPEN_TAB_ATTR + "]") : null;
    if (!link) return;
    event.preventDefault();
    var setProps = window.dash_clientside && window.dash_clientside.set_props;
    var tab = link.getAttribute(OPEN_TAB_ATTR);
    if (!setProps || !tab) return;
    setProps("dashboard-tabs", { active_tab: tab });
  }

  // A day of the calendar: the button carries its ISO day in data-day; the server gets it through
  // the store, with a count so that the same day twice in a row is still a change. Delegated at the
  // document like the rest: the grid is re-created on every render.
  function onDayPick(event) {
    var target = event.target;
    var button = target && target.closest ? target.closest(DAY_SEL) : null;
    if (!button) return;
    var setProps = window.dash_clientside && window.dash_clientside.set_props;
    var day = button.getAttribute("data-day");
    if (!setProps || !day) return;
    dayPicks += 1;
    setProps(DAY_STORE_ID, { data: { day: day, n: dayPicks } });
  }

  // A chip of «Para ti»: the button carries its group (data-wt-pick) and its value (data-wt-value);
  // a click toggles the value in the stored choice, and the whole choice goes through the
  // preferences store, like the rest of what the tab remembers. The server renders the chips
  // again with the new state. Delegated like the rest: the panel is re-created on every render.
  function onPick(event) {
    var target = event.target;
    var chip = target && target.closest ? target.closest(PICK_SEL) : null;
    if (!chip) return;
    var group = chip.getAttribute(PICK_ATTR);
    var value = chip.getAttribute("data-wt-value");
    if (!group || !value) return;
    var prefs = readPrefs(); // a fresh parse: changing it changes nothing behind our back
    var stored = prefs.for_you && typeof prefs.for_you === "object" ? prefs.for_you : {};
    var choice = { categories: Array.isArray(stored.categories) ? stored.categories.slice() : [], zones: Array.isArray(stored.zones) ? stored.zones.slice() : [] };
    var at = choice[group].indexOf(value);
    if (at === -1) choice[group].push(value);
    else choice[group].splice(at, 1);
    writePrefs({ for_you: choice });
    restorePrefs();
  }

  // A star in «Para ti» changes the view: a starred event joins it, an unstarred one leaves. The
  // server's answer to the star (kg_state.js applies it to the stars) lands in the hidden outcome
  // element; once per answer, and only while the view is «Para ti», the view is asked for again.
  function followStar() {
    var outcome = document.getElementById(SAVE_OUTCOME_ID);
    if (!outcome || !outcome.textContent || outcome.textContent === outcomeSeen) return;
    outcomeSeen = outcome.textContent;
    var checked = document.querySelector("#" + VIEW_ID + " input:checked");
    if (checked && checked.value === FOR_YOU_VIEW) restorePrefs();
  }

  function refresh() {
    openVisit();
    applyNewBadges();
    followStar();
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
    // Delegated at the document: the controls are inside the tab, re-created on every render.
    document.addEventListener("click", onMarkSeen);
    document.addEventListener("click", onOpenTab);
    document.addEventListener("click", onDayPick);
    document.addEventListener("click", onPick);
    document.addEventListener("change", onPrefsChange);
    refresh();
    var target = document.getElementById("tab-content") || document.body;
    if (!target.dataset.wtValenciaObserved) {
      target.dataset.wtValenciaObserved = "1";
      new MutationObserver(scheduleRefresh).observe(target, { childList: true, subtree: true });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
