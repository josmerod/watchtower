"""The maintenance script ``scripts/prune_price_history.py`` (T-387): it prunes the false lows of a price-watch
history and nothing else.

Before PR #119 the chollometro adapter read every ``data-vue3`` record of the search page, not only those inside
``<article>`` results: on a search without results the page carried the widget «Los chollos más votados de hoy» —
the hottest deals of the whole site — and the prices of unrelated products were appended to the history of the
searched product as impossible lows. The script judges every point of a platform against the median of the other
points of the same platform in the same file: a point below ``--fraction`` (0.25) of that median is a false low.

The tests run the script's ``main()`` against synthetic histories and the real ``read_history`` of the reader.
"""

import importlib.util
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

from src.etl.price_watch.history import read_history

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "prune_price_history.py"


@pytest.fixture(scope="module")
def script() -> ModuleType:
    """The script imported by path: ``scripts/`` is not a package."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    spec = importlib.util.spec_from_file_location("prune_price_history", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_history(path: Path, prices: list[float], platform: str = "chollometro") -> Path:
    """A synthetic history: one line a price, a day each, the way ``append_reading`` writes them."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"date": f"2026-12-{day:02d}", "platform": platform, "price": price, "currency": "EUR"}) for day, price in enumerate(prices, start=1)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return path


def lines_of(path: Path) -> list[str]:
    """The non-blank lines of ``path``."""
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def prices_of(path: Path) -> list[float]:
    """The prices of a history file, in order."""
    return [float(row["price"]) for row in read_history(path)]


@pytest.fixture()
def history(tmp_path: Path) -> Iterator[Path]:
    """One synthetic history file the tests rewrite."""
    path = tmp_path / "data" / "price_watch" / "history" / "auriculares-xm5.json"
    yield path


def test_false_low_is_pruned(script: ModuleType, history: Path):
    """(a) A price of another product — the widget's cheap accessory against the product's own prices — goes."""
    write_history(history, [129.0, 131.5, 4.99, 127.0])
    assert script.main([str(history), "--apply"]) == 0
    assert 4.99 not in prices_of(history)
    assert prices_of(history) == [129.0, 131.5, 127.0]


def test_false_low_is_pruned_only_on_its_platform(script: ModuleType, history: Path):
    """(a) The rule judges a platform against its own points alone: another platform's series is untouched."""
    write_history(history, [129.0, 4.99, 127.0])
    amazon = write_history(history.with_name("auriculares-xm5-amazon.json"), [199.0, 60.0, 205.0], platform="amazon")
    assert script.main([str(history), str(amazon), "--apply"]) == 0
    assert prices_of(history) == [129.0, 127.0]
    assert prices_of(amazon) == [199.0, 60.0, 205.0]  # amazon's own 60 low (a 30% dip) is judged against amazon alone


def test_legitimate_low_stays(script: ModuleType, history: Path):
    """(b) A real discount — half the usual price, what the watch exists to catch — stays."""
    write_history(history, [100.0, 98.0, 55.0, 99.0, 102.0])
    assert script.main([str(history), "--apply"]) == 0
    assert prices_of(history) == [100.0, 98.0, 55.0, 99.0, 102.0]


def test_single_point_platform_cannot_be_judged(script: ModuleType, history: Path):
    """A platform read once has no others to be judged against: its point stays whatever it says."""
    write_history(history, [1.99])
    assert script.main([str(history), "--apply"]) == 0
    assert prices_of(history) == [1.99]


def test_dry_run_writes_nothing(script: ModuleType, history: Path):
    """(c) Without ``--apply`` the counts are printed and the file keeps its exact bytes."""
    write_history(history, [129.0, 131.5, 4.99, 127.0])
    before = history.read_bytes()
    assert script.main([str(history)]) == 0
    assert history.read_bytes() == before
    assert prices_of(history) == [129.0, 131.5, 4.99, 127.0]


def test_apply_rewrites_whole_and_the_reader_reads_it(script: ModuleType, history: Path):
    """(d) ``--apply`` replaces the file whole: the false low is gone and ``read_history`` reads the rest."""
    write_history(history, [129.0, 131.5, 4.99, 127.0])
    assert script.main([str(history), "--apply"]) == 0
    readings = read_history(history)  # an unreadable-whole file would raise here
    assert [row["price"] for row in readings] == [129.0, 131.5, 127.0]


def test_apply_keeps_the_surviving_lines_verbatim(script: ModuleType, history: Path):
    """The script only removes: the survivors keep their exact bytes, in their original order."""
    write_history(history, [129.0, 131.5, 4.99, 127.0])
    original = lines_of(history)
    assert script.main([str(history), "--apply"]) == 0
    assert lines_of(history) == [original[0], original[1], original[3]]


def test_damaged_line_survives(script: ModuleType, history: Path):
    """A damaged line is not a point: the script neither judges it nor drops it."""
    write_history(history, [129.0, 4.99, 127.0])
    with history.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write('{"date": "2026-12-04", "platform": "chollo\n')
    damaged = lines_of(history)[-1]
    assert script.main([str(history), "--apply"]) == 0
    assert lines_of(history)[-1] == damaged


def test_apply_without_something_to_prune_rewrites_nothing(script: ModuleType, history: Path):
    """``--apply`` on a clean history leaves the bytes alone."""
    write_history(history, [100.0, 98.0, 55.0])
    before = history.read_bytes()
    assert script.main([str(history), "--apply"]) == 0
    assert history.read_bytes() == before


def test_the_rule_never_prunes_everything(script: ModuleType):
    """(e) The floor: whatever the series, the highest price of a platform survives, so a non-empty file
    never prunes to empty and a platform never loses its last point."""
    series = [
        [4.99],
        [4.99, 5.99],
        [1.0, 2.0, 300.0, 300.0],
        [4.99, 5.99, 6.49, 300.0],
        [10.0, 10.0, 10.0],
        [5.0, 400.0, 1.0, 900.0, 2.0],
    ]
    for prices in series:
        for fraction in (0.25, 0.1, 0.5, 0.9):
            mask = script.keep_mask(prices, fraction)
            assert any(mask), f"{prices} at fraction {fraction}: every point pruned"
            assert mask[prices.index(max(prices))], f"{prices} at fraction {fraction}: the maximum did not survive"


def test_the_file_floor_is_asserted(script: ModuleType, history: Path, monkeypatch: pytest.MonkeyPatch):
    """A prune that would empty a non-empty file is refused before anything is written."""
    write_history(history, [129.0, 4.99, 127.0])
    before = history.read_bytes()
    monkeypatch.setattr(script, "keep_mask", lambda prices, fraction: [False] * len(prices))
    with pytest.raises(SystemExit, match="never prunes"):
        script.main([str(history), "--apply"])
    assert history.read_bytes() == before


def test_counts_are_printed_per_product(script: ModuleType, history: Path, capsys: pytest.CaptureFixture[str]):
    """The run names the product (the file stem) and how many points of it go, platform by platform."""
    write_history(history, [129.0, 131.5, 4.99, 127.0])
    script.main([str(history)])
    out = capsys.readouterr().out
    assert "auriculares-xm5" in out
    assert "chollometro" in out
    assert "1 of 4" in out  # one point pruned of the four the platform read


def test_fraction_out_of_range_is_refused(script: ModuleType, history: Path):
    """A fraction of 1 or more would prune half of every series; 0 or less would prune nothing by accident."""
    write_history(history, [100.0, 4.0])
    for fraction in ("0", "1", "1.5", "-0.5"):
        with pytest.raises(SystemExit) as exit_code:
            script.main([str(history), "--apply", "--fraction", fraction])
        assert exit_code.value.code == 2
    assert prices_of(history) == [100.0, 4.0]


def test_missing_file_is_an_error(script: ModuleType, tmp_path: Path):
    """A path that is not a file ends the run before any pruning."""
    with pytest.raises(SystemExit) as exit_code:
        script.main([str(tmp_path / "nope.json")])
    assert exit_code.value.code == 2
