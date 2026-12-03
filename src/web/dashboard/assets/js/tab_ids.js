/* Ids of the links of a tab bar (T-209).
 *
 * dbc 2.0.4 builds its tab bars on React Bootstrap's Tabs and hands the key of a tab (its tab_id)
 * to its panel but not to its link: every link of a bar comes out with the id "<prefix>-tab-null"
 * and an aria-controls naming "<prefix>-tabpane-null", which is nowhere in the page, while its
 * panel carries the two ids the link should have had ("<prefix>-tabpane-<tab_id>" and, in
 * aria-labelledby, "<prefix>-tab-<tab_id>"). This pass copies them over: a link takes the id its
 * panel is labelled by, and names its panel in aria-controls. Links and panels come from the same
 * list of tabs, so the nth link owns the nth panel. A bar shaped otherwise (no tab content after
 * it, or another number of links than panels) is left alone.
 *
 * Runs after every render through a MutationObserver, as read_state.js does: a re-render can mount
 * new links, and React does not touch an attribute whose value it did not change, so the ids stay
 * between renders. Purely presentational: the bars select tabs by click, not by id.
 *
 * The same pass says when a bar has more links than its row shows (T-316): on a phone the bars are
 * one scrollable row without a scrollbar, and the fifth source of Benchmarks was nowhere for the eye.
 * A bar with links beyond its right edge takes the class wt-more-right, and wt-more-left once it is
 * scrolled; the stylesheet fades that edge into the colour of the bar. The marking waits for the next
 * frame, so one layout serves every mutation of a render.
 */
(function () {
  function nameLinks(bar) {
    var content = bar.nextElementSibling;
    if (!content || !content.classList.contains("tab-content")) return;
    // The links sit in the bar directly or in its nav-item wrappers (a div, whatever the bar's own tag)
    var links = bar.querySelectorAll(':scope > [role="tab"], :scope > * > [role="tab"]');
    var panels = content.querySelectorAll(':scope > [role="tabpanel"]');
    if (links.length === 0 || links.length !== panels.length) return;
    for (var i = 0; i < links.length; i++) {
      var link = links[i];
      var panel = panels[i];
      var named = panel.getAttribute("aria-labelledby");
      if (named && link.id !== named) link.id = named;
      if (panel.id && link.getAttribute("aria-controls") !== panel.id) link.setAttribute("aria-controls", panel.id);
    }
  }

  // The active link of a bar that does not fit is brought into view, once each time it changes
  // (T-169): the bar of the Garden opens on «Open Source», the ninth link, out of sight on a phone.
  // Only the bar scrolls, never the page; between changes a bar the reader scrolls by hand is
  // left alone.
  function revealActive(bar) {
    // dbc 2.0 marks the link with the class alone: it carries no aria-selected.
    var active = bar.querySelector('.nav-link.active[role="tab"]');
    if (!active) return;
    if (bar.dataset.wtActiveLink === active.id) return;
    bar.dataset.wtActiveLink = active.id;
    var scroller = bar;
    while (scroller && scroller !== document.body) {
      var style = window.getComputedStyle(scroller);
      if (/(auto|scroll)/.test(style.overflowX) && scroller.scrollWidth > scroller.clientWidth + 1) break;
      scroller = scroller.parentElement;
    }
    if (!scroller || scroller === document.body) return;
    var box = scroller.getBoundingClientRect();
    var link = active.getBoundingClientRect();
    if (link.left < box.left) scroller.scrollLeft -= box.left - link.left + 8;
    else if (link.right > box.right) scroller.scrollLeft += link.right - box.right + 8;
  }

  // Which edges of a bar hide links (T-316). A bar that fits, or one not on screen (zero width), has none.
  function markMore(bar) {
    var scrolls = bar.scrollWidth > bar.clientWidth + 1;
    bar.classList.toggle("wt-more-right", scrolls && bar.scrollLeft + bar.clientWidth < bar.scrollWidth - 1);
    bar.classList.toggle("wt-more-left", scrolls && bar.scrollLeft > 1);
  }

  // One watch per bar: the scroll of the reader moves the fade from one edge to the other as it goes.
  function watchMore(bar) {
    if (bar.dataset.wtMoreWatched) return;
    bar.dataset.wtMoreWatched = "1";
    bar.addEventListener("scroll", function () { markMore(bar); }, { passive: true });
  }

  var frame = 0;
  function markEveryBar() {
    frame = 0;
    document.querySelectorAll('[role="tablist"]').forEach(markMore);
  }
  function scheduleMarking() {
    if (!frame) frame = window.requestAnimationFrame(markEveryBar);
  }

  function apply() {
    document.querySelectorAll('[role="tablist"]').forEach(nameLinks);
    document.querySelectorAll('[role="tablist"]').forEach(revealActive);
    document.querySelectorAll('[role="tablist"]').forEach(watchMore);
    scheduleMarking();
  }

  function init() {
    var target = document.getElementById("react-entry-point") || document.body;
    apply();
    if (!target.dataset.wtTabIdsObserved) {
      target.dataset.wtTabIdsObserved = "1";
      new MutationObserver(apply).observe(target, { childList: true, subtree: true, attributes: true, attributeFilter: ["class"] });
      // A bar shown again after a resize was marked while hidden, as one that fits: a change of class shows it.
      window.addEventListener("resize", scheduleMarking);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
