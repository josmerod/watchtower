/* Seen / watch-later state for video cards (spec 04 F1) + NUEVO badges
 * (spec 04 F5).
 *
 * Cards carry data-video-hash attributes; this script keeps two Sets in
 * localStorage ("wt_video_seen", "wt_video_later"), dims seen cards,
 * highlights watch-later ones, and fills the #videos-state-toolbar with a
 * "▶ Ver más tarde" filter and a hide-seen toggle. Purely client-side;
 * re-binds after Dash re-renders via a debounced MutationObserver.
 *
 * The server knows nothing of those two filters, so the script also keeps what
 * the page says true once it has hidden cards (T-220): the count line of the
 * videos container counts what is visible, says how many it hid and why, and a
 * notice under the toolbar explains a page left empty. The notice lives in
 * the toolbar, outside the container the server repaints.
 *
 * NUEVO (F5): cards also carry data-published-at (ISO 8601). On load the
 * script compares it with localStorage "wt_videos_last_visit": cards newer
 * than the previous visit get a small "NUEVO" pill and the toolbar counts
 * them. The stored timestamp is then bumped (debounced) so the next visit
 * only badges what arrived since. First visit ever: just record, no badges.
 */
(function () {
  var SEEN_KEY = "wt_video_seen";
  var LATER_KEY = "wt_video_later";
  var FILTER_KEY = "wt_video_filter_later";
  var HIDE_SEEN_KEY = "wt_video_hide_seen";
  var LAST_VISIT_KEY = "wt_videos_last_visit";
  // What each filter is called on screen, in the words its button uses while on.
  var FILTER_LABEL = { later: "Solo ver más tarde", seen: "Ocultando vistos" };
  var scheduled = false;

  /* ---- NUEVO badges (spec 04 F5) ---- */

  // Read once per page load: badges for this whole session (pagination,
  // filters, tab switches) compare against the PREVIOUS visit's stamp.
  var sessionBaseline = null;
  var visitStampScheduled = false;

  function stampLastVisit() {
    var raw = parseInt(localStorage.getItem(LAST_VISIT_KEY) || "", 10);
    if (isNaN(raw)) {
      // First visit ever: set the baseline and show no badges.
      sessionBaseline = Date.now();
      localStorage.setItem(LAST_VISIT_KEY, String(sessionBaseline));
      return;
    }
    sessionBaseline = raw;
    // Debounced bump: keep showing this session's badges while the user
    // browses, but the next page load sees "now" as the last visit.
    if (!visitStampScheduled) {
      visitStampScheduled = true;
      setTimeout(function () {
        localStorage.setItem(LAST_VISIT_KEY, String(Date.now()));
      }, 2500);
    }
  }

  function isNewCard(card) {
    var attr = card.getAttribute("data-published-at");
    if (!attr) return false;
    var published = Date.parse(attr);
    return !isNaN(published) && published > sessionBaseline;
  }

  // The grid cell Dash draws around a card: the column the card fills. The cell is what hides. The card alone left an empty
  // slot where it stood, so three seen videos tore three holes in the page (T-220).
  function cellOf(card) {
    var cell = card.parentElement;
    return cell && /\bcol-(?:auto|\d|sm|md|lg|xl|xxl)/.test(cell.className) ? cell : card;
  }

  function isShown(card) {
    return cellOf(card).style.display !== "none";
  }

  // Write a text only when it changes. The observer below watches every child list, so a text node rewritten on
  // each pass would queue the next pass for ever, and a notice rebuilt every 150 ms would take its buttons away
  // from under the pointer.
  function setText(element, text) {
    if (element && element.textContent !== text) element.textContent = text;
  }

  function pageCards() {
    return Array.prototype.slice.call(document.querySelectorAll("[data-video-hash]"));
  }

  function applyNewBadges() {
    var fresh = 0;
    pageCards().forEach(function (card) {
      // Judged again on every pass. Dash reuses a card's element for whichever video takes its place when the page
      // changes, so a verdict kept on the element badged the newcomer with the video it replaced.
      var isNew = sessionBaseline !== null && isNewCard(card);
      var pill = card.querySelector(".wt-video-new-badge");
      if (!isNew) {
        if (pill) pill.remove();
        return;
      }
      if (!isShown(card)) return; // the count is of the new videos the visitor can see
      fresh++;
      if (pill) return;
      card.style.position = card.style.position || "relative";
      pill = document.createElement("span");
      pill.className = "wt-video-new-badge";
      pill.textContent = "NUEVO";
      // The fill and the text are !important: the blanket rules of style.css are too, and an
      // inline style they outrank leaves the pill as bare text.
      pill.style.cssText =
        "position:absolute;top:8px;left:8px;z-index:6;background:#A37FFF !important;color:#fff !important;" +
        "font-size:0.62rem;font-weight:700;letter-spacing:.03em;padding:1px 8px;" +
        "border-radius:999px;text-transform:uppercase;box-shadow:0 1px 4px rgba(0,0,0,.35);";
      card.insertBefore(pill, card.firstChild);
    });
    var counts = document.getElementById("wt-video-counts");
    if (counts) {
      setText(counts, fresh > 0 ? fresh + " NUEVO" : "");
      // The colour comes from videos.css: an inline style loses to the sheet's !important rules.
      counts.classList.toggle("wt-video-has-new", fresh > 0);
    }
  }

  /* ---- Seen / watch-later state (spec 04 F1) ---- */

  function readSet(key) {
    try {
      return new Set(JSON.parse(localStorage.getItem(key) || "[]"));
    } catch (e) {
      return new Set();
    }
  }

  function writeSet(key, set) {
    localStorage.setItem(key, JSON.stringify(Array.from(set).slice(-5000)));
  }

  function flagOn(key) {
    return localStorage.getItem(key) === "1";
  }

  // The filters that are on, and why each hides a card.
  function activeReasons() {
    var reasons = [];
    if (flagOn(FILTER_KEY)) reasons.push(FILTER_LABEL.later);
    if (flagOn(HIDE_SEEN_KEY)) reasons.push(FILTER_LABEL.seen);
    return reasons;
  }

  function setActive(button, on) {
    // What marks the button as on: the class videos.css fills, and the pair Bootstrap styles.
    button.classList.toggle("wt-video-active", on);
    button.setAttribute("aria-pressed", on ? "true" : "false");
    button.classList.toggle("btn-secondary", on);
    button.classList.toggle("btn-outline-secondary", !on);
  }

  function updateToolbar() {
    var later = readSet(LATER_KEY);
    var seen = readSet(SEEN_KEY);
    var filterOn = flagOn(FILTER_KEY);
    var hideOn = flagOn(HIDE_SEEN_KEY);
    var f = document.getElementById("wt-video-filter-btn");
    var h = document.getElementById("wt-video-hide-seen-btn");
    if (f) {
      setActive(f, filterOn);
      setText(f, (filterOn ? "▶ " + FILTER_LABEL.later + " (" : "▶ Ver más tarde (") + later.size + ")");
    }
    if (h) {
      setActive(h, hideOn);
      // On, the button names what it is doing (hiding the seen ones), not what it shows (T-220).
      setText(h, (hideOn ? "👁 " + FILTER_LABEL.seen + " (" : "👁 Ocultar vistos (") + seen.size + ")");
    }
  }

  function buildToolbar() {
    var slot = document.getElementById("videos-state-toolbar");
    if (!slot) return;
    if (!slot.childElementCount) {
      // The buttons on one wrapping row; the NUEVO count on a line of its own, so it never breaks between them.
      slot.innerHTML =
        '<div class="d-flex flex-wrap">' +
          '<button type="button" id="wt-video-filter-btn" class="btn btn-sm btn-outline-secondary wt-video-toggle me-2 mb-2" aria-pressed="false">' +
          "▶ Ver más tarde</button>" +
          '<button type="button" id="wt-video-hide-seen-btn" class="btn btn-sm btn-outline-secondary wt-video-toggle mb-2" aria-pressed="false">' +
          "👁 Ocultar vistos</button>" +
        "</div>" +
        '<div id="wt-video-counts" class="small" aria-live="polite"></div>' +
        '<div id="wt-video-empty-notice" class="wt-video-empty-notice d-none" role="status"></div>';
      document.getElementById("wt-video-filter-btn").addEventListener("click", function () {
        localStorage.setItem(FILTER_KEY, flagOn(FILTER_KEY) ? "0" : "1");
        refresh();
      });
      document.getElementById("wt-video-hide-seen-btn").addEventListener("click", function () {
        localStorage.setItem(HIDE_SEEN_KEY, flagOn(HIDE_SEEN_KEY) ? "0" : "1");
        refresh();
      });
    }
    updateToolbar();
  }

  function apply() {
    var seen = readSet(SEEN_KEY);
    var later = readSet(LATER_KEY);
    var filterLater = flagOn(FILTER_KEY);
    var hideSeen = flagOn(HIDE_SEEN_KEY);
    pageCards().forEach(function (card) {
      var hash = card.getAttribute("data-video-hash");
      var isSeen = seen.has(hash);
      var isLater = later.has(hash);
      card.classList.toggle("wt-item-read", isSeen); // reuses the news dim style
      card.classList.toggle("border-warning", isLater);
      var show = true;
      if (filterLater && !isLater) show = false;
      if (hideSeen && isSeen) show = false;
      cellOf(card).style.display = show ? "" : "none";
      card.querySelectorAll(".wt-video-seen-btn").forEach(function (b) {
        b.classList.toggle("btn-success", isSeen);
        b.classList.toggle("btn-outline-secondary", !isSeen);
      });
      card.querySelectorAll(".wt-video-later-btn").forEach(function (b) {
        b.classList.toggle("btn-warning", isLater);
        b.classList.toggle("btn-outline-secondary", !isLater);
      });
    });
  }

  /* ---- What the page says once cards are hidden (T-220) ---- */

  function plural(count, one, many) {
    return count === 1 ? one : many;
  }

  // The count line: the number the server wrote counts the page, not what the visitor sees.
  function updateCountLine(shown, total) {
    var line = document.getElementById("videos-count-line");
    var number = document.getElementById("wt-video-shown");
    var verb = document.getElementById("wt-video-shown-verb");
    if (!line || !number) return;
    setText(number, String(shown));
    setText(verb, shown === 1 ? "📺 Se muestra" : "📺 Se muestran");
    var reasons = activeReasons();
    var hidden = total - shown;
    var note = document.getElementById("wt-video-hidden-note");
    if (hidden > 0) {
      if (!note) {
        note = document.createElement("span");
        note.id = "wt-video-hidden-note";
        line.appendChild(note);
      }
      // The space is in the text: a margin would only look like one, and the line is also copied and read aloud.
      setText(note, " (" + hidden + " " + plural(hidden, "oculto", "ocultos") + " por " + reasons.map(function (reason) { return "«" + reason + "»"; }).join(" y ") + ")");
    } else if (note) {
      note.remove();
    }
  }

  function removeFilterButton(key, label) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-sm btn-outline-secondary me-2 mt-2";
    button.textContent = "Quitar «" + label + "»";
    button.addEventListener("click", function () {
      localStorage.setItem(key, "0");
      refresh();
    });
    return button;
  }

  // A page the server filled, left empty by the filters: say so, and offer to lift them.
  function updateEmptyNotice(shown, total) {
    var notice = document.getElementById("wt-video-empty-notice");
    if (!notice) return;
    var reasons = activeReasons();
    if (total === 0 || shown > 0 || reasons.length === 0) {
      if (notice.dataset.message !== undefined) {
        delete notice.dataset.message; // forgotten, so that the same message can bring it back later
        notice.classList.add("d-none");
        notice.textContent = "";
      }
      return;
    }
    var later = readSet(LATER_KEY).size;
    var seen = readSet(SEEN_KEY).size;
    // Why each card is hidden. With both filters on a card is hidden by either, so neither alone is said of all of them.
    var why;
    if (reasons.length === 2) {
      why = "cada uno está fuera de tu lista de ver más tarde (" + later + " " + plural(later, "vídeo", "vídeos") + ") o marcado como visto (" + seen + " " + plural(seen, "vídeo", "vídeos") + " en total)";
    } else if (flagOn(FILTER_KEY)) {
      why = "ninguno está en tu lista de ver más tarde (" + later + " " + plural(later, "vídeo", "vídeos") + ")";
    } else {
      why = "todos están marcados como vistos (" + seen + " " + plural(seen, "vídeo", "vídeos") + " en total)";
    }
    var message =
      (total === 1 ? "El único vídeo de esta página está oculto" : "Los " + total + " vídeos de esta página están ocultos") +
      " por " + reasons.map(function (reason) { return "«" + reason + "»"; }).join(" y ") + ": " + why + ".";
    // Built once per message: the buttons are left in place from one pass to the next.
    if (notice.dataset.message === message) return;
    notice.dataset.message = message;
    notice.textContent = "";
    var text = document.createElement("div");
    text.textContent = message;
    notice.appendChild(text);
    // One button to lift each filter, named as the filter's own button reads while it is on.
    var actions = document.createElement("div");
    actions.className = "d-flex flex-wrap";
    if (flagOn(FILTER_KEY)) actions.appendChild(removeFilterButton(FILTER_KEY, FILTER_LABEL.later));
    if (flagOn(HIDE_SEEN_KEY)) actions.appendChild(removeFilterButton(HIDE_SEEN_KEY, FILTER_LABEL.seen));
    notice.appendChild(actions);
    notice.classList.remove("d-none");
  }

  function updateCount() {
    var cards = pageCards();
    var shown = cards.filter(isShown).length;
    updateCountLine(shown, cards.length);
    updateEmptyNotice(shown, cards.length);
  }

  /* ---- Binding ---- */

  function bindCards() {
    pageCards().forEach(function (card) {
      var hash = card.getAttribute("data-video-hash");
      var seenBtn = card.querySelector(".wt-video-seen-btn");
      var laterBtn = card.querySelector(".wt-video-later-btn");
      if (seenBtn && !seenBtn.dataset.bound) {
        seenBtn.dataset.bound = "1";
        seenBtn.addEventListener("click", function (e) {
          e.preventDefault();
          e.stopPropagation();
          var set = readSet(SEEN_KEY);
          if (set.has(hash)) set.delete(hash);
          else set.add(hash);
          writeSet(SEEN_KEY, set);
          refresh();
        });
      }
      if (laterBtn && !laterBtn.dataset.bound) {
        laterBtn.dataset.bound = "1";
        laterBtn.addEventListener("click", function (e) {
          e.preventDefault();
          e.stopPropagation();
          var set = readSet(LATER_KEY);
          if (set.has(hash)) set.delete(hash);
          else set.add(hash);
          writeSet(LATER_KEY, set);
          refresh();
        });
      }
    });
  }

  function refresh() {
    buildToolbar();
    bindCards();
    apply();
    updateCount();
    applyNewBadges();
  }

  function scheduleRefresh() {
    if (scheduled) return;
    scheduled = true;
    setTimeout(function () {
      scheduled = false;
      refresh();
    }, 150);
  }

  var observer = new MutationObserver(scheduleRefresh);
  observer.observe(document.body, { childList: true, subtree: true });
  document.addEventListener("DOMContentLoaded", refresh);
  stampLastVisit();
  refresh();
})();
