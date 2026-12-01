"""Guards on `zz_visual_refresh.css`, the sheet that loads last.

It carries the fixes for the blanket `!important` rules of the legacy sheets
(`style.css`, `css/mobile_responsive.css`). Each test pins one of them: when
the fix is dropped or loses the specificity it needs, the page breaks again
with nothing failing elsewhere.
"""

import hashlib
import re
from pathlib import Path

from src.utils.file_system import get_project_root

ASSETS = Path(get_project_root()) / "src" / "web" / "dashboard" / "assets"
FINAL_SHEET = ASSETS / "zz_visual_refresh.css"
FINAL_SHEET_URL = "/assets/zz_visual_refresh.css"
LEGACY_SHEET = ASSETS / "style.css"
LEGACY_MOBILE_SHEET = ASSETS / "css" / "mobile_responsive.css"

RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
# The chain that gives a selector the specificity of the blanket background rule.
BLANKET_CHAIN = ":not(.table):not(.alert):not(.card):not(.nav-tabs)"
# What counts one class towards specificity: a class, or a pseudo-class with or without its argument.
CLASS_LEVEL = re.compile(r"\.[\w-]+|:[\w-]+(?:\([^)]*\))?")


def _split_selectors(text: str) -> list[str]:
    """The selectors of a list, split on the commas outside its parentheses.

    `:is(div, span)` holds commas of its own: a plain split turns it into two selectors.
    """
    selectors, depth, start = [], 0, 0
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            selectors.append(text[start:index])
            start = index + 1
    selectors.append(text[start:])
    return [selector.strip() for selector in selectors if selector.strip()]


def rules_of(stylesheet: Path) -> list[tuple[list[str], dict[str, str]]]:
    """Every rule of a sheet as (selectors, declarations), comments stripped."""
    css = re.sub(r"/\*.*?\*/", "", stylesheet.read_text(encoding="utf-8"), flags=re.S)
    rules = []
    for selector_list, body in RULE.findall(css):
        # The first rule inside a media block carries the block's preamble in front of its selector.
        selectors = _split_selectors(re.sub(r"@media[^{]*\{", "", selector_list))
        declarations = dict(part.strip().split(":", 1) for part in body.split(";") if ":" in part)
        rules.append((selectors, {name: value.strip() for name, value in declarations.items()}))
    return rules


def rules_matching(stylesheet: Path, selector_part: str) -> list[tuple[str, dict[str, str]]]:
    """(selector, declarations) of every rule with `selector_part` among its selectors."""
    return [(selector, declarations) for selectors, declarations in rules_of(stylesheet) for selector in selectors if selector_part in selector]


def test_tab_links_lose_the_offsets_of_the_legacy_mobile_sheet():
    """Under 768px the legacy sheet moves every .nav-tabs .nav-link to -9999px.

    A subtab link keeps `position: relative` (its underline), so without the
    reset its bar renders empty on a phone.
    """
    legacy = rules_matching(LEGACY_MOBILE_SHEET, ".nav-tabs .nav-link")
    assert any(d.get("left", "").startswith("-9999px") for _, d in legacy), "the legacy sheet changed: re-check that tab links still need the reset"

    reset = [(s, d) for s, d in rules_matching(FINAL_SHEET, ".nav-tabs .nav-link") if d.get("left") == "auto !important" and d.get("top") == "auto !important"]
    assert reset, "no rule of the final sheet brings .nav-tabs .nav-link back to left/top: auto"
    assert any(":hover" not in s and ":focus" not in s for s, _ in reset), "the reset only applies on hover or focus"


def _specificity(selector: str) -> tuple[int, int, int]:
    """(ids, classes and pseudo-classes, types) of a selector, as a browser counts it."""
    types = re.findall(r"(?:^|[ >+~])([a-zA-Z][\w-]*)", selector)
    return selector.count("#"), len(CLASS_LEVEL.findall(selector)), len(types)


def test_the_shine_of_a_tab_under_the_pointer_stays_inside_the_bar():
    """style.css sweeps a shine across a tab: a ::before placed against its containing block and as wide as it.

    A tab link is static (the reset above), so the block was the bar itself where the bar is sticky (from 1200 px, and on a phone) and the page in between: there the pointer over any tab made the page twice as wide, with a horizontal scrollbar and a jump. The link as the block is what the rule meant: a shine one tab wide, which the bar clips.
    """
    shine = [(s, d) for s, d in rules_matching(LEGACY_SHEET, ".nav-link::before") if d.get("position") == "absolute !important" and d.get("width") == "100% !important"]
    assert shine and any(d.get("left") == "-100% !important" for _, d in shine), "the legacy shine is gone: drop the rule and this test"
    assert any(d.get("left") == "100% !important" for _, d in rules_matching(LEGACY_SHEET, ".nav-link:hover::before")), "the legacy shine no longer moves: drop the rule and this test"

    block = [(s, d) for s, d in rules_matching(FINAL_SHEET, ".nav-link") if d.get("position") == "relative !important"]
    assert {"html body .nav-tabs .nav-item .nav-link", "html body #dashboard-tabs .nav-item .nav-link"} <= {s for s, _ in block}, "no rule of the final sheet makes a tab link the block of its shine"

    # Outranked by the reset above, it would be static again.
    static = [s for s, d in rules_matching(FINAL_SHEET, ".nav-link") if d.get("position") == "static !important"]
    assert static, "the reset that makes tab links static is gone: re-check that the shine still needs its own rule"
    for selector in (s for s in static if s.endswith(".nav-link")):
        assert max(_specificity(s) for s, _ in block) > _specificity(selector), f"a tab link is made relative by nothing more specific than {selector}"


def test_primary_buttons_outrank_the_blanket_background():
    """The blanket rule paints every background dark with the chain's specificity.

    A rule that gives .btn-primary its light accent has to carry the same
    chain, or the dark text of the button is left on a dark background.
    """
    blanket = [(s, d) for s, d in rules_matching(FINAL_SHEET, "html body") if "background-color" in d and BLANKET_CHAIN in s]
    assert blanket, "the blanket background rule moved: re-check what the buttons have to outrank"

    keepers = [
        (s, d) for s, d in rules_matching(FINAL_SHEET, ".btn-primary") if BLANKET_CHAIN in s and "color" in d and ("background" in d or "background-color" in d) and ":hover" not in s and ":focus" not in s
    ]
    assert keepers, "no rule gives .btn-primary a background and a text color with the blanket chain on its selector"

    html, body = len(re.findall(r"(?<![\w-])html(?![\w-])", keepers[0][0])), len(re.findall(r"(?<![\w-])body(?![\w-])", keepers[0][0]))
    assert html and body, "the rule does not start with `html body`: it is less specific than the blanket rule"


def test_main_bar_wraps_instead_of_scrolling():
    """The tablist rule forces one non-wrapping, scrollable line.

    The main bar holds 18 tabs: on one line it scrolled and hid eight of them at 1280 px (T-169). The override has to carry both the id and the class: with one of them it is less specific than `#dashboard-tabs` in the tablist rule.
    """
    wrapping = [(s, d) for s, d in rules_matching(FINAL_SHEET, "#dashboard-tabs.desktop-nav-tabs") if d.get("flex-wrap") == "wrap !important" and d.get("overflow-x") == "hidden !important"]

    assert wrapping, "no rule makes the main bar wrap instead of scrolling"
    assert all(":hover" not in s and ":focus" not in s for s, _ in wrapping)
    one_line = [(s, d) for s, d in rules_matching(FINAL_SHEET, "#dashboard-tabs.desktop-nav-tabs") if d.get("flex-wrap") == "nowrap !important"]
    assert one_line, "the rule for a phone (one scrollable row) is gone"  # it comes later in the sheet, so it wins there


def test_subtab_bars_wrap_instead_of_scrolling():
    """The tablist rule forces one non-wrapping, scrollable line.

    News holds 12 subtabs, the garden 14 and the days of Cine 31: on one line each bar scrolled, and what did not fit was not there for the
    eye (T-206). The override has to outrank `[role="tablist"]`, `.nav-tabs` and `#dashboard-tabs` of the tablist rule, which is why it carries
    the class, the role and the id it leaves out; and it comes later in the sheet, so the rule for a phone wins there.
    """
    subtab = '.nav-tabs[role="tablist"]:not(#dashboard-tabs)'
    wrapping = [(s, d) for s, d in rules_matching(FINAL_SHEET, subtab) if d.get("flex-wrap") == "wrap !important" and d.get("overflow-x") == "hidden !important"]

    assert wrapping, "no rule makes the bars of subtabs wrap instead of scrolling"
    one_line = [(s, d) for s, d in rules_matching(FINAL_SHEET, subtab) if d.get("flex-wrap") == "nowrap !important"]
    assert one_line and one_line[0][1].get("scrollbar-width") == "none !important", "the rule for a phone (one scrollable row, no scrollbar) is gone"
    assert any(s.startswith(subtab) and s.endswith("::-webkit-scrollbar") and d.get("display") == "none" for s, d in rules_matching(FINAL_SHEET, subtab)), "Chromium needs the pseudo-element gone too"

    tablist = next(d for selectors, d in rules_of(FINAL_SHEET) if ".nav-tabs" in selectors)
    assert tablist["scrollbar-color"].startswith("var(--wt-accent)"), "a bar that still scrolls, the main one from a tablet to 1199 px, shows a thumb one can read"


def test_checkboxes_and_radios_keep_their_mark():
    """The input rule paints every input one flat colour with one corner radius.

    A checkbox and a radio are not text fields: Bootstrap draws their mark as a background image and rounds a radio, and
    the bare `input` selector erased both, so "Mostrar retiradas" looked unchecked while it listed the retired credentials.
    """
    bare_input = re.compile(r"input(?::focus)?")  # the whole selector: `.Select-input > input` is a text field and stays painted
    painting = [(s, d) for s, d in rules_matching(FINAL_SHEET, "input") if bare_input.fullmatch(s) and {"background", "background-color", "border-radius", "border-color"} & set(d)]

    assert not painting, painting


def test_plotly_layers_do_not_cover_the_plot():
    """The legacy sheet paints every Plotly layer svg with a background.

    A graph stacks three of them (the plot, the labels and the legend, the hover layer), so the two upper ones covered the plot and every graph of the dashboard was an empty rectangle.
    The reset has to outrank the legacy rule and the blanket rule of this sheet, the more specific of the two.
    """
    legacy = [(s, d) for s, d in rules_matching(LEGACY_SHEET, ".main-svg") if {"background", "background-color"} & set(d)]
    assert legacy, "the legacy rule is gone: drop the reset and this test"

    reset = [(s, d) for s, d in rules_matching(FINAL_SHEET, ".main-svg") if d.get("background-color") == "transparent !important"]
    assert reset, "no rule of the final sheet makes the Plotly layer svgs transparent"
    for selector, _ in reset:
        assert len(CLASS_LEVEL.findall(selector)) > len(CLASS_LEVEL.findall(BLANKET_CHAIN)), selector


def test_cell_content_does_not_paint_over_its_row():
    """The blanket rule of style.css paints every element the page colour, the content of a cell included.

    The `.table td` rule above is made transparent, but it is four classes short of the blanket one. So in a striped
    table the wrappers that title_cell and text_cell put in a cell, and the links, covered the stripe and the hover of
    their row: a dark block inside a lighter frame, read as a box behind the title.
    """
    legacy = [(s, d) for s, d in rules_matching(LEGACY_SHEET, BLANKET_CHAIN) if "background-color" in d]
    assert legacy, "the blanket rule of the legacy sheet is gone: drop the reset and this test"

    reset = [(s, d) for s, d in rules_matching(FINAL_SHEET, ".table td") if d.get("background-color") == "transparent !important" and ":hover" not in s and ":focus" not in s]
    assert reset, "no rule of the final sheet makes the content of a cell transparent"
    for selector, _ in reset:
        assert len(CLASS_LEVEL.findall(selector)) > len(CLASS_LEVEL.findall(BLANKET_CHAIN)), selector
        assert all(re.search(rf"(?<![\w-]){part}(?![\w-])", selector) for part in ("div", "span", "a")), "the wrappers of title_cell and text_cell, and the links, are not all covered"
        assert '[class*="bg-"]' in selector and ".btn" in selector, "an element with a background of its own has to keep it"


def test_a_link_in_a_cell_stays_readable_under_the_pointer():
    """`.table td a:hover` of style.css turns the text of a link dark, for a purple pill.

    The blanket rule paints that pill over, so a link of any table vanished on hover: dark text on the dark page
    colour. The hover rule of the final sheet has to outrank the legacy one.
    """
    legacy = [(s, d) for s, d in rules_matching(LEGACY_SHEET, ".table td a") if ":hover" in s and "color" in d]
    assert legacy, "the hover rule of the legacy sheet is gone: drop the reset and this test"

    links = rules_matching(FINAL_SHEET, ".table td a")
    hover = [(s, d) for s, d in links if ":hover" in s]
    assert hover, "no hover rule of the final sheet covers a link in a cell"
    assert any(":focus" in s for s, _ in links), "the keyboard focus gets no rule of its own"
    for selector, declarations in hover:
        assert declarations.get("color") == "#ddd6fe !important" and declarations.get("text-decoration") == "underline !important", (selector, declarations)
        assert len(CLASS_LEVEL.findall(selector)) > max(len(CLASS_LEVEL.findall(s)) for s, _ in legacy), selector


def test_an_outline_button_shows_its_fill_under_the_pointer():
    """`.btn-outline-primary:hover` of style.css turns the text of the button dark, for a purple fill.

    The blanket rule paints that fill over, so the button read as empty under the pointer: every start time of the
    Cine tab, and the buttons of Valencia Events and of Shortcuts. The fill has to come back from a rule more
    specific than the blanket one; the dark text of the legacy rule is readable on it.
    """
    legacy = [(s, d) for s, d in rules_matching(LEGACY_SHEET, ".btn-outline-primary") if ":hover" in s]
    assert legacy and all(d.get("color") == "#1E1E2E !important" for _, d in legacy), "the legacy sheet changed: re-check what an outline-primary button needs on hover"

    filled = [(s, d) for s, d in rules_matching(FINAL_SHEET, ".btn-outline-primary") if ":hover" in s and d.get("background-color") not in (None, "transparent !important")]
    assert filled, "no rule of the final sheet fills an outline-primary button on hover"
    assert any(":focus" in s for s, _ in rules_matching(FINAL_SHEET, ".btn-outline-primary")), "the keyboard focus gets no rule of its own"
    for selector, _ in filled:
        assert len(CLASS_LEVEL.findall(selector)) > len(CLASS_LEVEL.findall(BLANKET_CHAIN)), selector


# --- What the scripts insert ---


def test_the_new_pills_keep_their_fill():
    """The "NUEVO" pills (Knowledge Garden, Valencia Events, Videos) are inserted by a script, with their look as an inline style.

    `*` and the blanket rule of style.css paint every element the page colour, `*` the text `#CDD6F4` too, and so does
    the rule above that makes the content of a cell transparent. Each one is `!important`, and each one outranks a plain
    inline style: the pill read as bare small text. An inline `!important` is the one declaration none of them outranks.
    """
    legacy = [(s, d) for s, d in rules_matching(LEGACY_SHEET, "*") if {"background-color", "color"} <= set(d)]
    assert legacy, "the legacy rule is gone: drop the !important and this test"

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


def test_an_active_video_filter_is_filled_over_the_blanket_rules():
    """The seen / watch-later toggles of the Videos tab are outline buttons. The blanket rule of style.css paints their background the page colour, over the fill of `.btn-outline-secondary`: on or off, the same button (T-220).

    `video_state.js` marks the one that is on with the class `wt-video-active` and the state `aria-pressed="true"`, and `videos.css` fills it. That sheet loads before both of the others, so its rule wins by specificity alone, with `!important` against `!important`.
    """
    blanket = _painted(LEGACY_SHEET, BLANKET_CHAIN) + _painted(FINAL_SHEET, ".btn-outline-secondary")
    assert blanket, "the rules that flatten an outline button are gone: re-check that the active one still needs its own fill"

    filled = [(s, d) for s, d in rules_matching(VIDEOS_SHEET, ".wt-video-toggle") if ("wt-video-active" in s or 'aria-pressed="true"' in s) and ":hover" not in s and ":focus" not in s]
    assert filled, "no rule of videos.css fills the toggle that is on"
    for selector, declarations in filled:
        painted = [value for name, value in declarations.items() if name.startswith("background") or name == "color"]
        assert painted and all(value.endswith("!important") for value in painted), (selector, declarations)
        assert any(name.startswith("background") for name in declarations) and "color" in declarations, (selector, declarations)
        assert all(_specificity(selector) > _specificity(s) for s, _ in blanket), selector

    hover = [(s, d) for s, d in rules_matching(VIDEOS_SHEET, ".wt-video-toggle") if ":hover" in s and ("wt-video-active" in s or 'aria-pressed="true"' in s)]
    for selector, declarations in hover:
        assert declarations.get("background-color", declarations.get("background", "")).endswith("!important"), (selector, declarations)
        assert all(_specificity(selector) > _specificity(s) for s, _ in blanket), selector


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


def test_the_empty_page_notice_outranks_the_blanket_background():
    """The notice that explains an empty page is a plain div the script inserts: without a rule of its own, the blanket background makes it a page-coloured block with no edge."""
    blanket = _painted(LEGACY_SHEET, BLANKET_CHAIN)
    assert blanket, "the blanket rule of the legacy sheet is gone: drop this test"
    notice = [(s, d) for s, d in rules_matching(VIDEOS_SHEET, "#wt-video-empty-notice") if ":hover" not in s and "border" in d and {"background", "background-color"} & set(d)]
    assert notice, "no rule of videos.css frames the notice"
    for selector, _ in notice:
        assert all(_specificity(selector) > _specificity(s) for s, _ in blanket), selector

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
    assert not list((Path(get_project_root()) / "Tests").glob("**/test_tab_preferences_manager.py"))


def test_a_score_cell_keeps_its_colour():
    """Both sheets paint every cell one text colour with !important: `.table td` of style.css and of the final sheet.

    The BridgeBench table of Benchmarks says where a score sits in its column by the colour of its text, through a class on the cell
    (`_score_cell` of benchmarks_tab). An inline colour never showed against those rules, so the table was one flat colour for as long as
    the tab has existed. The rule of each class has to outrank both, or it is flat again.
    """
    flat = [_specificity(selector) for sheet in (LEGACY_SHEET, FINAL_SHEET) for selectors, declarations in rules_of(sheet) for selector in selectors if selector == ".table td" and "color" in declarations]
    assert flat, "the rules that paint a cell one colour moved: re-check what a score cell has to outrank"

    for bucket in ("top", "high", "mid", "low"):
        rule = [(s, d) for s, d in rules_matching(FINAL_SHEET, f".table td.wt-score-{bucket}") if "color" in d]
        assert rule, f"no rule of the final sheet colours a .wt-score-{bucket} cell"
        assert all(":hover" not in s and ":focus" not in s and _specificity(s) > max(flat) for s, _ in rule), f"a .wt-score-{bucket} cell is coloured by nothing more specific than .table td"
