"""The names of the months in Spanish, the language of the page, and their inverse.

The page speaks Spanish, and the locale of the process has no say in it: ``%b`` of ``strftime`` answers in that locale, and
the header of Digest said «Semana del 29 Nov … al 06 Dec …» inside a sentence in Spanish. Ten tabs of the dashboard had each
stopped that with a table of its own, all the same twelve (T-467), and two ETLs held the inverse of it to read the dates of
their sources, Cinema and the events of València (T-488). The names are written once here.

``MONTHS_ES`` holds the abbreviated names («6 dic 2026 04:30») and ``MONTHS_FULL_ES`` the full ones («miércoles 6 de
enero»), the number of the month to its name: the page reads them. ``MONTH_NUMBER_ES`` is the inverse of the abbreviated
names, to read a date that a Spanish source writes; the Valencian and the English forms stay with the ETL that reads them.

``Tests/web/dashboard/test_one_table_of_months.py`` fails on a copy of the names elsewhere under ``src``.
"""

from __future__ import annotations

MONTHS_ES: tuple[str, ...] = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
MONTHS_FULL_ES: tuple[str, ...] = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")
# The inverse of the abbreviated names: the name, its number.
MONTH_NUMBER_ES: dict[str, int] = {name: number for number, name in enumerate(MONTHS_ES, start=1)}
