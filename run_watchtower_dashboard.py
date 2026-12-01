#!/usr/bin/env python3
"""Watchtower Dashboard Launcher
Main entry point for the Watchtower intelligence platform dashboard.
Works with UV environment management.
"""

import os
import sys


def main():
    """Launch the Watchtower Dashboard with proper imports."""
    port = int(os.getenv("WATCHTOWER_DASHBOARD_PORT", "7780"))
    print("Starting Watchtower Dashboard...")
    print("Real-time Intelligence & Monitoring Platform")
    print("-" * 60)
    try:
        # Clean import using the src package structure
        from src.web.dashboard.app import app, start_slow_render_watchdog

        print("Successfully loaded Watchtower Dashboard")
        print(f"Starting server on http://0.0.0.0:{port}")
        print(f"Dashboard available at: http://localhost:{port}")
        print("Press Ctrl+C to stop the server")
        # A tab render still running after two seconds gets the stacks of every thread written to the log (T-180)
        start_slow_render_watchdog()
        # Run the app (Dash >=3 uses app.run, older versions use app.run_server)
        if hasattr(app, "run"):
            app.run(debug=False, port=port, host="0.0.0.0")
        else:
            app.run_server(debug=False, port=port, host="0.0.0.0")
    except ModuleNotFoundError as e:
        print(f"Module not found: {e}")
        print("\nTroubleshooting:")
        print("1. Install dependencies: uv sync")
        print("2. Check Watchtower installation")
        print("3. Try: uv run python run_watchtower_dashboard.py")
        sys.exit(1)
    except ImportError as e:
        print(f"Import error: {e}")
        print("\nMissing dependencies detected.")
        print("Run: uv sync")
        sys.exit(1)
    except Exception as e:
        print(f"Failed to start Watchtower Dashboard: {e}")
        print("Check logs for detailed error information")
        sys.exit(1)


if __name__ == "__main__":
    main()
