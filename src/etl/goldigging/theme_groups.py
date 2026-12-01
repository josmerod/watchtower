"""The themes of ``channels.json`` in the groups the YouTube ETL is run in, one process per group (T-174).

Why groups: measured on 2026-12-01, one process of ``goldigging_youtube_posts.py`` spends its run on one core. Most of its
CPU goes to yt-dlp's parsing of each watch page (the captions dictionary it builds for every translation language), seconds
per video, while the network waits little; the ETL's worker threads share that core through the GIL. More threads do not
help. More processes do: each has its own interpreter, its own core and its own 45-minute deadline.

A group is an entry script, ``goldigging_youtube_<group>.py`` next to this file, that calls ``main`` with the group's themes
and ``due_only=True``. Every theme then decides by its last complete fetch, as in a run without topics, and what the run
dates goes to the group's own state file (``group_state_file`` in ``goldigging_youtube_posts``). Two processes sharing one
file would both read it, both write it whole, and the last writer would take the other's record away; one file per group
leaves no shared path to lose.

Rules, each checked by ``Tests/unit/test_theme_groups.py``:

- Every key of ``channels.json`` is in exactly one group. A theme in no group would never be fetched once the orchestrator
  runs the groups; ``coverage_problems`` names it, every entry script exits non-zero on it, and the test fails.
- A group holds main themes (``aa-``, fetched every cycle) or daily themes (once a UTC day), never both.
- A theme is never split across groups: it is one file, and its fetch succeeds or fails as a whole. So the largest theme is
  the floor of the wall time, however many groups there are.

To add a theme: add it to ``channels.json`` and to a group here, in the same change.
"""

from typing import Any

from src.etl.goldigging.channel_topics import load_channel_topics

MAIN_GROUP_PREFIX = "main_"
DAILY_GROUP_PREFIX = "daily_"
ENTRY_SCRIPT = "goldigging_youtube_{}.py"

# Group -> its themes, in file order. Sized by the measured cost of each theme (the five main themes in one process, measured
# on 2026-12-01: aa-dev 1279 s, the other four 713 s together), so that the two main groups come close to ending together;
# aa-dev alone is the floor of the YouTube wall time, because a theme is one file and is never split. The daily themes are
# split by channel count (68 and 69 on 2026-12-01; their cost was not measured), and so that a channel listed under two of
# them sits in one group.
GROUPS: dict[str, tuple[str, ...]] = {
    "main_1": ("aa-dev",),
    "main_2": ("aa-solutions-architecture", "aa-gen-ai", "aa-economics", "aa-personal_development"),
    "daily_1": ("z-sleepcore", "zz-cooking", "z-soundtowork", "zzz-alotof", "zz-chill", "zz-porros"),
    "daily_2": ("zz-food_reviews", "zz-viajes", "zz-anime", "zz-memes", "zz-curiosidades"),
}


def entry_script(group: str) -> str:
    """The file name of a group's entry script, next to the ETL.

    Args:
        group: A key of ``GROUPS``.

    Returns:
        ``goldigging_youtube_<group>.py``.
    """
    return ENTRY_SCRIPT.format(group)


def coverage_problems(topics: dict[str, Any] | None = None) -> list[str]:
    """What is wrong between ``channels.json`` and ``GROUPS``: nothing to fetch twice, nothing left out.

    Args:
        topics: The themes as ``load_channel_topics()`` returns them; the real file when None.

    Returns:
        One sentence per problem, in Spanish as the ETL's log; empty when every theme is in exactly one group.
    """
    listed = list(topics if topics is not None else load_channel_topics())
    owners: dict[str, list[str]] = {}
    for group, themes in GROUPS.items():
        for theme in themes:
            owners.setdefault(theme, []).append(group)
    problems = [f"Tema {theme}: no está en ningún grupo, no se descargaría nunca; añádelo a un grupo en theme_groups.GROUPS" for theme in listed if theme not in owners]
    problems += [f"Tema {theme}: está en {len(groups)} grupos ({', '.join(groups)}), se descargaría una vez por grupo" for theme, groups in owners.items() if len(groups) > 1]
    problems += [f"Tema {theme}: está en el grupo {groups[0]} pero ya no está en channels.json" for theme, groups in owners.items() if theme not in listed]
    return problems
