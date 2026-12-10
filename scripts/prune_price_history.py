#!/usr/bin/env python3
"""Prune the false lows of a price-watch history (T-387).

Before PR #119 the chollometro adapter read every ``data-vue3`` record of the search page, not only those inside
``<article>`` results: on a search without results the page carried the widget «Los chollos más votados de hoy» —
the hottest deals of the whole site — and the prices of unrelated products passed for offers of the searched
product, landing in its history as impossible lows.

The rule judges every point against the other points of the same platform in the same file: a point is a false
low when its price sits below ``--fraction`` (default 0.25) of the median of those others. The median of the
others is robust to the false lows themselves; a quarter of the typical price is below any real discount of the
product (a deal moves the product's own price, the widget recorded another one's); and a platform read once has
no others to be judged against, so its point stays. The highest price of a platform always survives — the median
of the others cannot exceed it — so the rule can never empty a platform nor the file; the script asserts that
floor before writing and refuses to run otherwise.

The script only removes: the surviving lines are written back byte for byte, in their original order, one JSON
record a line, whole (a temporary file replaces the previous one). Damaged lines are not points: they stay.

Usage:
    uv run python scripts/prune_price_history.py data/price_watch/history/<product id>.json       # dry run, the default
    uv run python scripts/prune_price_history.py data/price_watch/history/<product id>.json --apply
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.etl.price_watch.history import REQUIRED
from src.utils.file_system import replace_file

FRACTION = 0.25  # a false low sits below a quarter of the median price of its platform


def valid_reading(reading: Any) -> bool:
    """The line the history reader accepts: a JSON object with a date, a platform and a numeric price (``read_history``)."""
    if not isinstance(reading, dict):
        return False
    if any(reading.get(key) is None for key in REQUIRED):
        return False
    return isinstance(reading["price"], (int, float)) and not isinstance(reading["price"], bool)


def read_lines(path: Path) -> list[tuple[str, Any]]:
    """The (raw line, parsed value) of every non-blank line of ``path``; a line that is not JSON parses as None."""
    lines: list[tuple[str, Any]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            lines.append((raw, json.loads(raw)))
        except ValueError:
            lines.append((raw, None))
    return lines


def keep_mask(prices: list[float], fraction: float) -> list[bool]:
    """Which points of one platform survive: not a false low against the median of the others.

    A point is a false low when its price sits below ``fraction`` of the median of the other points of the
    platform. A platform with a single point has no others to be judged against: the point stays. The floor of
    the rule: the highest price always survives, so at least one point is kept whatever the series says.
    """
    keep: list[bool] = []
    for index, price in enumerate(prices):
        others = prices[:index] + prices[index + 1 :]
        if not others:
            keep.append(True)  # a platform read once cannot be judged against others
            continue
        keep.append(price >= fraction * statistics.median(others))
    if prices and not any(keep):  # the floor: the highest price always survives
        keep[prices.index(max(prices))] = True
    return keep


def prune_file(path: Path, fraction: float, apply: bool) -> int:
    """Prune the false lows of one history file, writing only under ``apply``; how many points would go or went.

    The points are read with the reader's own validity rule, judged platform by platform, and the survivors are
    written back verbatim, in order, whole. A prune that would empty the file is refused before anything is written.
    """
    lines = read_lines(path)
    points = [(index, reading) for index, (_, reading) in enumerate(lines) if valid_reading(reading)]
    by_platform: dict[str, list[int]] = {}
    for index, reading in points:
        by_platform.setdefault(str(reading["platform"]), []).append(index)
    pruned: set[int] = set()
    for platform, indices in sorted(by_platform.items()):
        prices = [float(lines[index][1]["price"]) for index in indices]
        mask = keep_mask(prices, fraction)
        pruned.update(indices[i] for i, kept in enumerate(mask) if not kept)
        gone = len(indices) - sum(mask)
        if gone:
            print(f"{path.stem}: {platform}: pruned {gone} of {len(indices)}")
    survivors = [index for index, _ in points if index not in pruned]
    if points and not survivors:
        raise SystemExit(f"{path.name}: the rule would prune every point, and it never prunes that much; nothing written")
    if not pruned:
        print(f"{path.name}: nothing to prune ({len(points)} points)")
        return 0
    if not apply:
        print(f"{path.name}: dry run, {len(pruned)} points would go ({len(survivors)} would stay); nothing written")
        return len(pruned)
    kept_text = "".join(lines[index][0] + "\n" for index in range(len(lines)) if index not in pruned)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(kept_text, encoding="utf-8", newline="\n")
    replace_file(temporary, path)
    print(f"{path.name}: rewrote whole without {len(pruned)} false lows ({len(survivors)} points kept)")
    return len(pruned)


def main(argv: list[str] | None = None) -> int:
    """Prune the false lows of the history files named; only ``--apply`` writes, the default run reports alone."""
    parser = argparse.ArgumentParser(description="Prune the false lows of price-watch histories (T-387).")
    parser.add_argument("paths", nargs="+", type=Path, help="history files, data/price_watch/history/<product id>.json")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="report the false lows, write nothing (the default)")
    mode.add_argument("--apply", action="store_true", help="rewrite each file whole, without its false lows")
    parser.add_argument("--fraction", type=float, default=FRACTION, help="a false low sits below this fraction of the platform's median price (default %(default)s)")
    args = parser.parse_args(argv)
    if not 0 < args.fraction < 1:
        parser.error(f"--fraction must be strictly between 0 and 1, got {args.fraction}")
    pruned = 0
    for path in args.paths:
        if not path.is_file():
            parser.error(f"no such history file: {path}")
        pruned += prune_file(path, args.fraction, apply=args.apply)
    print(f"{len(args.paths)} file(s): {'pruned' if args.apply else 'would prune'} {pruned} point(s) in total")
    return 0


if __name__ == "__main__":
    sys.exit(main())
