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
}
