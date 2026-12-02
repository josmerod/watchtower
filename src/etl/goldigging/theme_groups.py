"""The themes of ``channels.json`` in the groups the YouTube ETL is run in, one process per group (T-174, T-327).

Why groups: measured on 2026-12-01, one process of ``goldigging_youtube_posts.py`` spends its run on one core. Most of its
CPU goes to yt-dlp's parsing of each watch page (the captions dictionary it builds for every translation language), about
2.3 s per video, while the network waits little; the ETL's worker threads share that core through the GIL. More threads do
not help. More processes do: each has its own interpreter, its own core and its own 45-minute deadline.

A group is an entry script, ``goldigging_youtube_<group>.py`` next to this file, that calls ``main`` with the group's
parts and ``due_only=True``. Every theme then decides by its last complete fetch, as in a run without topics, and what
the run dates goes to the group's own state file (``group_state_file`` in ``goldigging_youtube_posts``). Two processes
sharing one file would both read it, both write it whole, and the last writer would take the other's record away; one
file per group leaves no shared path to lose.

A theme in ``SHARDS`` is fetched by more than one process: its channels are dealt among its shards, every second one
from the first and every second one from the second, and each shard is a group of its own. The cost of a theme is in
its videos, and aa-dev alone (53 channels, 431 videos in the window) took 981 to 1,031 s per cycle while the other four
main themes took about 770 s together (2026-12-02); in two shards it takes about half. The run that fetches a shard
writes its part (``compose_theme`` in ``goldigging_youtube_posts``), and the theme's own file is composed from every
part, so a shard that fails keeps its part of the previous fetch and the theme loses nothing.

Rules, each checked by ``Tests/unit/test_theme_groups.py``:

- Every key of ``channels.json`` is in exactly one group, whole, or in ``SHARDS``: then every shard of it is in exactly
  one group and no group holds it whole. A theme in no group would never be fetched once the orchestrator runs the
  groups; ``coverage_problems`` names it, every entry script exits non-zero on it, and the test fails. A theme is in a
  group once: a run fetches one part of it and drops the other.
- A group holds main themes (``aa-``, fetched every cycle) or daily themes (once a UTC day), never both.

To add a theme: add it to ``channels.json`` and to a group here, in the same change. To split one, add it to ``SHARDS``
and give each shard its group; the parts must be 0 to ``SHARDS[theme] - 1``.
"""

from typing import Any, NamedTuple

from src.etl.goldigging.channel_topics import load_channel_topics

MAIN_GROUP_PREFIX = "main_"
DAILY_GROUP_PREFIX = "daily_"
ENTRY_SCRIPT = "goldigging_youtube_{}.py"


class Part(NamedTuple):
    """What a group fetches of a theme: all of it, or its shard ``shard`` (a theme of ``SHARDS``)."""

    theme: str
    shard: int | None = None


# Theme -> in how many processes its channels are fetched.
SHARDS: dict[str, int] = {"aa-dev": 2}

# Group -> what it fetches, in file order. Sized by the measured cost of each theme (2026-12-02, per cycle: aa-dev
# 981 to 1,031 s alone, the other four main themes about 770 s together; daily_1 about 880 s and daily_2 about 1,000 s
# on the day they are due), so that the groups of a day come close to ending together. aa-dev is in two shards, 27 and
# 26 channels (1,295 and 1,220 videos listed on 2026-12-02); each shard is a group of its own, and main_2 keeps the
# other four main themes. The daily themes are split by channel count (68 and 69 on 2026-12-01; their cost was not
# measured), and so that a channel listed under two of them sits in one group.
GROUPS: dict[str, tuple[Part, ...]] = {
    "main_0": (Part("aa-dev", 0),),
    "main_1": (Part("aa-dev", 1),),
    "main_2": (Part("aa-solutions-architecture"), Part("aa-gen-ai"), Part("aa-economics"), Part("aa-personal_development")),
    "daily_1": (Part("z-sleepcore"), Part("zz-cooking"), Part("z-soundtowork"), Part("zzz-alotof"), Part("zz-chill"), Part("zz-porros")),
    "daily_2": (Part("zz-food_reviews"), Part("zz-viajes"), Part("zz-anime"), Part("zz-memes"), Part("zz-curiosidades")),
}


def themes_of(group: str) -> list[str]:
    """The themes a group fetches, each once, in the group's order."""
    return list(dict.fromkeys(part.theme for part in GROUPS[group]))


def shard_requests(group: str) -> dict[str, tuple[int, int]]:
    """The themes a group fetches as one of their shards: ``{theme: (index, how many)}``, for ``main`` as its ``shards``."""
    return {part.theme: (part.shard, SHARDS[part.theme]) for part in GROUPS[group] if part.shard is not None}


def entry_script(group: str) -> str:
    """The file name of a group's entry script, next to the ETL.

    Args:
        group: A key of ``GROUPS``.

    Returns:
        ``goldigging_youtube_<group>.py``.
    """
    return ENTRY_SCRIPT.format(group)


def coverage_problems(topics: dict[str, Any] | None = None) -> list[str]:
    """What is wrong between ``channels.json`` and ``GROUPS``: nothing to fetch twice, nothing left out, every shard where it should be.

    Args:
        topics: The themes as ``load_channel_topics()`` returns them; the real file when None.

    Returns:
        One sentence per problem, in Spanish as the ETL's log; empty when every theme is in exactly one group, whole or
        in every one of its shards, and once in each.
    """
    listed = list(topics if topics is not None else load_channel_topics())
    owners: dict[str, list[str]] = {}
    shards_seen: dict[str, list[int | None]] = {}
    twice: list[str] = []
    for group, parts in GROUPS.items():
        names = [part.theme for part in parts]
        for part in parts:
            if group not in owners.setdefault(part.theme, []):  # a theme twice in one group is named by ``twice``, not as two groups
                owners[part.theme].append(group)
            shards_seen.setdefault(part.theme, []).append(part.shard)
        twice += [f"Tema {theme}: está dos veces en el grupo {group}, y una ejecución solo descarga una de sus partes" for theme in sorted({theme for theme in names if names.count(theme) > 1})]
    problems = [f"Tema {theme}: no está en ningún grupo, no se descargaría nunca; añádelo a un grupo en theme_groups.GROUPS" for theme in listed if theme not in owners]
    problems += [f"Tema {theme}: está en {len(groups)} grupos ({', '.join(groups)}), se descargaría una vez por grupo" for theme, groups in owners.items() if len(groups) > 1 and theme not in SHARDS]
    for theme, count in SHARDS.items():
        found = sorted(shards_seen.get(theme, []), key=str)
        if found != list(range(count)):
            problems.append(f"Tema {theme}: se parte en {count} fragmentos en theme_groups.SHARDS pero los grupos dan {found}; hace falta un grupo por fragmento, del 0 al {count - 1}")
    problems += twice
    problems += [f"Tema {theme}: está en el grupo {groups[0]} pero ya no está en channels.json" for theme, groups in owners.items() if theme not in listed]
    return problems
