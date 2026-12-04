"""Guards on `zz_visual_refresh.css`, the sheet that loads last.

It carries the fixes for the legacy sheets that force their rules
(`css/mobile_responsive.css`, and `style.css` until its blanket rules went
with T-253). Each test pins one of them: when the fix is dropped or loses the
specificity it needs, the page breaks again with nothing failing elsewhere.
"""

import hashlib
import re
from pathlib import Path

from Tests.web.dashboard.sheet_rules import Rule, is_flagged, rules_in_context, rules_matching, rules_of, rules_where, value_of

ASSETS = Path(__file__).resolve().parents[3] / "src" / "web" / "dashboard" / "assets"
FINAL_SHEET = ASSETS / "zz_visual_refresh.css"
FINAL_SHEET_URL = "/assets/zz_visual_refresh.css"
LEGACY_SHEET = ASSETS / "style.css"
LEGACY_MOBILE_SHEET = ASSETS / "css" / "mobile_responsive.css"

# The line between a phone and a tablet: 768.2px, Firefox's layout viewport at a 768 px window (T-266).
PHONE = "@media (max-width: 768.2px)"
# The chain that gives a selector the specificity of the blanket background rule.
BLANKET_CHAIN = ":not(.table):not(.alert):not(.card):not(.nav-tabs)"
# What counts one class towards specificity: a class, or a pseudo-class with or without its argument.
CLASS_LEVEL = re.compile(r"\.[\w-]+|:[\w-]+(?:\([^)]*\))?")


def test_tab_links_lose_the_offsets_of_the_legacy_mobile_sheet():
    """Under 768px the legacy sheet moves every .nav-tabs .nav-link to -9999px.

    A subtab link keeps `position: relative` (its underline), so without the
    reset its bar renders empty on a phone. Since T-331 neither declaration
    carries a flag: the two only ever beat each other, and the reset wins by
    loading last at the same specificity.
    """
    legacy = next(((selectors, d) for selectors, d in rules_of(LEGACY_MOBILE_SHEET) if ".nav-tabs .nav-link" in selectors and str(d.get("left", "")).startswith("-9999px") and str(d.get("top", "")).startswith("-9999px")), None)
    assert legacy and {"#dashboard-tabs .nav-link", ".nav-tabs .nav-link"} <= set(legacy[0]), "the legacy sheet changed: re-check that tab links still need the reset"

    reset = next(((selectors, d) for selectors, d in rules_of(FINAL_SHEET) if ".nav-tabs .nav-link" in selectors and str(d.get("left", "")).startswith("auto") and str(d.get("top", "")).startswith("auto")), None)
    assert reset, "no rule of the final sheet brings .nav-tabs .nav-link back to left/top: auto"
    assert any(":hover" not in s and ":focus" not in s for s in reset[0]), "the reset only applies on hover or focus"
    for selector in (".nav-tabs .nav-link", "#dashboard-tabs .nav-link"):
        for prop in ("left", "top"):
            assert selector in reset[0], f"the reset does not cover {selector}: the legacy sheet wins {prop} back on a phone"
            assert _beats(reset[1][prop], legacy[1][prop], selector, selector), f"{selector}: the legacy sheet wins {prop} back on a phone"


def _specificity(selector: str) -> tuple[int, int, int]:
    """(ids, classes and pseudo-classes, types) of a selector, as a browser counts it."""
    types = re.findall(r"(?:^|[ >+~])([a-zA-Z][\w-]*)", selector)
    return selector.count("#"), len(CLASS_LEVEL.findall(selector)), len(types)


def _flagged(value: str | None) -> bool:
    """Whether a declaration carries `!important`."""
    return is_flagged(value)


def _beats(winner: str | None, loser: str | None, winner_selector: str, loser_selector: str, winner_at: int | None = None, loser_at: int | None = None) -> bool:
    """Whether the `winner` declaration beats the `loser` one for an element both selectors match.

    A flagged declaration beats one without the flag whatever its specificity; with the two equal, the more specific wins and a tie goes to the rule that comes
    later: the final sheet loads last, and inside one sheet the rule with the greater position (`winner_at` and `loser_at`, given only when the two sit in the
    same sheet). T-331 took out the flags that only ever beat each other, so most of these pairs are settled by specificity alone.
    """
    if _flagged(winner) != _flagged(loser):
        return _flagged(winner)
    mine, theirs = _specificity(winner_selector), _specificity(loser_selector)
    if mine != theirs:
        return mine > theirs
    return winner_at is None or loser_at is None or winner_at > loser_at


def _together(desktop: str | None, phone: str | None, prop: str) -> None:
    """The rule of a phone wins a tie with the desktop rule it narrows, so the two must carry the flag together."""
    assert not (_flagged(desktop) and not _flagged(phone)), f"a flagged desktop rule beats the rule of a phone on {prop} at every width"


def test_the_shine_of_a_tab_under_the_pointer_stays_inside_the_bar():
    """style.css sweeps a shine across a tab: a ::before placed against its containing block and as wide as it.

    A tab link is static (the reset above), so the block was the bar itself where the bar is sticky (from 1200 px, and on a phone) and the page in between: there the pointer over any tab made the page twice as wide, with a horizontal scrollbar and a jump. The link as the block is what the rule meant: a shine one tab wide, which the bar clips. Since T-331 the shine carries no flag (nothing rivalled it once the blanket rules were gone) and moves under the pointer by specificity alone.
    """
    shine = [(s, d) for s, d in rules_matching(LEGACY_SHEET, ".nav-link::before") if d.get("position", "").startswith("absolute") and d.get("width", "").startswith("100%")]
    assert shine and any(d.get("left", "").startswith("-100%") for _, d in shine), "the legacy shine is gone: drop the rule and this test"
    moves = [(s, d) for s, d in rules_matching(LEGACY_SHEET, ".nav-link:hover::before") if d.get("left", "").startswith("100%")]
    assert moves, "the legacy shine no longer moves: drop the rule and this test"
    for hover_selector, hover in moves:
        for selector, declarations in shine:
            assert _beats(hover["left"], declarations["left"], hover_selector, selector), "under the pointer the shine stays where it is"

    block = [(s, d) for s, d in rules_matching(FINAL_SHEET, ".nav-link") if d.get("position", "").startswith("relative")]
    assert {"html body .nav-tabs .nav-item .nav-link", "html body #dashboard-tabs .nav-item .nav-link"} <= {s for s, _ in block}, "no rule of the final sheet makes a tab link the block of its shine"
    block = dict(block)

    # Outranked by the reset above, it would be static again; on a phone the legacy sheet makes it absolute.
    static = {s: d for s, d in rules_matching(FINAL_SHEET, ".nav-link") if d.get("position", "").startswith("static") and s.endswith(".nav-link")}
    assert static, "the reset that makes tab links static is gone: re-check that the shine still needs its own rule"
    phone = next(((selectors, d) for selectors, d in rules_of(LEGACY_MOBILE_SHEET) if ".nav-tabs .nav-link" in selectors and str(d.get("position", "")).startswith("absolute")), ([], {}))
    for rival_selector, rival_position in [(s, d["position"]) for s, d in static.items()] + [(s, phone[1]["position"]) for s in (".nav-tabs .nav-link", "#dashboard-tabs .nav-link") if s in phone[0]]:
        winner = max(block, key=_specificity)
        assert _beats(block[winner]["position"], rival_position, winner, rival_selector), f"a tab link is made relative by nothing more specific than {rival_selector}"


def test_primary_buttons_keep_their_accent_without_the_chain():
    """Until T-253 the blanket rule of style.css painted every background dark with the chain's specificity, and the
    rule that gave .btn-primary its light accent had to carry the same chain, or the dark text of the button was left
    on a dark background.

    The blanket rule is gone. The rule keeps the accent by its own selector, at rest, under the pointer and on focus,
    and no selector of the sheet carries the chain any more.
    """
    chained = rules_matching(FINAL_SHEET, BLANKET_CHAIN)
    assert not chained, f"the blanket chain is back: {chained}"

    rest = [(s, d) for s, d in rules_matching(FINAL_SHEET, ".btn-primary") if ":hover" not in s and ":focus" not in s and "color" in d and "background" in d]
    assert any(s == ".btn-primary" for s, _ in rest), "no rule gives .btn-primary a background and a text color by its own selector"
    for _, declarations in rest:
        assert declarations["color"] == "var(--wt-accent-contrast) !important" and declarations["background"] == "#c4b5fd !important", declarations

    active = [(s, d) for s, d in rules_matching(FINAL_SHEET, ".btn-primary") if ":hover" in s or ":focus" in s]
    assert any(":hover" in s for s, _ in active) and any(":focus" in s for s, _ in active), "the pointer and the keyboard focus get no rule of their own"
    for _, declarations in active:
        assert declarations["color"] == "var(--wt-accent-contrast) !important" and declarations["background"] == "#ddd6fe !important", declarations


def _tablist_rule() -> Rule:
    """The rule of the final sheet that styles every tab bar at once."""
    return next(rule for rule in rules_in_context(FINAL_SHEET) if ".nav-tabs" in rule.selectors and {"flex-wrap", "overflow-x"} <= set(rule.declarations))


def _narrowed_on_a_phone(desktop: Rule, phone: Rule) -> None:
    """A rule of a phone narrows the rule of its bar for every width: it has to reach a phone, and a phone alone, and come after it.

    On a phone both apply with one selector, so with one flag or without: the rule that comes later wins. The rule for every width has to sit at
    the top level, or a tablet loses it.
    """
    assert desktop.context == "", f"the rule of the bar at every width sits under '{desktop.context}': a tablet or a desktop loses it"
    assert phone.context == PHONE, f"the rule for a phone sits under '{phone.context}' instead of '{PHONE}': it has to reach a phone, and a phone alone"
    assert phone.position > desktop.position, "the rule for a phone comes before the rule it narrows: on a phone the bar takes the shape of a desktop"


def test_main_bar_wraps_instead_of_scrolling():
    """The tablist rule forces one non-wrapping, scrollable line.

    The main bar held 18 tabs when T-169 wrapped it and holds 21 at the time of T-331: on one line it scrolled and hid eight of them at 1280 px. The override has to carry both the id and the class: with one of them it is less specific than `#dashboard-tabs` in the tablist rule. Since T-331 the two carry no flag on `flex-wrap`: they only ever beat each other, and the override wins by specificity alone. On a phone the bar is one scrollable row again: the rule that makes it so narrows the override, and wins there by coming later under the phone's media query.
    """
    main = "#dashboard-tabs.desktop-nav-tabs"
    wrapping = rules_where(FINAL_SHEET, main, **{"flex-wrap": "wrap", "overflow-x": "hidden"})
    assert wrapping, "no rule makes the main bar wrap instead of scrolling"
    assert all(":hover" not in s and ":focus" not in s for rule in wrapping for s in rule.selectors), "the main bar wraps only under the pointer or on focus"
    one_line = rules_where(FINAL_SHEET, main, **{"flex-wrap": "nowrap", "overflow-x": "auto"})
    assert one_line, "the rule for a phone (one scrollable row) is gone"
    _narrowed_on_a_phone(wrapping[0], one_line[0])

    tablist = _tablist_rule()
    for prop in ("flex-wrap", "overflow-x"):
        for rival in tablist.selectors:
            assert _beats(wrapping[0].declarations[prop], tablist.declarations[prop], main, rival, wrapping[0].position, tablist.position), f"the tablist rule wins {prop} back over {rival}: the main bar scrolls again"
        _together(wrapping[0].declarations[prop], one_line[0].declarations[prop], prop)


def test_subtab_bars_wrap_instead_of_scrolling():
    """The tablist rule forces one non-wrapping, scrollable line.

    News holds 12 subtabs, the garden 14 and the days of Cine 31: on one line each bar scrolled, and what did not fit was not there for the
    eye (T-206). The override has to outrank `[role="tablist"]`, `.nav-tabs` and `#dashboard-tabs` of the tablist rule, which is why it carries
    the class, the role and the id it leaves out; and it comes later in the sheet, so the rule for a phone wins there. Since T-331 no flag is
    left on `flex-wrap` and `scrollbar-width`: the tablist rule lost the ones the override only beat by its own.
    """
    subtab = '.nav-tabs[role="tablist"]:not(#dashboard-tabs)'
    wrapping = rules_where(FINAL_SHEET, subtab, **{"flex-wrap": "wrap", "overflow-x": "hidden"})
    assert wrapping, "no rule makes the bars of subtabs wrap instead of scrolling"
    assert all(":hover" not in s and ":focus" not in s for rule in wrapping for s in rule.selectors), "the bars of subtabs wrap only under the pointer or on focus"
    one_line = rules_where(FINAL_SHEET, subtab, **{"flex-wrap": "nowrap", "overflow-x": "auto", "scrollbar-width": "none"})
    assert one_line, "the rule for a phone (one scrollable row, no scrollbar) is gone"
    _narrowed_on_a_phone(wrapping[0], one_line[0])
    assert any(s.startswith(subtab) and s.endswith("::-webkit-scrollbar") and d.get("display") == "none" for s, d in rules_matching(FINAL_SHEET, subtab)), "Chromium needs the pseudo-element gone too"

    tablist = _tablist_rule()
    assert tablist.declarations["scrollbar-color"].startswith("var(--wt-accent)"), "a bar that still scrolls, the main one from a tablet to 1199 px, shows a thumb one can read"
    for prop in ("flex-wrap", "overflow-x"):
        for rival in tablist.selectors:
            assert _beats(wrapping[0].declarations[prop], tablist.declarations[prop], subtab, rival, wrapping[0].position, tablist.position), f"the tablist rule wins {prop} back over {rival}: the bars of subtabs scroll again"
        _together(wrapping[0].declarations[prop], one_line[0].declarations[prop], prop)
    # The phone hides the thumb the tablist rule draws.
    for rival in tablist.selectors:
        assert _beats(one_line[0].declarations["scrollbar-width"], tablist.declarations["scrollbar-width"], subtab, rival), f"a bar of subtabs shows its scrollbar on a phone: {rival} wins scrollbar-width back"


def test_checkboxes_and_radios_keep_their_mark():
    """The input rule paints every input one flat colour with one corner radius.

    A checkbox and a radio are not text fields: Bootstrap draws their mark as a background image and rounds a radio, and
    the bare `input` selector erased both, so "Mostrar retiradas" looked unchecked while it listed the retired credentials.
    """
    bare_input = re.compile(r"input(?::focus)?")  # the whole selector: `.Select-input > input` is a text field and stays painted
    painting = [(s, d) for s, d in rules_matching(FINAL_SHEET, "input") if bare_input.fullmatch(s) and {"background", "background-color", "border-radius", "border-color"} & set(d)]

    assert not painting, painting


def test_plotly_layers_do_not_cover_the_plot():
    """A graph stacks three layer svgs: the plot, the labels and the legend, the hover layer.

    style.css painted every one of them one flat colour, so the two upper ones covered the plot and every graph of the dashboard was an empty rectangle.
    The rule is gone (T-253): nothing may paint a layer again, from either sheet.
    """
    painting = [(sheet.name, s, d) for sheet in (LEGACY_SHEET, FINAL_SHEET) for s, d in rules_matching(sheet, ".main-svg") if {"background", "background-color"} & set(d)]
    painting = [(name, s, d) for name, s, d in painting if not all("transparent" in value for key, value in d.items() if key.startswith("background"))]
    assert not painting, f"a sheet paints the layer svgs of a graph again: {painting}"


def test_nothing_paints_the_content_of_a_cell_over_its_row():
    """`.table td a:hover` of style.css used to draw a purple pill behind a link, and until T-253 the blanket rule
    painted every element of a cell the page colour besides: in a striped table that covered the stripe and the hover
    of the row, a dark block inside a lighter frame, read as a box behind the title. The final sheet reset the content
    of a cell to transparent to undo both.

    Both rules are gone with T-253, and so is the reset. Nothing may paint the content of a cell again: no rule of
    either sheet gives a link in a table a background.
    """
    pills = [(sheet.name, s, d) for sheet in (LEGACY_SHEET, FINAL_SHEET) for s, d in rules_matching(sheet, ".table td a") if {"background", "background-color"} & set(d)]
    assert not pills, f"a sheet paints a link in a cell again: {pills}"


def test_a_link_in_a_cell_stays_readable_under_the_pointer():
    """`.table td a:hover` of style.css turned the text of a link dark, for a purple pill that the blanket rule then
    painted over: a link of any table vanished on hover, dark text on the page colour.

    The rule is gone (T-253). A link in a cell takes the rule of every link, which keeps !important: style.css still
    gives links their own colour with it (`a:hover`), and so does the rule of a cell that keeps the weight of the
    link.
    """
    legacy = [(s, d) for s, d in rules_matching(LEGACY_SHEET, "a:hover") if "color" in d]
    assert legacy and all(d.get("color").endswith("!important") for _, d in legacy), "the legacy sheet changed: re-check what a link in a cell needs on hover"

    links = rules_matching(FINAL_SHEET, "a:not(.btn)")
    hover = [(s, d) for s, d in links if ":hover" in s]
    assert hover and any(":focus" in s for s, _ in links), "no rule of the final sheet covers a link on hover and on focus"
    for selector, declarations in hover:
        assert declarations.get("color") == "#ddd6fe !important" and declarations.get("text-decoration") == "underline !important", (selector, declarations)


def test_an_outline_button_shows_its_fill_under_the_pointer():
    """`.btn-outline-primary:hover` of style.css turns the text of the button dark, for a purple fill.

    The blanket rule paints that fill over, so the button read as empty under the pointer: every start time of the
    Cine tab, and the buttons of Valencia Events and of Shortcuts. The fill comes from a rule as specific as the
    legacy one, which the final sheet outranks by loading last; the dark text of the legacy rule is readable on it.
    """
    legacy = [(s, d) for s, d in rules_matching(LEGACY_SHEET, ".btn-outline-primary") if ":hover" in s]
    assert legacy and all(d.get("color") == "#1E1E2E !important" for _, d in legacy), "the legacy sheet changed: re-check what an outline-primary button needs on hover"

    filled = [(s, d) for s, d in rules_matching(FINAL_SHEET, ".btn-outline-primary") if ":hover" in s and d.get("background-color") not in (None, "transparent !important")]
    assert filled, "no rule of the final sheet fills an outline-primary button on hover"
    assert any(":focus" in s for s, _ in rules_matching(FINAL_SHEET, ".btn-outline-primary")), "the keyboard focus gets no rule of its own"
    for selector, _ in filled:
        assert len(CLASS_LEVEL.findall(selector)) >= max(len(CLASS_LEVEL.findall(s)) for s, _ in legacy), selector


# --- What the scripts insert ---


def test_the_new_pills_keep_their_fill():
    """The "NUEVO" pills (Knowledge Garden, Valencia Events, Videos) are inserted by a script, with their look as an inline style.

    Until T-253 `*` and the blanket rule of style.css painted every element the page colour, `*` the text `#CDD6F4` too.
    Each one was `!important`, and each one over a plain inline style: the pill read as bare small text. An inline
    `!important` is the one declaration none of them outranks; it stays, so that the pill keeps its fill whatever a
    sheet does to a cell.
    """

    for script, pill_class in (("kg_state.js", "wt-kg-new-badge"), ("valencia_state.js", "wt-valencia-new-badge"), ("video_state.js", "wt-video-new-badge")):
        js = (ASSETS / "js" / script).read_text(encoding="utf-8")
        styles = re.findall(r'"[^"]*background:#A37FFF[^;]*;[^"]*"', js)
        assert styles, f"{script}: the style of the {pill_class} pill changed; keep its fill !important"
        assert all("background:#A37FFF !important" in style and "color:#fff !important" in style for style in styles), (script, styles)
        assert pill_class in js


# --- It is loaded once (T-205) ---


def _served_index() -> tuple[object, list[str], str]:
    """The app's test client, the stylesheet links of the rendered index in order, and its HTML."""
    from src.web.dashboard import app as dashboard_app

    client = dashboard_app.app.server.test_client()
    html = client.get("/").get_data(as_text=True)
    links = re.findall(r"<link\b([^>]*)>", html)
    stylesheets = [href for attributes in links if 'rel="stylesheet"' in attributes for href in re.findall(r'href="([^"]+)"', attributes)]
    return client, stylesheets, html


def test_no_stylesheet_is_linked_twice_and_the_final_one_still_loads_last():
    """Dash listed the sheet among the links it builds itself, and the index linked it again by hand so that it loaded after the legacy ones (T-205).

    Every first visit fetched two copies of it. It now stays out of Dash's list, and the hand-written link is the only one: still the last stylesheet, since the
    rules it carries win by order over the legacy sheets it neutralizes.
    """
    client, stylesheets, html = _served_index()
    final = [href for href in stylesheets if href.startswith(FINAL_SHEET_URL)]

    assert html.count("zz_visual_refresh.css") == 1, stylesheets
    assert len(set(stylesheets)) == len(stylesheets), stylesheets
    assert stylesheets[-1:] == final, stylesheets
    assert any("style.css" in href for href in stylesheets[:-1]) and any("mobile_responsive" in href for href in stylesheets[:-1])  # the sheets it overrides come first
    assert client.get(final[0]).status_code == 200, "left out of Dash's list, the sheet is still served at its path"


def test_the_link_of_the_final_sheet_changes_with_its_content(tmp_path):
    """A browser keeps its copy of the sheet under the URL it came from.

    The URL carries a token cut from the bytes of the file, so new content means a new URL and a browser holding the old copy asks for it.
    """
    from src.web.dashboard import app as dashboard_app

    sheet = tmp_path / "zz_visual_refresh.css"
    sheet.write_bytes(b"a{}")
    first = dashboard_app._asset_version(sheet)
    assert dashboard_app._asset_version(sheet) == first
    sheet.write_bytes(b"b{}")
    assert dashboard_app._asset_version(sheet) != first

    _, stylesheets, _ = _served_index()
    assert stylesheets[-1] == f"{FINAL_SHEET_URL}?v={hashlib.sha256(FINAL_SHEET.read_bytes()).hexdigest()[:10]}"


# --- The Videos toolbar (T-220) ---

VIDEOS_SHEET = ASSETS / "css" / "videos.css"
VIDEOS_SHEET_URL = "/assets/css/videos.css"
VIDEOS_SCRIPT = ASSETS / "js" / "video_state.js"


def _painted(stylesheet: Path, selector_part: str) -> list[tuple[str, dict[str, str]]]:
    """(selector, declarations) of the rules with `selector_part` among their selectors that paint a background."""
    return [(s, d) for s, d in rules_matching(stylesheet, selector_part) if {"background", "background-color"} & set(d)]


def test_the_videos_sheet_loads_once_versioned_ahead_of_the_final_sheet():
    """`videos.css` is a sheet of the Videos tab alone. Dash used to list it among its automatic assets, with the file time on its URL and no
    token cut from the bytes: a browser could hold the old copy after an edit (T-239). The index now links it by hand after Dash's sheets,
    versioned like the final sheet, and the final sheet still comes last.
    """
    client, stylesheets, html = _served_index()
    videos = [href for href in stylesheets if href.startswith(VIDEOS_SHEET_URL)]
    final = [href for href in stylesheets if href.startswith(FINAL_SHEET_URL)]

    assert len(videos) == 1 and html.count("videos.css") == 1, stylesheets
    assert videos[0] == f"{VIDEOS_SHEET_URL}?v={hashlib.sha256(VIDEOS_SHEET.read_bytes()).hexdigest()[:10]}", videos
    assert stylesheets[-1:] == final, "the final sheet is no longer the last one"
    assert client.get(videos[0]).status_code == 200, "the sheet is not served at the path the page links"


def test_an_active_video_filter_is_filled():
    """The seen / watch-later toggles of the Videos tab are outline buttons, and the final sheet paints their background one flat colour: on or off, the same button (T-220).

    `video_state.js` marks the one that is on with the class `wt-video-active` and the state `aria-pressed="true"`, and `videos.css` fills it. That sheet loads before the final one, so its rule wins by specificity alone, with `!important` against `!important`.
    """
    flat = _painted(FINAL_SHEET, ".btn-outline-secondary")
    assert flat, "the rules that flatten an outline button are gone: re-check that the active one still needs its own fill"

    filled = [(s, d) for s, d in rules_matching(VIDEOS_SHEET, ".wt-video-toggle") if ("wt-video-active" in s or 'aria-pressed="true"' in s) and ":hover" not in s and ":focus" not in s]
    assert filled, "no rule of videos.css fills the toggle that is on"
    for selector, declarations in filled:
        painted = [value for name, value in declarations.items() if name.startswith("background") or name == "color"]
        assert painted and all(value.endswith("!important") for value in painted), (selector, declarations)
        assert any(name.startswith("background") for name in declarations) and "color" in declarations, (selector, declarations)
        assert all(_specificity(selector) > _specificity(s) for s, _ in flat), selector

    hover = [(s, d) for s, d in rules_matching(VIDEOS_SHEET, ".wt-video-toggle") if ":hover" in s and ("wt-video-active" in s or 'aria-pressed="true"' in s)]
    for selector, declarations in hover:
        assert declarations.get("background-color", declarations.get("background", "")).endswith("!important"), (selector, declarations)
        assert all(_specificity(selector) > _specificity(s) for s, _ in flat), selector


def test_the_script_marks_the_toggle_the_way_the_sheet_fills_it():
    """One contract between the script and the sheet: the classes the rule selects are the ones the toolbar is built with and the script toggles."""
    js = VIDEOS_SCRIPT.read_text(encoding="utf-8")

    built = re.findall(r'class="(btn btn-sm btn-outline-secondary wt-video-toggle[^"]*)"', js)
    assert len(built) == 2, "the two toggles are not built as outline buttons with the class the sheet selects"
    assert 'classList.toggle("wt-video-active", on)' in js and 'setAttribute("aria-pressed", on ? "true" : "false")' in js, "the script no longer marks the toggle that is on"
    assert {s for s, _ in rules_matching(VIDEOS_SHEET, ".wt-video-toggle")} >= {f"html body #videos-state-toolbar .btn.wt-video-toggle{state}" for state in (".wt-video-active", '[aria-pressed="true"]')}


def test_the_nuevo_count_has_a_line_of_its_own():
    """The count used to sit in the row of the two toggles. Between a phone and a laptop there was no room for "41 NUEVO" beside them, and it broke over two lines (T-220)."""
    js = VIDEOS_SCRIPT.read_text(encoding="utf-8")

    # After the row of the toggles closes, the count opens as a block of its own.
    assert re.search(r'Ocultar vistos</button>"\s*\+\s*"</div>"\s*\+\s*\'<div id="wt-video-counts" class="small" aria-live="polite"></div>', js), (
        "the NUEVO count is no longer a block after the row of the toggles"
    )
    assert 'id="wt-video-counts"' in js and js.index("wt-video-hide-seen-btn") < js.index('id="wt-video-counts"')
    assert any(d.get("white-space") == "nowrap" for s, d in rules_matching(VIDEOS_SHEET, "#wt-video-counts") if ":hover" not in s), "nothing keeps the count on one line"


def test_the_empty_page_notice_is_framed():
    """The notice that explains an empty page is a plain div the script inserts: without a rule of its own it is a block with no edge."""
    notice = [(s, d) for s, d in rules_matching(VIDEOS_SHEET, "#wt-video-empty-notice") if ":hover" not in s and "border" in d and {"background", "background-color"} & set(d)]
    assert notice, "no rule of videos.css frames the notice"

    js = VIDEOS_SCRIPT.read_text(encoding="utf-8")
    # Hidden with Bootstrap's own class, which no rule of the sheet may paint over.
    assert 'id="wt-video-empty-notice" class="wt-video-empty-notice d-none"' in js
    assert not [d for _, d in rules_of(VIDEOS_SHEET) if "display" in d], "a display rule of videos.css would beat d-none"


# --- What the page no longer carries (T-232, T-236) ---


def test_the_overlay_navigation_of_the_phones_is_gone_with_its_script():
    """`mobile_navigation.js` built a full-screen list of the tabs behind a ☰ button, but it ran before Dash mounted the bar and never retried, and the
    refresh then hid whatever it built. A phone navigates with the bar itself, a row that scrolls (T-206). The script, its rules and the hidden container
    kept for it are gone (T-236); bringing an overlay back is a new decision, not a repair.
    """
    dashboard = ASSETS.parent
    assert not (dashboard / "js" / "mobile_navigation.js").exists()
    for sheet in (LEGACY_SHEET, LEGACY_MOBILE_SHEET, FINAL_SHEET):
        assert "mobile-nav" not in sheet.read_text(encoding="utf-8"), sheet.name

    from src.web.dashboard import app as dashboard_app

    def class_name(node):
        props = node.get("props", {}) if isinstance(node, dict) else vars(node)
        return props.get("className", "")

    layout = dashboard_app.app.layout
    layout = layout() if callable(layout) else layout  # a function since T-251: the page is drawn per request
    hidden = [node for node in layout.children if class_name(node) == "d-none"]
    assert not hidden, f"a container nothing fills is back in the layout: {hidden}"


def test_the_legacy_scripts_dash_never_served_are_gone():
    """`legacy_assets/js/` held four scripts outside the folder Dash serves, with the bar of another era in one of them and a test pinning that bar (T-232).

    `assets/js/items_per_page.js` was served on every load and logged on each: a page-size preference in localStorage that no tab reads (they keep their own constants), left from the
    customize-tabs modal (T-169).
    """
    dashboard = ASSETS.parent
    assert not (dashboard / "legacy_assets").exists()
    assert not (dashboard / "assets" / "js" / "items_per_page.js").exists()
    assert not list(dashboard.glob("**/tab_preferences*"))
    assert not list(Path(__file__).resolve().parents[2].glob("**/test_tab_preferences_manager.py"))


def test_a_score_cell_keeps_its_colour():
    """Both sheets give every table cell one text colour: `.table td` of style.css, without a flag since T-331, and of the final sheet, flagged.

    The BridgeBench table of Benchmarks says where a score sits in its column by the colour of its text, through a class on the cell
    (`_score_cell` of benchmarks_tab). An inline colour never showed against those rules, so the table was one flat colour for as long as
    the tab has existed. The rule of each class has to outrank both — by specificity, and by carrying the flag wherever a rival
    does — or it is flat again.
    """
    flat = [(sheet.name, selector, declarations) for sheet in (LEGACY_SHEET, FINAL_SHEET) for selectors, declarations in rules_of(sheet) for selector in selectors if selector == ".table td" and "color" in declarations]
    assert flat, "the rules that paint a cell one colour moved: re-check what a score cell has to outrank"
    highest = max(_specificity(selector) for _, selector, _ in flat)

    for bucket in ("top", "high", "mid", "low"):
        rule = [(s, d) for s, d in rules_matching(FINAL_SHEET, f".table td.wt-score-{bucket}") if "color" in d]
        assert rule, f"no rule of the final sheet colours a .wt-score-{bucket} cell"
        assert all(":hover" not in s and ":focus" not in s and _specificity(s) > highest for s, _ in rule), f"a .wt-score-{bucket} cell is coloured by nothing more specific than .table td"
        for _, declarations in rule:
            for sheet, _, rival in flat:
                assert not (_flagged(rival["color"]) and not _flagged(declarations["color"])), f".table td of {sheet} keeps its flag and paints a .wt-score-{bucket} cell flat"
