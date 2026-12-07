"""Watchers module for Watchtower."""

# Legacy watchers (backward compatibility)
from src.watchers.base_watcher import BaseWatcher

# Temporarily comment out problematic imports for UV testing
# from src.watchers.ms_skills_watcher import MSAppliedSkillsWatcher

__all__ = [
    # Legacy
    "BaseWatcher",
    # "MSAppliedSkillsWatcher",
]

# Import any specific watchers here as they're added
