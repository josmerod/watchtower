"""What the guard of the stamps (``Tests/unit/test_stamp_writers.py``) leaves alone under ``src/etl``, and why.

An entry is ``(module under src, kind, the text of the line)`` -> why it stays, in a sentence that says why nothing of the
line reaches a file without its zone. The line may move: its text is what is looked for. When a line changes, the test
fails on its entry: remove the entry, or change its text. An agent that changes the ETLs writes here; what is outside
``src/etl`` is in ``stamp_writers_allowed_platform``.
"""

# (module, kind, text) -> why it stays.
ALLOWED: dict[tuple[str, str, str], str] = {
    (
        "etl/goldigging/gumroad_scraper_etl.py",
        "NAIVE",
        'checkpoint_id=f"{self.name}_{utc_now().isoformat()}",',
    ): "The moment inside the identifier of a checkpoint: it is logged and compared, and nothing reads it as an instant.",
    (
        "etl/goldigging/viajeros_piratas_etl.py",
        "NAIVE",
        'checkpoint_id=f"{self.name}_{utc_now().isoformat()}",',
    ): "The moment inside the identifier of a checkpoint: it is logged and compared, and nothing reads it as an instant.",
    # The three ETLs that date their run summary through src/etl/run_summary.py: the clock is handed to a function
    # there, and each of them writes it through utc_stamp().
    ("etl/analytics/weekly_digest_etl.py", "HANDED", "ended=ended,"): "The end of the run goes to build_run_summary(), which writes it as end_time through utc_stamp() after naive_utc(); the line is in _run_summary() and in _note_failed_run().",
    ("etl/analytics/weekly_digest_etl.py", "HANDED", "errors=[the_error_itself(exc, ended)],"): "The clock goes to the_error_itself(), which writes it as the timestamp of the error through utc_stamp().",
    (
        "etl/analytics/weekly_digest_etl.py",
        "HANDED",
        "write_run_summaries(out, _run_summary(out, started, _digest_items(digest), summary))",
    ): "The start of the run goes to _run_summary(), and from there to build_run_summary() as start_time, written through utc_stamp() after naive_utc(); write_run_summaries() writes the dictionary it is given, and its own clock only names a file.",
    ("etl/analytics/weekly_digest_etl.py", "HANDED", "paths = save_digest(digest, start_time=start_time)"): "The start of the run goes to save_digest(), which hands it to _run_summary() and from there to build_run_summary(): start_time is written through utc_stamp() after naive_utc().",
    ("etl/analytics/weekly_digest_etl.py", "HANDED", "_note_failed_run(start_time, exc)"): "The start of the run goes to build_run_summary() as start_time, written through utc_stamp() after naive_utc(); the end and the error are dated inside that function.",
    ("etl/github/stack_eol_etl.py", "HANDED", "ended=ended,"): "The end of the run goes to build_run_summary(), which writes it as end_time through utc_stamp() after naive_utc().",
    ("etl/github/stack_eol_etl.py", "HANDED", "errors = [the_error_itself(exc, utc_now())]"): "The clock goes to the_error_itself(), which writes it as the timestamp of the error through utc_stamp().",
    ("etl/github/stack_releases_etl.py", "HANDED", "ended=ended,"): "The end of the run goes to build_run_summary(), which writes it as end_time through utc_stamp() after naive_utc().",
    ("etl/github/stack_releases_etl.py", "HANDED", "errors = [the_error_itself(exc, utc_now())]"): "The clock goes to the_error_itself(), which writes it as the timestamp of the error through utc_stamp().",
    # A date built by hand (BUILT): the datetime is a check, and what reaches the file is the text of the source.
    (
        "etl/benchmarks/model_leaderboard_etl.py",
        "BUILT",
        "date = datetime(year, int(matched.group(2) or 1), int(matched.group(3) or 1))",
    ): "The release date of models.dev, a DAY of the catalog (YYYY-MM-DD, or YYYY-MM when it gives no day), built by hand in clean_release_date() only to see that it is a calendar day after 1970: the function answers the text of the source or None, and that text is what join_modelsdev() puts in release_date; the datetime itself reaches no file.",
}
