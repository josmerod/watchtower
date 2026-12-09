#!/usr/bin/env python3
"""New Watchtower ETLs Runner.

This script runs the newly implemented ETLs from the brainstorm ideas:
2. Enhanced Free Games Intelligence - Never miss a free game
3. ADHD-Friendly Location Intelligence - Making the world neurodivergent-friendly
4. Model Leaderboard - Keyless AI model leaderboard (OpenRouter, models.dev, LMArena)

These can be integrated into the main Watchtower ETL scheduler.
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from src.utils.file_system import get_project_root
from src.utils.logging import get_logger

logger = get_logger("scripts.run_new_watchtower_etls")  # the path of this file: run by its path, ``__name__`` is ``__main__`` (T-497)


def run_enhanced_free_games():
    """Run the Enhanced Free Games ETL."""
    logger.info("🎮 Starting Enhanced Free Games Intelligence...")

    try:
        from src.etl.games.enhanced_free_games_etl import run_enhanced_free_games_etl

        metrics = run_enhanced_free_games_etl()

        logger.info(f"✅ Enhanced Free Games completed: {metrics.records_loaded} records, {metrics.success_rate:.1f}% success")
        return {
            "name": "enhanced_free_games",
            "status": "success",
            "records": metrics.records_loaded,
        }
    except Exception as e:
        logger.error(f"❌ Enhanced Free Games failed: {e}")
        return {"name": "enhanced_free_games", "status": "failed", "error": str(e)}


def run_adhd_locations():
    """Run the ADHD-Friendly Locations ETL."""
    logger.info("🧠 Starting ADHD-Friendly Location Intelligence...")

    try:
        from src.etl.neurodivergent.adhd_friendly_locations_etl import (
            run_adhd_friendly_locations_etl,
        )

        metrics = run_adhd_friendly_locations_etl()

        logger.info(f"✅ ADHD Locations completed: {metrics.records_loaded} records, {metrics.success_rate:.1f}% success")
        return {
            "name": "adhd_locations",
            "status": "success",
            "records": metrics.records_loaded,
        }
    except Exception as e:
        logger.error(f"❌ ADHD Locations failed: {e}")
        return {"name": "adhd_locations", "status": "failed", "error": str(e)}


def run_model_leaderboard():
    """Run the keyless model leaderboard ETL, which needs no API key."""
    logger.info("📊 Starting the model leaderboard...")

    try:
        from src.etl.benchmarks.model_leaderboard_etl import run

        exit_code = run()

        records = 0
        leaderboard_file = Path(get_project_root()) / "data" / "benchmarks" / "model_leaderboard_latest.json"
        if leaderboard_file.is_file():
            with open(leaderboard_file, encoding="utf-8") as f:
                records = int(json.load(f).get("count", 0))

        if exit_code == 0:
            logger.info(f"✅ Model leaderboard completed: {records} models")
            return {"name": "model_leaderboard", "status": "success", "records": records}
        logger.error("❌ Model leaderboard failed: no file could be written")
        return {"name": "model_leaderboard", "status": "failed", "error": "No file could be written"}

    except Exception as e:
        logger.error(f"❌ Model leaderboard failed: {e}")
        return {"name": "model_leaderboard", "status": "failed", "error": str(e)}


def run_all_new_etls() -> list[dict[str, Any]]:
    """Run all new ETLs and return results."""
    logger.info("🚀 Starting all new Watchtower ETLs from brainstorm ideas!")

    results = []

    # Run all ETLs
    etl_functions = [run_enhanced_free_games, run_adhd_locations, run_model_leaderboard]

    for etl_func in etl_functions:
        try:
            result = etl_func()
            results.append(result)
        except Exception as e:
            logger.error(f"ETL {etl_func.__name__} crashed: {e}")
            results.append(
                {
                    "name": etl_func.__name__.replace("run_", ""),
                    "status": "crashed",
                    "error": str(e),
                }
            )

    return results


def print_summary(results: list[dict[str, Any]]):
    """Print a summary of ETL results."""
    print("\n" + "=" * 60)
    print("🎉 NEW WATCHTOWER ETLS SUMMARY")
    print("=" * 60)

    total_records = 0
    successful = 0
    failed = 0

    for result in results:
        status_emoji = "✅" if result["status"] == "success" else "❌"
        name = result["name"].replace("_", " ").title()

        if result["status"] == "success":
            records = result.get("records", 0)
            total_records += records
            successful += 1
            print(f"{status_emoji} {name}: {records} records")
        else:
            failed += 1
            error = result.get("error", "Unknown error")
            print(f"{status_emoji} {name}: FAILED - {error}")

    print("-" * 60)
    print(f"📊 Total: {successful + failed} ETLs, {successful} successful, {failed} failed")
    print(f"📈 Total records processed: {total_records}")
    print(f"⏱️  Completed at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    if successful > 0:
        print("\n🎯 Check these directories for new data:")
        print("- data/enhanced_free_games/output/ - Free games recommendations")
        print("- data/adhd_friendly_locations/output/ - Neurodivergent-friendly spaces")
        print("- data/benchmarks/ - Model leaderboard, Arena scores and image arena (no key needed)")

    print("\n💡 Integration opportunities:")
    print("- Add to main ETL scheduler")
    print("- Integrate with Streamlit dashboard")
    print("- Create alert systems for urgent recommendations")
    print("- Connect with notification systems")


def main():
    """Main function with command line interface."""
    parser = argparse.ArgumentParser(
        description="Run new Watchtower ETLs from brainstorm ideas",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python run_new_watchtower_etls.py                    # Run all new ETLs
  python run_new_watchtower_etls.py --etl memes        # Run only meme economics
  python run_new_watchtower_etls.py --etl games        # Run only free games
  python run_new_watchtower_etls.py --etl adhd         # Run only ADHD locations
  python run_new_watchtower_etls.py --etl benchmarks   # Run only the model leaderboard
        """,
    )

    parser.add_argument(
        "--etl",
        default="all",
        help="Which ETL to run (default: all)",
    )

    parser.add_argument("--quiet", action="store_true", help="Suppress detailed logging output")

    args = parser.parse_args()

    # Configure logging level
    if args.quiet:
        import logging

        logging.getLogger().setLevel(logging.WARNING)

    # Run selected ETLs
    results = []

    if args.etl == "all":
        results = run_all_new_etls()
    elif args.etl == "games":
        results = [run_enhanced_free_games()]
    elif args.etl == "adhd":
        results = [run_adhd_locations()]
    elif args.etl == "benchmarks":
        results = [run_model_leaderboard()]

    # Print summary
    if not args.quiet:
        print_summary(results)

    # Return appropriate exit code
    failed_count = sum(1 for r in results if r["status"] != "success")
    return min(failed_count, 1)  # Return 0 for success, 1 for any failures


if __name__ == "__main__":
    exit_code = main()
    sys.exit(exit_code)
