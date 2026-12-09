#!/usr/bin/env python3
"""Run the Valencia Events ETL on its own (the orchestrator runs it every cycle).

1. Valencia Events ETL - Extracts events from visitvalencia.com, meetup.com and
   eventbrite.es and writes data/valencia_events/valencia_events.json

Usage:
    python run_valencia_etls.py
    or
    uv run python run_valencia_etls.py
"""

import sys
from pathlib import Path

# Add project root to path
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from src.etl.news.valencia_events_etl import ValenciaEventsETL
from src.utils.logging import get_logger

logger = get_logger("scripts.run_valencia_etls")  # the path of this file: run by its path, ``__name__`` is ``__main__`` (T-497)


def run_valencia_events_etl():
    """Run the Valencia Events ETL."""
    logger.info("=" * 60)
    logger.info("🌆 Starting Valencia Events ETL")
    logger.info("=" * 60)

    try:
        etl = ValenciaEventsETL()
        metrics = etl.run()

        logger.info("✅ Valencia Events ETL completed successfully!")
        logger.info(f"📊 Results: {metrics.records_extracted} extracted → {metrics.records_transformed} transformed → {metrics.records_loaded} loaded")
        logger.info(f"⏱️  Duration: {metrics.duration_seconds:.1f} seconds")
        logger.info("📄 Data saved to: data/valencia_events/valencia_events.json")

        return True

    except Exception as e:
        logger.error(f"❌ Valencia Events ETL failed: {e}")
        return False


def main():
    """Run the Valencia Events ETL."""
    logger.info("🚀 Starting Valencia ETL Suite")
    logger.info("")

    results = {}

    # Run Valencia Events ETL
    results["valencia_events"] = run_valencia_events_etl()

    logger.info("")

    # Final summary
    logger.info("=" * 60)
    logger.info("📈 FINAL SUMMARY")
    logger.info("=" * 60)

    logger.info(f"Valencia Events ETL: {'✅ SUCCESS' if results['valencia_events'] else '❌ FAILED'}")

    if all(results.values()):
        logger.info("🎉 All ETL processes completed successfully!")
        logger.info("🌐 You can now view the data in the dashboard at: http://localhost:7780")
        logger.info("📂 Navigate to the 'Valencia Events' tab to see the events")
    else:
        logger.info("⚠️  Some ETL processes failed. Check the logs above for details.")

    logger.info("")
    logger.info("📊 Data Locations:")
    logger.info("  • Valencia Events: data/valencia_events/valencia_events.json")
    logger.info("")


if __name__ == "__main__":
    main()
