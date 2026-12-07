"""What the guard of the stamps (``Tests/unit/test_stamp_writers.py``) leaves alone outside ``src/etl``, and why.

An entry is ``(module under src, kind, the text of the line)`` -> why it stays, in a sentence that says why nothing of the
line reaches a file without its zone. The line may move: its text is what is looked for. When a line changes, the test
fails on its entry: remove the entry, or change its text. An agent that changes the platform (models, watchers, the
dashboard, the services, ``etl/base.py``, ``etl/circuit_breaker.py`` and ``etl/run_summary.py``) writes here; the ETLs
are in ``stamp_writers_allowed_etl``.
"""

# (module, kind, text) -> why it stays.
ALLOWED: dict[tuple[str, str, str], str] = {
    (
        "launcher/health_monitor.py",
        "LOCAL",
        "current_time = datetime.now()",
    ): "The cooldowns of the recovery actions, kept in memory in ``last_recovery_actions``: two clocks of the machine, and nothing of it is written to a file.",
    ("launcher/health_monitor.py", "LOCAL", "if last_action and current_time - last_action < timedelta(seconds=action.cooldown_seconds):"): "That cooldown: the difference of two clocks of the machine.",
    ("launcher/health_monitor.py", "LOCAL", "self.last_recovery_actions[action.name] = current_time"): "That cooldown, kept in memory.",
    ("utils/logging.py", "LOCAL", "self.start_time = datetime.now()"): "A duration: the two clocks of the machine are subtracted when the timer ends, and the zone cancels.",
    ("utils/logging.py", "LOCAL", "duration = (datetime.now() - self.start_time).total_seconds()"): "The second clock of that duration.",
    ("utils/backup_utils.py", "LOCAL", 'return f"backup_data_logs_{timestamp}"'): "The name of an archive, with the day and the hour of the machine: the name of a file keeps the clock it has, and the method is called by nobody, so nothing of the line reaches a file as an instant.",
    (
        "watchers/base_watcher.py",
        "HANDED",
        "self.last_check = last_check or datetime.now(UTC)",
    ): "The constructor of WatcherState, a class that nothing builds: the state a watcher writes is the dictionary of check(), whose last_check goes out as datetime.now(UTC).isoformat() with its zone, so nothing of this line reaches a file.",
    (
        "utils/etl_runs.py",
        "HANDED",
        "dead = dead_rows(runs, registered_scripts(project_root), now)",
    ): "The clock goes to dead_rows(), which brings it to naive UTC with naive_utc() before it measures the age of a row; it answers a list of names, and the two stamps record_run() writes go through utc_stamp(), so nothing of this line reaches a file without its zone.",
    (
        "web/dashboard/components/notifications_tab.py",
        "NAKED_READ",
        '"id": f"rule_{int(utc_now().timestamp())}",',
    ): "An identifier built from the epoch: it only has to be unique, and nothing reads it as an instant.",
    (
        "web/dashboard/components/valencia_events_new_tab.py",
        "NAIVE",
        '"last_visit": last_visit,',
    ): "A keyword argument that _filters() gathers for apply_filters(): the value is the aware instant _visit_stamp() answers from the request, or None, compared with the first_detected_at of the events and written nowhere, so nothing of this line reaches a file.",
    # Dates built by hand (BUILT): the stamp of a file NAME that ranks files, and the midnight of a DAY of an event that is read as a day.
    (
        "utils/snapshot_retention.py",
        "BUILT",
        "timestamp = datetime(year, month, day, hour, minute, second)",
    ): "The stamp in the NAME of a snapshot file, built by hand in parse_snapshot_filename() to see that it is a valid date and to rank the files of one group, oldest first: it stays in TimestampedFile and PruneAction, is never given an epoch, and PruneReport holds counts, paths and bytes (the orchestrator runs the module as a script, whose lines of log are counts and paths), so nothing of the line reaches a file without its zone.",
    (
        "web/dashboard/components/valencia_events_new_tab.py",
        "BUILT",
        "return datetime(int(parts[0]), int(parts[1]), int(parts[2]))",
    ): "The midnight of a DAY of an event, an ISO day (YYYY-MM-DD) of the source, built by hand in _parse_event_date(): every caller reads it as a day (.date(), .weekday(), a strftime), compares it with another of its own, or gives it the zone of Madrid through _aware() in _start() before it meets an aware moment; the tab writes saved items, whose saved_at goes through utc_stamp(), and the .ics payload carries the text of the source, so nothing of the line reaches a file without its zone.",
    (
        "web/dashboard/components/valencia_events_new_tab.py",
        "BUILT",
        "return datetime(int(parts[2]), int(parts[1]), int(parts[0]))",
    ): "The midnight of a DAY of an event, a Spanish day (DD/MM/YYYY) of the source: the second branch of _parse_event_date(), read exactly like the line above it and nowhere else, so nothing of the line reaches a file without its zone.",
}
