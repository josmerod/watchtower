/* Read/unread state for news rows (spec 01 F2).
 *
 * Rows carry data-item-hash attributes; this script keeps a Set of read
 * hashes in localStorage ("wt_read_hashes"), dims read rows and can hide
 * them entirely when the toggle is active. Works across Dash re-renders
 * via a debounced MutationObserver on the tab content.
 *
 * The toolbar is any elements with the classes below: News has one and the
 * Feeds tab another (T-131). Only one main tab is in the page at a time, and
 * the read set and the toggle are shared.
 */
(function () {
  var STORE_KEY = "wt_read_hashes";
  var TOGGLE_KEY = "wt_hide_read";
  var MARK_CLASS = "wt-mark-all-read";
  var TOGGLE_CLASS = "wt-toggle-hide-read";
  var COUNT_CLASS = "wt-read-count";
  var scheduled = false;

  function readSet() {
    try {
      return new Set(JSON.parse(localStorage.getItem(STORE_KEY) || "[]"));
    } catch (e) {
      return new Set();
    }
  }

  function writeSet(set) {
    localStorage.setItem(STORE_KEY, JSON.stringify(Array.from(set).slice(-5000)));
  }

  function hideIsOn() {
    return localStorage.getItem(TOGGLE_KEY) === "1";
  }

  function toggleLabel(hide) {
    return hide ? "Ocultar leídos: SÍ" : "Ocultar leídos: NO";
  }

  // One note per table, shown when the toggle hides every row of it: a bare header reads as a broken page (T-131).
  var NOTE_CLASS = "wt-all-read-note";

  function updateNotes(hide) {
    var tables = new Set();
    document.querySelectorAll("tr[data-item-hash]").forEach(function (row) {
      var table = row.closest("table");
      if (table) tables.add(table);
    });
    tables.forEach(function (table) {
      var rows = table.querySelectorAll("tr[data-item-hash]");
      var allHidden = hide && rows.length > 0 && Array.prototype.every.call(rows, function (row) {
        return row.style.display === "none";
      });
      // The table sits in its scroll wrapper (or straight in the results container): the note goes after that.
      var holder = table.parentElement;
      var next = holder.nextElementSibling;
      var note = next && next.classList.contains(NOTE_CLASS) ? next : null;
      if (allHidden && !note) {
        note = document.createElement("div");
        note.className = NOTE_CLASS + " text-center text-muted small py-4";
        note.textContent = "Todo lo mostrado en esta página está leído.";
        holder.after(note);
      } else if (!allHidden && note) {
        note.remove();
      }
    });
  }

  function apply() {
    var hide = hideIsOn();
    var set = readSet();
    var rows = document.querySelectorAll("tr[data-item-hash]");
    rows.forEach(function (row) {
      var isRead = set.has(row.getAttribute("data-item-hash"));
      row.classList.toggle("wt-item-read", isRead);
      row.style.display = hide && isRead ? "none" : "";
    });
    updateNotes(hide);
    var text = set.size ? set.size + " leídos" : "";
    document.querySelectorAll("." + COUNT_CLASS).forEach(function (badge) {
      if (badge.textContent !== text) {
        badge.textContent = text;
      }
    });
  }

  function scheduleApply() {
    if (scheduled) return;
    scheduled = true;
    setTimeout(function () {
      scheduled = false;
      bindControls();
      apply();
    }, 150);
  }

  // What a click marks is what is rendered, never every row of the document: News keeps its twelve subtabs in
  // the DOM and the closed ones are display:none, so a row without a layout box was never shown (T-518).
  function markAllVisible() {
    var set = readSet();
    document.querySelectorAll("tr[data-item-hash]").forEach(function (row) {
      if (row.getClientRects().length === 0) return;
      set.add(row.getAttribute("data-item-hash"));
    });
    writeSet(set);
    localStorage.setItem("wt_last_mark_all", new Date().toISOString());
    apply();
  }

  function toggleHide() {
    localStorage.setItem(TOGGLE_KEY, hideIsOn() ? "0" : "1");
    bindControls();
    apply();
  }

  function bindControls() {
    var label = toggleLabel(hideIsOn());
    document.querySelectorAll("." + MARK_CLASS).forEach(function (mark) {
      if (mark.dataset.bound) return;
      mark.dataset.bound = "1";
      mark.addEventListener("click", markAllVisible);
    });
    document.querySelectorAll("." + TOGGLE_CLASS).forEach(function (toggle) {
      if (!toggle.dataset.bound) {
        toggle.dataset.bound = "1";
        toggle.addEventListener("click", toggleHide);
      }
      // The layout always renders the «NO» label; the toggle outlives a page load.
      if (toggle.textContent !== label) {
        toggle.textContent = label;
      }
    });
  }

  function init() {
    bindControls();
    apply();
    var target = document.getElementById("tab-content") || document.body;
    if (!target.dataset.wtReadObserved) {
      target.dataset.wtReadObserved = "1";
      new MutationObserver(scheduleApply).observe(target, { childList: true, subtree: true });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
