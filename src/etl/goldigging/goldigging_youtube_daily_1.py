"""YouTube ETL for one group of themes, ``daily_1`` (T-174).

A thin entry point: the fetch is ``goldigging_youtube_posts.main``, called with the group's themes, the group's own state file
and ``due_only=True``, so that each theme decides by its last complete fetch and nothing it dates can be lost to another
group writing at the same time. Which themes form a group, and why there are groups, is in ``theme_groups``.
"""

import logging

from src.etl.goldigging.goldigging_youtube_posts import group_state_file, main
from src.etl.goldigging.theme_groups import GROUPS, coverage_problems

GROUP = "daily_1"

if __name__ == "__main__":
    # Checked before the fetch and raised after it: the group's themes are fetched all the same, and the exit code then
    # says that a theme of channels.json is in no group, or in two.
    problems = coverage_problems()
    for problem in problems:
        logging.error(problem)
    logging.info("Grupo %s: %s", GROUP, ", ".join(GROUPS[GROUP]))
    main(topics=list(GROUPS[GROUP]), state_file=group_state_file(GROUP), due_only=True)
    if problems:
        raise SystemExit(1)
