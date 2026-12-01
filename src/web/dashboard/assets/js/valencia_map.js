/* "Mapa", the map of the Valencia Events tab (T-219).
 *
 * The controller of the tab (valencia_events_new_tab.py) shows the column #valencia-map-col in the map view and
 * writes one hidden element per event with coordinates into #valencia-map-points (class valencia-point; its
 * attributes data-lat, data-lon, data-title, data-url, data-when, data-where, data-address, data-zone,
 * data-category, data-color, data-free, data-permanent and data-basis). This script turns them into markers.
 * The points follow the filters and the switch of the permanent offers, every page of the list; the list under
 * the map is unchanged.
 *
 * Leaflet 1.9.4 comes from cdnjs, the script and its sheet, each with the subresource integrity hash cdnjs
 * publishes for it; the tiles from OpenStreetMap. No library is bundled and none is a Python dependency. It is
 * asked for the first time the column is shown: a user of the list never downloads it.
 *
 * A marker is a circle in the colour of its category, the colour the legend over the map shows (read from a
 * probe element that carries the same class, so the two cannot drift apart). An event the ETL could only place
 * at the centre of its zone (data-basis="zone") is dashed; a permanent offer (data-permanent) is a hollow ring.
 * Markers that would sit on top of one another are fanned out around the first, in pixels, so that each stays
 * clickable: laid out again on every zoom. A click opens a popup with the title (a link to the agenda), when,
 * where and the category, built as text: the titles come from other sites.
 *
 * The view is the block where most of the points lie (T-265): a circle around the median point that holds three points in
 * four, never under 2 km nor over 12. The view fits that block on every change, until the user moves the map; the points
 * outside stay markers, and the line under the map counts them with a way to see them all («Ver todos»). From then on
 * the view stays, and follows the points again only when a change leaves none in sight (a filter on another town).
 * Every fit goes through one function that lowers the floor of the map for the call and sets it afterwards to the zoom
 * of the fit (T-284): Leaflet keeps a fit above that floor, so a wider set of points was cut short.
 *
 * The popup of a marker is sized after the map (T-265): on a phone it takes at most four fifths of the width of the map
 * and three fifths of its height, and the map pans to make room when it opens.
 *
 * The map gives way when it cannot load: the script or the sheet fails or hangs, or no tile loads. The map
 * element hides, #valencia-map-notice says so, and the list below shows the same events: the tab degrades to
 * the list. The same when nothing has coordinates: the caption of the map says it, the list is complete.
 *
 * The map instance lives in #valencia-map, which no callback re-creates; when the tab is rendered again the
 * element is new and the map is made again.
 *
 * Purely client-side glue; re-applied after Dash re-renders (tab switches, filters) through a debounced
 * MutationObserver on the tab content, see valencia_state.js for the same pattern.
 */
(function () {
  "use strict";

  var COL_ID = "valencia-map-col";
  var MAP_ID = "valencia-map";
  var POINTS_ID = "valencia-map-points";
  var NOTICE_ID = "valencia-map-notice";
  var OUTSIDE_ID = "valencia-map-outside";
  var HIDDEN_CLASS = "d-none";
  var POINT_CLASS = "valencia-point";
  var DOT_CLASS = "valencia-map-dot";
  var TONE_CLASS = "valencia-map-tone-";

  var LEAFLET_JS = "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js";
  var LEAFLET_CSS = "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css";
  // The integrity hashes cdnjs publishes for 1.9.4 (https://api.cdnjs.com/libraries/leaflet/1.9.4): a file that is
  // not the one hashed never runs, and the map gives way.
  var LEAFLET_JS_INTEGRITY = "sha512-puJW3E/qXDqYp9IfhAI54BJEaWIfloJ7JWs7OeD5i6ruC9JZL1gERT1wjtwXFlh7CjE7ZJ+/vcRZRkIYIb6p4g==";  // pragma: allowlist secret - the integrity hash cdnjs publishes for Leaflet 1.9.4, not a credential
  var LEAFLET_CSS_INTEGRITY = "sha512-h9FcoyWjHcOcmEVkxOfTLnmZFWIH0iZhZT1H2TbOq55xssQGEJHEaIm+PgoUaZbRvQTNTluNOEfb1ZRy6D3BOw==";  // pragma: allowlist secret - same, for the stylesheet
  var TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
  // What the tiles ask for (the attribution policy of OpenStreetMap): the copyright line, as a link.
  var TILE_ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>';

  var CENTER = [39.4699, -0.3763]; // València
  var ZOOM = 12; // the city and its metropolitan area
  var MIN_ZOOM = 10; // the whole region, from more or less Sagunt to Cullera
  var ALL_MIN_ZOOM = 6; // «Ver todos» may lower the floor of the map to this zoom, no further (half a country on a phone)
  var MAX_ZOOM = 18;
  var FIT_MAX_ZOOM = 14; // the closest a handful of points at one place bring the view
  var FIT_PADDING = 24; // px
  var BLOCK_SHARE = 0.75; // the first view fits the block that holds this share of the points (T-265): three in four. On the real points of a week (2026-12-01), nine in ten made a block 6 km tall and a view at zoom 12 where the centre was a corner; three in four keeps the far tenth out, markers the line under the map counts
  var BLOCK_MIN_KM = 2; // a block is never smaller: a handful of neighbours is seen in its city, not in its street
  var BLOCK_MAX_KM = 12; // nor larger: a scattered set is seen as the city, not as the region
  var POPUP_MAX_WIDTH = 280; // px of content, on a wide map
  var POPUP_MIN_WIDTH = 180; // the narrowest the content gets on a small map, under the share
  var POPUP_WIDTH_SHARE = 0.8; // on a narrow map the popup takes at most this share of its width, the margins of Leaflet (44 px) apart
  var POPUP_HEIGHT_SHARE = 0.6; // and at most this share of the height of the map: what is longer scrolls inside
  var POPUP_MIN_HEIGHT = 120; // px
  var POPUP_PAN_PADDING = 12; // px the map keeps free around an open popup when it makes room for it
  var ZOOM_CONTROL_WIDTH = 40; // px the zoom control takes in the top-left corner of the map, margins included: a popup keeps clear of it
  var MARKER_RADIUS = 7; // px, at every zoom: a circle marker keeps its size
  var MARKER_GAP = 16; // px between the centres of two markers: their edges never touch
  var FAN_STEPS = 300; // the turns of a spiral a displaced marker may try before it accepts its place
  var MARKER_EDGE = "#111827"; // the page colour: a hairline that reads on the bright tiles
  var GOLDEN_ANGLE = 2.399963229728653; // radians: every turn of a spiral gets its own direction
  var SCRIPT_TIMEOUT_MS = 10000; // the script and the sheet: nothing by then, the map gives way
  var TILE_TIMEOUT_MS = 10000; // not one tile by then (failed, or hanging): the same
  var FAIL_AFTER_ERRORS = 4; // tiles refused in a row, none loaded: the map gives way without waiting for the clock
  var REFRESH_DELAY_MS = 150;

  // "idle" until the column is shown, "loading" while Leaflet is asked for, "ready", or "failed" for good.
  var state = "idle";
  var map = null; // the Leaflet map
  var tileLayer = null;
  var userMoved = false; // the user dragged or zoomed: the view is theirs from then on
  var fitting = false; // a zoom or a move the script asked for, not the user
  var tilesLoaded = 0;
  var tilesFailed = 0;
  var tileTimer = 0;
  var markers = []; // {marker, lat, lon}: the places as the ETL wrote them, the fan apart
  var rendered = ""; // the points on the map, as one string: what tells a change from a re-render
  var lastOutside = -1; // the count the line under the map says, or -1 when the points changed
  var scheduled = false;
  var colors = {}; // read once per name from the probe

  function byId(id) {
    return document.getElementById(id);
  }

  function columnShown() {
    var col = byId(COL_ID);
    return !!col && !col.classList.contains(HIDDEN_CLASS);
  }

  // Toggles the class only when it changes: the observer of the page watches the classes, and a write that
  // changes nothing would still wake it.
  function setHidden(element, hidden) {
    if (element && element.classList.contains(HIDDEN_CLASS) !== hidden) element.classList.toggle(HIDDEN_CLASS, hidden);
  }

  function readPoints() {
    var box = byId(POINTS_ID);
    if (!box) return [];
    var nodes = box.getElementsByClassName(POINT_CLASS);
    var points = [];
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      var lat = Number(node.getAttribute("data-lat"));
      var lon = Number(node.getAttribute("data-lon"));
      if (!isFinite(lat) || !isFinite(lon)) continue; // nothing is guessed of a broken record
      points.push({
        lat: lat,
        lon: lon,
        title: node.getAttribute("data-title") || "",
        url: node.getAttribute("data-url") || "",
        when: node.getAttribute("data-when") || "",
        where: node.getAttribute("data-where") || "",
        address: node.getAttribute("data-address") || "",
        zone: node.getAttribute("data-zone") || "",
        category: node.getAttribute("data-category") || "",
        color: node.getAttribute("data-color") || "secondary",
        free: node.getAttribute("data-free") === "1",
        permanent: node.getAttribute("data-permanent") === "1",
        approximate: node.getAttribute("data-basis") === "zone",
      });
    }
    return points;
  }

  // The colour of a category as the stylesheet paints the dot of the legend (valencia_events.css): read from a
  // probe element that carries the same class, so the markers and the legend cannot drift apart. The palette
  // lives there and nowhere else: the page repaints Bootstrap's own utilities in muted theme colours, too dark
  // for a marker on the tiles.
  function markerColor(name) {
    if (Object.prototype.hasOwnProperty.call(colors, name)) return colors[name];
    var probe = document.createElement("span");
    probe.className = DOT_CLASS + " " + TONE_CLASS + name;
    probe.style.cssText = "position:absolute;width:0;height:0;visibility:hidden;pointer-events:none;";
    document.body.appendChild(probe);
    var color = "";
    try {
      color = window.getComputedStyle(probe).backgroundColor;
    } catch (e) {
      color = "";
    }
    document.body.removeChild(probe);
    if (!color || color === "transparent" || color === "rgba(0, 0, 0, 0)") color = "#8a8f98"; // the grey of the rest
    colors[name] = color;
    return color;
  }

  function markerOptions(point) {
    var fill = markerColor(point.color);
    var options = { radius: MARKER_RADIUS, color: MARKER_EDGE, weight: 1.5, opacity: 1, fillColor: fill, fillOpacity: 0.92, bubblingMouseEvents: false };
    if (point.approximate) {
      options.dashArray = "3";
      options.weight = 2;
      options.fillOpacity = 0.5;
    }
    if (point.permanent) {
      options.color = fill; // a hollow ring in the colour of the category
      options.weight = 2.5;
      options.fillOpacity = 0.1;
    }
    return options;
  }

  function popupFor(point) {
    var box = document.createElement("div");
    box.className = "valencia-map-popup";
    var title = document.createElement(point.url ? "a" : "span");
    title.className = "valencia-map-popup-title";
    title.textContent = point.title;
    if (point.url) {
      title.href = point.url;
      title.target = "_blank";
      title.rel = "noopener noreferrer";
    }
    box.appendChild(title);
    box.appendChild(line(point.when, ""));
    if (point.where) box.appendChild(line(point.where, ""));
    // T-281: the address is not said again when it is the place itself, as when a source stores one text as the venue and as the
    // address (a Meetup record) or a record names no venue: same text, whatever the case or the spacing.
    if (point.address && !sameText(point.address, point.where)) box.appendChild(line(point.address, "valencia-map-popup-muted"));
    var badges = document.createElement("div");
    badges.className = "valencia-map-popup-badges";
    if (point.category) {
      // The category as the legend shows it: a dot in its colour and its name.
      var chip = document.createElement("span");
      chip.className = "valencia-map-popup-chip";
      var dot = document.createElement("span");
      dot.className = DOT_CLASS + " " + TONE_CLASS + point.color;
      chip.appendChild(dot);
      chip.appendChild(document.createTextNode(point.category));
      badges.appendChild(chip);
    }
    if (point.free) badges.appendChild(badge("Gratis", "bg-success"));
    if (point.permanent) badges.appendChild(badge("oferta permanente", "bg-secondary"));
    if (badges.childNodes.length) box.appendChild(badges);
    if (point.approximate) {
      box.appendChild(line("Ubicación aproximada: el centro de " + (point.zone || "su zona") + ".", "valencia-map-popup-muted"));
    }
    return box;
  }

  function line(text, className) {
    var element = document.createElement("div");
    element.className = "valencia-map-popup-line" + (className ? " " + className : "");
    element.textContent = text;
    return element;
  }

  // T-281: two texts say the same when they only differ in case or in spacing ("Carrer de la Lluna, 3" and "carrer de la  lluna, 3").
  function sameText(a, b) {
    return a.replace(/\s+/g, " ").trim().toLowerCase() === b.replace(/\s+/g, " ").trim().toLowerCase();
  }

  function badge(text, className) {
    var element = document.createElement("span");
    element.className = "badge " + className;
    element.textContent = text;
    return element;
  }

  function addMarker(point) {
    var marker = L.circleMarker([point.lat, point.lon], markerOptions(point));
    marker.bindPopup(popupFor(point), popupOptions());
    marker.on("popupopen", function () {
      marker.bringToFront();
    });
    marker.addTo(map);
    markers.push({ marker: marker, lat: point.lat, lon: point.lon });
  }

  // The popup of a marker follows the size of the map it opens on (T-265): on a phone the map is some 314 px wide, and a
  // popup of 280 px plus its margins covered it whole. The content keeps at most a share of the width and of the height
  // (what is longer scrolls inside), and autoPanPadding is the room the map makes, panning, when the popup opens: on the
  // left, also the width of the zoom control, which stands in the top-left corner and is drawn over a popup.
  function popupOptions() {
    var size = map.getSize();
    var maxWidth = Math.min(POPUP_MAX_WIDTH, Math.max(POPUP_MIN_WIDTH, Math.round(size.x * POPUP_WIDTH_SHARE) - 44));
    return {
      className: "valencia-map-popup-wrapper",
      minWidth: Math.min(POPUP_MIN_WIDTH, maxWidth),
      maxWidth: maxWidth,
      maxHeight: Math.max(POPUP_MIN_HEIGHT, Math.round(size.y * POPUP_HEIGHT_SHARE)),
      autoPanPadding: [POPUP_PAN_PADDING, POPUP_PAN_PADDING],
      autoPanPaddingTopLeft: [POPUP_PAN_PADDING + ZOOM_CONTROL_WIDTH, POPUP_PAN_PADDING],
    };
  }

  function resizePopups() {
    // A popup keeps the options it was bound with: they are set again on the map's new size, and the open one closes
    // (it would point at the wrong place of the map).
    for (var i = 0; i < markers.length; i++) {
      var popup = markers[i].marker.getPopup();
      if (popup) popup.options = popupOptions();
    }
    map.closePopup();
  }

  function clearMarkers() {
    for (var i = 0; i < markers.length; i++) map.removeLayer(markers[i].marker);
    markers = [];
    lastOutside = -1;
  }

  // Markers that would sit on top of one another share a fan around the first of them: a marker takes its place
  // unless one already placed is closer than MARKER_GAP, and then the first free turn of a spiral around it. What
  // counts is the screen, not the record: two addresses a few metres apart land on the same pixel too, so the fan
  // is laid out again on every zoom. In the order of the list: the earliest event keeps its place.
  function fanOut() {
    if (!map) return;
    var cells = {}; // the spots taken, by cell of MARKER_GAP pixels
    for (var i = 0; i < markers.length; i++) {
      var member = markers[i];
      var centre = map.project([member.lat, member.lon]);
      var spot = centre;
      for (var step = 1; step <= FAN_STEPS && !isFree(spot, cells); step++) {
        var angle = step * GOLDEN_ANGLE;
        var radius = MARKER_GAP * 0.75 * Math.sqrt(step);
        spot = { x: centre.x + radius * Math.cos(angle), y: centre.y + radius * Math.sin(angle) };
      }
      var key = Math.floor(spot.x / MARKER_GAP) + "," + Math.floor(spot.y / MARKER_GAP);
      if (!cells[key]) cells[key] = [];
      cells[key].push(spot);
      member.marker.setLatLng(map.unproject(spot));
    }
  }

  function isFree(spot, cells) {
    var cx = Math.floor(spot.x / MARKER_GAP);
    var cy = Math.floor(spot.y / MARKER_GAP);
    // A spot closer than MARKER_GAP is in one of the nine cells around: the cells are MARKER_GAP wide.
    for (var i = -1; i <= 1; i++) {
      for (var j = -1; j <= 1; j++) {
        var bucket = cells[cx + i + "," + (cy + j)];
        if (!bucket) continue;
        for (var k = 0; k < bucket.length; k++) {
          var dx = bucket[k].x - spot.x;
          var dy = bucket[k].y - spot.y;
          if (dx * dx + dy * dy < MARKER_GAP * MARKER_GAP) return false;
        }
      }
    }
    return true;
  }

  function anyInView() {
    var bounds = map.getBounds().pad(-0.02);
    for (var i = 0; i < markers.length; i++) {
      if (bounds.contains([markers[i].lat, markers[i].lon])) return true;
    }
    return false;
  }

  function median(values) {
    var middle = Math.floor(values.length / 2);
    return values.length % 2 ? values[middle] : (values[middle - 1] + values[middle]) / 2;
  }

  function distanceKm(a, b) {
    var toRad = Math.PI / 180;
    var dlat = (b[0] - a[0]) * toRad;
    var dlon = (b[1] - a[1]) * toRad;
    var h = Math.sin(dlat / 2) * Math.sin(dlat / 2) + Math.cos(a[0] * toRad) * Math.cos(b[0] * toRad) * Math.sin(dlon / 2) * Math.sin(dlon / 2);
    return 6371 * 2 * Math.atan2(Math.sqrt(h), Math.sqrt(1 - h));
  }

  // The block where most of the points lie (T-265): a circle around the median point (the middle of the latitudes and of
  // the longitudes: a point or two far away do not move it) whose radius holds BLOCK_SHARE of the points, never smaller
  // than BLOCK_MIN_KM nor larger than BLOCK_MAX_KM. The bounds are those of the points inside it. One event in Sagunt
  // used to fit the view on the whole region and leave València a corner of the map; now it stays a marker outside the
  // first view, and the line under the map says so.
  function mainBlock() {
    var lats = [];
    var lons = [];
    var i;
    for (i = 0; i < markers.length; i++) {
      lats.push(markers[i].lat);
      lons.push(markers[i].lon);
    }
    lats.sort(function (a, b) {
      return a - b;
    });
    lons.sort(function (a, b) {
      return a - b;
    });
    var centre = [median(lats), median(lons)];
    var points = [];
    for (i = 0; i < markers.length; i++) points.push({ lat: markers[i].lat, lon: markers[i].lon, d: distanceKm(centre, [markers[i].lat, markers[i].lon]) });
    var distances = points
      .map(function (p) {
        return p.d;
      })
      .sort(function (a, b) {
        return a - b;
      });
    var radius = distances[Math.min(distances.length - 1, Math.floor(BLOCK_SHARE * distances.length))] || 0;
    radius = Math.min(BLOCK_MAX_KM, Math.max(BLOCK_MIN_KM, radius));
    var bounds = L.latLngBounds(centre, centre);
    for (i = 0; i < points.length; i++) {
      if (points[i].d <= radius) bounds.extend([points[i].lat, points[i].lon]);
    }
    return bounds;
  }

  // The one fitBounds of this map (T-284). Leaflet keeps a fit above the floor of the map: the zoom it picks is clamped to minZoom
  // twice (getBoundsZoom, then setView), so a set of points wider than the floor lets see was cut short, and «Ver todos» stayed short
  // until its own code lowered the floor. Every fit goes through here. The floor is lowered to ALL_MIN_ZOOM for the call, the zoom
  // that takes the bounds is read as the fit reads it (Leaflet hands getBoundsZoom the padding of both sides), and the floor becomes
  // that zoom when it is wider than MIN_ZOOM, and MIN_ZOOM otherwise: the map cannot zoom out past what it shows, and a view inside
  // the city keeps its floor. The floor is written into map.options: a higher floor set through setMinZoom zooms the map back up
  // at once, which is the same trap the other way round.
  function fitBounds(bounds) {
    var before = map.options.minZoom;
    map.options.minZoom = ALL_MIN_ZOOM;
    var zoom = map.getBoundsZoom(bounds, false, [FIT_PADDING * 2, FIT_PADDING * 2]);
    map.options.minZoom = Math.min(MIN_ZOOM, zoom);
    fitting = true; // the move that follows is the script's
    map.fitBounds(bounds, { padding: [FIT_PADDING, FIT_PADDING], maxZoom: FIT_MAX_ZOOM, animate: false });
    setTimeout(function () {
      fitting = false;
    }, 0);
    if (map.options.minZoom !== before) map.fire("zoomlevelschange"); // what setMinZoom would tell the zoom control, without its zoom
  }

  function fitView() {
    fitBounds(mainBlock());
    sayOutside();
  }

  // «Ver todos»: every point in the view, the region if it takes it; from then on the view is the user's. The floor follows the fit.
  function fitAll() {
    var bounds = L.latLngBounds([[markers[0].lat, markers[0].lon]]);
    for (var i = 1; i < markers.length; i++) bounds.extend([markers[i].lat, markers[i].lon]);
    userMoved = true;
    fitBounds(bounds);
    sayOutside();
  }

  // The line under the map: how many points the view leaves outside, and the way to see them. Built as text, like the popup.
  // Written only when the count changes (lastOutside): the observer of the tab would read a rewrite as a change.
  function sayOutside() {
    var element = byId(OUTSIDE_ID);
    if (!element) return;
    var view = map.getBounds().pad(-0.02);
    var outside = 0;
    for (var i = 0; i < markers.length; i++) {
      if (!view.contains([markers[i].lat, markers[i].lon])) outside += 1;
    }
    if (outside === lastOutside) return;
    lastOutside = outside;
    element.textContent = "";
    if (!outside) {
      element.hidden = true;
      return;
    }
    var text = document.createElement("span");
    text.textContent = outside === 1 ? "1 evento está fuera de esta vista." : outside + " eventos están fuera de esta vista.";
    var button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-sm btn-outline-secondary ms-2 valencia-map-outside-all";
    button.textContent = "Ver todos";
    button.addEventListener("click", fitAll);
    element.appendChild(text);
    element.appendChild(button);
    element.hidden = false;
  }

  // --- the tiles: a map without one tile is no map -----------------------------------------------------------------------

  function watchTiles() {
    if (tileTimer) clearTimeout(tileTimer);
    tileTimer = setTimeout(checkTiles, TILE_TIMEOUT_MS);
  }

  function checkTiles() {
    tileTimer = 0;
    if (map && tilesLoaded === 0) fail();
  }

  function onTileLoad() {
    tilesLoaded += 1;
    if (tileTimer) {
      clearTimeout(tileTimer);
      tileTimer = 0;
    }
  }

  function onTileError() {
    // A tile that fails starts the clock (it may be the only one); a run of them with none loaded is a refusal:
    // no wait for the clock.
    if (tilesLoaded === 0 && ++tilesFailed >= FAIL_AFTER_ERRORS) fail();
    else watchTiles();
  }

  function ensureMap() {
    var container = byId(MAP_ID);
    if (!container) return null;
    if (map && map.getContainer() === container) return map;
    if (map) {
      map.remove(); // the tab was rendered again: its element is new
      map = null;
    }
    map = L.map(container, { center: CENTER, zoom: ZOOM, minZoom: MIN_ZOOM, maxZoom: MAX_ZOOM, scrollWheelZoom: false });
    var tiles = L.tileLayer(TILE_URL, { attribution: TILE_ATTRIBUTION, maxZoom: MAX_ZOOM });
    tileLayer = tiles;
    tiles.on("tileload", onTileLoad);
    tiles.on("tileerror", onTileError);
    tilesLoaded = 0;
    tilesFailed = 0;
    tiles.addTo(map);
    userMoved = false;
    map.on("zoomend", function () {
      if (!fitting) userMoved = true;
      fanOut();
      sayOutside();
    });
    map.on("dragend", function () {
      userMoved = true;
      sayOutside();
    });
    watchTiles();
    return map;
  }

  // The map gives way: hidden for good in this page, the notice in its place, the list below stands alone.
  function fail() {
    state = "failed";
    if (tileTimer) {
      clearTimeout(tileTimer);
      tileTimer = 0;
    }
    if (tileLayer) {
      // The tiles still loading will answer after the map is gone: nothing is left to hear them.
      tileLayer.off("tileload tileerror");
      tileLayer = null;
    }
    if (map) {
      map.remove();
      map = null;
    }
    markers = [];
    rendered = "";
    var notice = byId(NOTICE_ID);
    if (notice && notice.hidden) notice.hidden = false;
    setHidden(byId(MAP_ID), true);
  }

  // --- Leaflet, when the map view is shown -------------------------------------------------------------------------------

  function loadLeaflet(done) {
    var pending = 2; // the sheet and the script
    var finished = false;
    var timer = setTimeout(function () {
      finish(!!window.L && pending === 0);
    }, SCRIPT_TIMEOUT_MS);

    // Both are asked for at once; each answers once, with what it got.
    function settle(ok) {
      if (!ok) {
        finish(false);
        return;
      }
      pending -= 1;
      if (pending === 0) finish(!!window.L);
    }

    function finish(ok) {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      done(ok);
    }

    var sheet = document.createElement("link");
    sheet.rel = "stylesheet";
    sheet.href = LEAFLET_CSS;
    sheet.integrity = LEAFLET_CSS_INTEGRITY;
    sheet.crossOrigin = "anonymous";
    sheet.onload = function () {
      settle(true);
    };
    sheet.onerror = function () {
      settle(false);
    };
    var script = document.createElement("script");
    script.src = LEAFLET_JS;
    script.integrity = LEAFLET_JS_INTEGRITY;
    script.crossOrigin = "anonymous";
    script.referrerPolicy = "no-referrer";
    script.onload = function () {
      settle(!!window.L);
    };
    script.onerror = function () {
      settle(false);
    };
    document.head.appendChild(sheet);
    document.head.appendChild(script);
  }

  // --- the refresh ------------------------------------------------------------------------------------------------------

  function refresh() {
    var container = byId(MAP_ID);
    // A map whose element left the page (the tab was rendered again): let it go.
    if (map && (!container || map.getContainer() !== container)) {
      map.remove();
      map = null;
      markers = [];
      rendered = "";
    }
    if (!columnShown()) return; // the list, the calendar, «Para ti»: nothing to draw and nothing to load
    var notice = byId(NOTICE_ID);
    if (state === "failed") {
      if (notice && notice.hidden) notice.hidden = false;
      setHidden(container, true);
      return;
    }
    if (state === "idle") {
      state = "loading";
      loadLeaflet(function (ok) {
        state = ok ? "ready" : "failed";
        refresh();
      });
      return;
    }
    if (state !== "ready") return;
    var points = readPoints();
    var outside = byId(OUTSIDE_ID);
    if (!points.length) {
      // Nothing to mark: the caption says it, the map stays out, the list is complete.
      if (notice && !notice.hidden) notice.hidden = true;
      if (outside) outside.hidden = true;
      setHidden(container, true);
      if (map) clearMarkers();
      rendered = "";
      return;
    }
    if (!map) {
      ensureMap();
      if (!map) return;
      rendered = "";
    }
    if (notice && !notice.hidden) notice.hidden = true;
    setHidden(container, false);
    map.invalidateSize(); // the column may have just been shown
    var signature = JSON.stringify(points);
    if (signature !== rendered) {
      clearMarkers();
      for (var i = 0; i < points.length; i++) addMarker(points[i]);
      rendered = signature;
      fanOut();
      if (!userMoved || !anyInView()) fitView();
      else sayOutside();
    }
  }

  function scheduleRefresh() {
    if (scheduled) return;
    scheduled = true;
    setTimeout(function () {
      scheduled = false;
      refresh();
    }, REFRESH_DELAY_MS);
  }

  function init() {
    refresh();
    var target = document.getElementById("tab-content") || document.body;
    if (!target.dataset.wtValenciaMapObserved) {
      target.dataset.wtValenciaMapObserved = "1";
      // The points (children) and the column (its class says whether it is shown).
      new MutationObserver(scheduleRefresh).observe(target, { childList: true, subtree: true, attributes: true, attributeFilter: ["class"] });
    }
    window.addEventListener("resize", function () {
      if (!map || !columnShown()) return;
      map.invalidateSize();
      resizePopups();
      sayOutside(); // the view is the same; what it holds is not
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
