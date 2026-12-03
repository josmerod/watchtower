"""The `!important` flags of the dashboard's sheets stay where the audit left them.

T-253 took the blanket rules out of the sheets and left 983 flags behind. T-331 audits them one by one in the browser:
every rendered element's computed values over the longhands each flagged rule declares, in every tab, subtab and open
menu at 1366 and 390 px, in the command palette, with hover, focus and active forced, and an element built for every
rule that no view rendered; then each flag taken off alone, through the CSSOM, and the inventory read again.

A flag goes when taking it off changed no computed value and no rival would beat its declaration without it in any
state — or every rival that would is another flagged rule of ours that goes too. Two of ours that carry a flag only
to beat each other go together.

This first pass covered the 223 flags of `css/mobile_responsive.css`, `css/valencia_events.css`, `css/videos.css`
and `css/icons.css`. 68 went: 63 alone, the four `margin-left` / `margin-right` of `.row` as two pairs, and
`loading: lazy !important`, a declaration no browser reads. 155 stay in those sheets: 23 that a rival would beat on
a rendered element, 34 that it would beat only in a forced state, 5 on an element a library builds at run time, 91
whose rule reached no element of any view and 2 that could not be measured. The two sheets at the root of the
assets, `style.css` and `zz_visual_refresh.css`, hold the other 760; they are the next pass.

The proof, in the same page: the three sheets swapped through the CSSOM for their old text and back, three readings
per view — 123 views, 49,954 elements and 209,007 forced-state signatures at 390 px, and the same 123 views with
49,624 elements and 207,141 signatures at 1366 px — and no element changed, appeared or disappeared.

These tests pin the count of every sheet: a new flag fails until the audit shows it does something, a sheet that
loses flags updates its line, and a new sheet fails the moment it ships one.
"""

import re
from pathlib import Path

from src.utils.file_system import get_project_root

ASSETS = Path(get_project_root()) / "src" / "web" / "dashboard" / "assets"

# What T-331 left on 2026-12-03, comments not counted.
AUDITED_COUNTS = {
    "css/icons.css": 1,
    "css/mobile_responsive.css": 116,
    "css/shortcuts.css": 0,
    "css/valencia_events.css": 28,
    "css/videos.css": 10,
    "style.css": 490,
    "zz_visual_refresh.css": 270,
}


def flags_of(stylesheet: Path) -> int:
    """The `!important` of a sheet outside its comments."""
    return re.sub(r"/\*.*?\*/", "", stylesheet.read_text(encoding="utf-8"), flags=re.S).count("!important")


def test_each_sheet_keeps_its_audited_count():
    counts = {name: flags_of(ASSETS / name) for name in AUDITED_COUNTS}
    assert counts == AUDITED_COUNTS, f"the flags of a sheet moved: {counts}. A new one needs the audit of T-331 behind it; one removed updates its line here"


def test_every_sheet_has_a_line():
    sheets = sorted(path.relative_to(ASSETS).as_posix() for path in ASSETS.rglob("*.css"))
    assert sheets == sorted(AUDITED_COUNTS), f"the sheets and the list disagree: {sorted(set(sheets) ^ set(AUDITED_COUNTS))}"
