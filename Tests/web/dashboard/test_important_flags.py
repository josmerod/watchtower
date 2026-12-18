"""The `!important` flags of the dashboard's sheets stay where the audit left them.

T-253 took the blanket rules out of the sheets and left 983 flags behind, comments not counted. T-331 audits them all
at once in the browser: every rendered element's computed values over the longhands each flagged rule declares, in
every tab, subtab and open menu at six widths — 390, 520, 600, 900, 1100 and 1366 px, each in a different one of the
nine intervals the sheets' media queries cut 320 to 1400 px into at integer widths (576, 768 and 992 px, the other
three, were not audited) — in the command palette, with hover, focus and active forced, and an element built for every
rule that no view renders; then each flag taken off alone, through the CSSOM and by name, and the inventory read again.

A flag goes when taking it off changed no computed value and no rival would beat its declaration without it in any
state — or every rival that would is another flagged rule of ours that goes too. Two of ours that carry a flag only to
beat each other go together. A rival seen taking over on a rendered element is never argued away, and neither is a
state that only exists once a script has stamped a class (a tab bar scrolled to its end carries `wt-more-left` alone).

A flag also goes only when a pass over the rendered page matched its rule. The element the audit builds for a rule
that no view renders carries the classes of its selector and none of the others the real one has, so a flagged rival
that matches through one of them is never compared: an earlier candidate lost that way the colours of the filter toggle
of Videos in its on state (Bootstrap's `btn-outline-secondary` paints it through the final sheet). A rule stays
unrendered when its element exists only in a state no view shows.

What renders is decided by the data, and a rival can live where no stylesheet holds it: the first audit read a copy of
the data from August and September, some tabs showed a fraction of what they show with current data, and on one of them
the missing rows were the whole point — a tab's code sets a style attribute on the elements only data brings in (the
headers of the tables of 4chan carry their `letter-spacing` inline), and a flag that outranks it looks unused until a
row is there. So the audit ran twice, on a dashboard fed by that copy and on one fed by a copy of production's data of
the same day (24 rendered passes and 2 synthetic ones, 2,116 views, 1,054,734 elements), and a flag goes only when
neither dashboard needs it. A rule that no element of either renders stays (165).

317 went: 256 alone, 60 with another flag that goes (30 sets of one to six), and `loading: lazy !important`, a
declaration no browser reads. 666 stay: the 165 above, 145 whose rule reached no element of any view at any width, 158
that a rival would beat only in a forced state, 163 that it would beat on a rendered element, 29 on an element a
library builds at run time, 4 that could not be measured and 2 whose change no declaration explains. The two audits
moved 19 flags from one reason to another and lost none.

The proof, in the same page: the sheets swapped through the CSSOM for their old text and back, three readings per view
— without, with, without — every tab bar read again scrolled to its end, on both dashboards, and no element changed,
appeared or disappeared at any of the six widths.

The proof reads a forced state with care. Hover, focus and active are forced through Chromium's debugging protocol, and
Chromium does not recompute a forced element until something reads it: a reading taken right after the forcing returned
the look of the state before. The first eight runs read their hover as rest and their active as hover, and their states
passes proved nothing. The reading now settles its subject first — a flush read of the body and of the element, the
transitions finished, the other animations paused at one point of their run — and the eight were run again. Checked on
the real page with both controls: 0 changed with nothing injected, 100 with a rule injected.

Of the 666, 224 belonged to rules whose selectors name a class that no code builds (T-351, the same day): 25 names,
written as a whole word in no module, script or template of the dashboard, built by none of its f-strings and by no
library that makes part of the page — Bootstrap's variants come from component props and stay. They filled 57 rules,
6 branches of a selector list that keeps live ones, 5 `@media` blocks that held nothing else and 2 section banners no
rule was left under: `style.css` 308 → 180, `mobile_responsive.css` 125 → 30, `zz_visual_refresh.css` 184 → 183. No
rendered element ever met them (the 24 passes over the rendered page matched 0), and the page confirmed it: in every
view the proof walks, at the six widths on both dashboards, `querySelectorAll` of each of the 56 complex selectors
returned 0, and a reading of every element — the computed value of each of the 84 longhands the removed rules declare,
and its box — was the same with these sheets as with the 666: 2,063 views, 3,016,138 element readings per sheet, 0
changed. 442 stay: 61 whose rule no pass over the rendered page matched, 62 that reach no element at any width, 127
that a rival would beat in a forced state, 157 that it would beat on a rendered element, 29 on an element a library
builds at run time, 4 that could not be measured and 2 whose change no declaration explains.

Of the 442, 74 went the day after (T-354), every one a flag whose rule no pass over the rendered page had ever
matched. 37 belong to rules that no page can match: the pagination of Bootstrap, six `#…-data-display`,
`.table caption`, an `.alert` without an `alert-*` class and `.bg-white` / `.bg-light` — no module, script or
template of the dashboard builds them (141 calls of `dbc.Alert`, none without `color`; `dbc.Table` has no caption).
37 style elements that only exist in a state no view shows by itself, and were measured there: the system-status
strip opened (29), the calendar, the chips of «Para ti», the legend and the popup of the map of Valencia Events (6),
and a table inside a card (2), which only the portfolio of Markets holds. The two flags of the Videos toggles in
their on state were measured in use and stay: without them Bootstrap's `btn-outline-secondary` paints the active
button. `style.css` 180 → 141, `zz_visual_refresh.css` 183 → 154, `valencia_events.css` 36 → 30. 368 stay: 57 that
reach no element at any width, 121 that a rival would beat in a forced state, 153 that it would beat on a rendered
element, 29 on an element a library builds at run time, 4 that could not be measured, 2 whose change no declaration
explains and those 2 of Videos.

Seven went with T-521, the loading state of a zone: the three rules of `style.css` that painted a zone while a
callback rewrote it — `div[data-dash-is-loading]`, `.dash-loading` — answered a mark that only a `dcc.Loading` sets, and
the dashboard had none. They went with the rules; the spinner that task draws in `zz_visual_refresh.css` carries no
flag. `style.css` 141 → 134, 361 stay.

These tests pin, in `audited_flags.txt` next to this module, the count of every sheet and each declaration that carries a flag: a new flag fails until the audit shows it does nothing and its line is added, a flag removed drops its line, and a new sheet fails the moment it ships one.
"""

from collections import Counter
from pathlib import Path

from Tests.web.dashboard.sheet_rules import flagged_declarations, flags_of

ASSETS = Path(__file__).resolve().parents[3] / "src" / "web" / "dashboard" / "assets"
PINS = Path(__file__).with_name("audited_flags.txt")


def _pinned() -> tuple[dict[str, int], dict[str, list[str]]]:
    """What the pin file lists: the count of each sheet and the declarations that carry its flags."""
    counts: dict[str, int] = {}
    declarations: dict[str, list[str]] = {}
    for line in PINS.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        sheet, _, rest = line.partition(" ")
        if rest.strip().isdigit():
            counts[sheet] = int(rest)
        else:
            declarations.setdefault(sheet, []).append(rest)
    assert set(declarations) <= set(counts), f"{PINS.name} names a sheet that has no line of its own: {sorted(set(declarations) - set(counts))}"
    return counts, declarations


def test_each_sheet_keeps_its_audited_flags():
    counts, audited = _pinned()
    found = {name: flags_of((ASSETS / name).read_text(encoding="utf-8")) for name in counts}
    assert found == counts, f"the number of flags of a sheet moved: {found} against {counts}. A new one needs the audit of T-331 behind it; one removed drops its line in {PINS.name}"
    for name in counts:
        here = flagged_declarations(ASSETS / name)
        assert len(here) == found[name], f"{name}: the reader sees {len(here)} flagged declarations where the sheet carries {found[name]} flags: something in it it does not read"
        new = list((Counter(here) - Counter(audited.get(name, []))).elements())
        gone = list((Counter(audited.get(name, [])) - Counter(here)).elements())
        assert not new and not gone, f"{name}: the flags are not the ones the audit left. New: {new}. Gone: {gone}. A new one needs the audit of T-331 behind it; one removed drops its line in {PINS.name}"


def test_every_sheet_has_a_line():
    sheets = sorted(path.relative_to(ASSETS).as_posix() for path in ASSETS.rglob("*") if path.is_file() and path.name.endswith("css"))
    counts, _ = _pinned()
    assert sheets == sorted(counts), f"the sheets and the pin file disagree: {sorted(set(sheets) ^ set(counts))}"
