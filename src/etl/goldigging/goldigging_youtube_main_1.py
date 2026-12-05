"""YouTube ETL for one group of themes, ``main_1`` (T-174, T-327).

A thin entry point: the fetch is ``goldigging_youtube_posts.main``, called with the group's themes, the group's own state file
and ``due_only=True``, so that each theme decides by its last complete fetch and nothing it dates can be lost to another
group writing at the same time. Which themes form a group, and why there are groups, is in ``theme_groups``.

This group fetches the second shard of ``aa-dev``, its channels 1, 3, 5…: ``main_0`` fetches the other half at
the same time, and the theme's file is composed from both parts (``compose_theme`` in ``goldigging_youtube_posts``).
"""

from src.etl.goldigging.goldigging_youtube_posts import group_state_file, main
from src.etl.goldigging.theme_groups import GROUPS, coverage_problems, shard_requests, themes_of
from src.utils.logging import get_logger

logger = get_logger("src.etl.goldigging.goldigging_youtube_main_1")

GROUP = "main_1"

if __name__ == "__main__":
    # Checked before the fetch and raised after it: the group's themes are fetched all the same, and the exit code then
    # says that a theme of channels.json is in no group, or in two.
    problems = coverage_problems()
    for problem in problems:
        logger.error(problem)
    logger.info("Grupo %s: %s", GROUP, ", ".join(f"{part.theme} (fragmento {part.shard})" if part.shard is not None else part.theme for part in GROUPS[GROUP]))
    code = main(topics=themes_of(GROUP), state_file=group_state_file(GROUP), due_only=True, shards=shard_requests(GROUP))
    raise SystemExit(1 if problems or code else 0)
