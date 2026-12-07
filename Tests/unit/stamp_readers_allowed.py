"""The reader lines that stay, each with its reason (T-428; the guard is ``Tests/unit/test_stamp_readers.py``).

An entry is ``(module under src, reader, the text of the line)`` -> why it stays. The line may move: its text is what is
looked for. When a line changes, the guard fails on its entry: remove the entry, or change its text. A reason begins with
``SOURCE:`` (a date in the format of a source, not a stamp of ours), ``OURS:`` (a stamp of ours read by hand, right as it
is) or ``UNREAD:`` (a reader line of an ETL package that existed on ``cded6c22`` and that nobody has read yet).

No line outside ``src/etl`` is ``UNREAD``: each was read for T-428 and goes through ``read_stamp()`` now, or stays with its
reason below. The UNREAD entries are for a later wave: it reads a package, converts its lines, removes their entries and
lowers ``UNREAD_CEILING`` in ``stamp_readers_support`` in the same change.
"""

from Tests.unit.stamp_readers_support import UNREAD_WHY

# (module, reader, text) -> why it stays.
ALLOWED: dict[tuple[str, str, str], str] = {
    # --- api ---------------------------------------------------------------------------------------------------------------
    (
        "api/public.py",
        "fromisoformat",
        "moment = datetime.fromisoformat(text) if text else None",
    ): "SOURCE: the date of an event of València as its file prints it, a day alone or a timestamp that is the wall clock there when it names no zone; read_stamp() would take that wall clock for UTC, an hour or two off, and the next lines give it the zone of València.",
    (
        "api/public.py",
        "timestamp",
        "return moment.timestamp()",
    ): "SOURCE: the epoch of the start of an event, a moment that _valencia_moment() left aware with the zone of València or the one its text named; the line reads no date.",
    (
        "api/public.py",
        "timestamp",
        "today_start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()",
    ): "OURS: the epoch of the start of today in València, taken from the clock of that zone and not from a date read by hand; the window of the events counts its days there (T-390).",
    (
        "api/public.py",
        "timestamp",
        "horizon = now.timestamp() + days * 86400",
    ): "OURS: the epoch of the clock of València plus the days of the window; it is taken from that clock and no date is read by hand.",
    # --- models ------------------------------------------------------------------------------------------------------------
    (
        "models/cinema.py",
        "fromisoformat",
        "date.fromisoformat(value)",
    ): "SOURCE: the day of a session and the day of a release as the listing prints them, YYYY-MM-DD; the line only refuses a day that is not of the calendar, and a day carries no zone.",
    (
        "models/price_tracker.py",
        "fromisoformat",
        "date.fromisoformat(value)  # ValueError on the 30th of February",
    ): "SOURCE: the day of a rate as the source prints it, YYYY-MM-DD; the line only refuses a day that is not of the calendar, and a day carries no zone.",
    (
        "models/price_tracker.py",
        "fromisoformat",
        "if datetime.fromisoformat(value).tzinfo is None:",
    ): "OURS: the check that the stamp of a rate names its zone, which read_stamp() gives up on purpose, since it answers the instant without it; the validator reads the text itself to refuse a stamp written without it.",
    # --- services ----------------------------------------------------------------------------------------------------------
    (
        "services/watcher_events.py",
        "strptime",
        'return datetime.strptime(prefix, "%Y%m%d%H%M%S").replace(tzinfo=UTC)',
    ): "SOURCE: the name of a file of event, fourteen digits that are the wall clock of UTC at which the watcher wrote it; the name of a file is no stamp of ours, and the zone is given on the line.",
    # --- utils -------------------------------------------------------------------------------------------------------------
    (
        "utils/logging.py",
        "fromtimestamp",
        '"timestamp": datetime.fromtimestamp(record.created).astimezone().isoformat(),',
    ): "OURS: the moment a record was made, the epoch of the clock of the process and no date read from a file; the line of the common log shows the local time on purpose.",
    (
        "utils/backup_utils.py",
        "fromisoformat",
        "return datetime.datetime.fromisoformat(modified_date_str)",
    ): "SOURCE: the moment a file of the drive was last modified, as the drive prints it with its zone; it is the date of a service and not a stamp of ours.",
    (
        "utils/backup_utils.py",
        "strptime",
        'ts_obj = datetime.datetime.strptime(ts_part_match, "%Y%m%d_%H%M%S_%f")',
    ): "SOURCE: the name of a backup, the digits of the clock with which it was named and its fraction of a second; the name of a file is no stamp of ours.",
    (
        "utils/backup_utils.py",
        "strptime",
        'ts_obj = datetime.datetime.strptime(ts_part_match, "%Y%m%d_%H%M%S")',
    ): "SOURCE: the name of a backup without its fraction of a second, read like the line above; the name of a file is no stamp of ours.",
    # --- watchers ----------------------------------------------------------------------------------------------------------
    (
        "watchers/data_freshness_watcher.py",
        "timestamp",
        "return datetime(int(text[:4]), int(month.group(1)), 1, tzinfo=UTC).timestamp()",
    ): "SOURCE: a month alone, which names neither a day nor a zone: the instant the month began is built here from its year and its number in UTC, and no date is read by hand.",
    (
        "watchers/data_freshness_watcher.py",
        "timestamp",
        "return parsed.timestamp()",
    ): "OURS: the epoch of a date that the lines above read through read_stamp(), in UTC without its zone, or through parsedate_to_datetime() and then given the zone of UTC; the line reads no date by hand.",
    # --- the dashboard -----------------------------------------------------------------------------------------------------
    (
        "web/dashboard/components/cinema_tab.py",
        "fromisoformat",
        "return date.fromisoformat(str(value))",
    ): "SOURCE: the day of a session as the listing of the cinema prints it, YYYY-MM-DD; a day carries no zone, and no stamp of ours reaches the line.",
    (
        "web/dashboard/components/cinema_tab.py",
        "fromisoformat",
        'return datetime.combine(day, time.fromisoformat(str(record.get("time"))), tzinfo=_MADRID)',
    ): "SOURCE: the time of a pass, HH:MM as the listing prints it; the line gives it the zone of Madrid itself, and no stamp of ours reaches it.",
    (
        "web/dashboard/components/notifications_tab.py",
        "timestamp",
        '"id": f"rule_{int(utc_now().timestamp())}",',
    ): "OURS: an identifier built from the epoch of the clock of the module, which reads no date; nothing reads the id as an instant, so it needs no zone.",
    (
        "web/dashboard/components/price_watch_tab.py",
        "strptime",
        'moment = datetime.strptime(str(day)[:10], "%Y-%m-%d")',
    ): "SOURCE: the day of a price, the first ten signs of its date, YYYY-MM-DD; a day carries no zone, and no stamp of ours reaches the line.",
    (
        "web/dashboard/components/saved_items.py",
        "fromisoformat",
        'moment = datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None',
    ): "OURS: the exception T-409 documents: the items of this file were dated on the clock of Madrid until that day, so a stamp without its zone keeps that wall clock, where read_stamp() would take it for UTC.",
    (
        "web/dashboard/components/security_tab.py",
        "fromisoformat",
        'parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))',
    ): "SOURCE: the date of an entry of KEV or of NVD as its feed prints it, a day or an ISO date-time; one entry is read at a time, and a stamp with its offset keeps the clock it names.",
    (
        "web/dashboard/components/spanish_public_aid_tab.py",
        "fromisoformat",
        'return datetime.fromisoformat(text.replace("Z", "+00:00")).date() if text else None',
    ): "SOURCE: the day of a deadline as the ETL prints it, a day or a date-time; only the day is kept, so the zone of a stamp changes nothing.",
    (
        "web/dashboard/components/tech_radar_tab.py",
        "strptime",
        'moment = datetime.strptime(week_key, "%Y-%m-%d")',
    ): "SOURCE: the key of a week, the Monday that _week_start() wrote from a clock of the process; a day carries no zone, and the key is not read from a file.",
    (
        "web/dashboard/components/tech_radar_tab.py",
        "strptime",
        'ts = datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S")',
    ): "SOURCE: the name of a file of snapshot, fourteen digits that are the wall clock with which the ETL named it; the name orders the snapshots and is no stamp of ours.",
    (
        "web/dashboard/components/tech_radar_tab.py",
        "strptime",
        'ref_date = datetime.strptime(_week_start(snapshots[-1][0]), "%Y-%m-%d")',
    ): "SOURCE: the Monday of the newest snapshot, a key of week that _week_start() wrote from a clock of the process; a day carries no zone, and it is not read from a file.",
    (
        "web/dashboard/components/valencia_events_new_tab.py",
        "fromisoformat",
        'return datetime.fromisoformat(text.split("[")[0].replace("Z", "+00:00"))',
    ): "SOURCE: the time of an event of València as its file prints it; a timestamp without its zone is the wall clock there, which read_stamp() would take for UTC, and _aware() gives it its zone.",
    (
        "web/dashboard/utils.py",
        "strptime",
        "dt = datetime.strptime(date_str, fmt)",
    ): "SOURCE: a date in one of the formats of the sources, tried after ISO was refused, such as 30/11/2026 or Nov 30, 2026; these are no stamps of ours, and the next line gives the answer the zone of UTC when the format left none.",
    # --- the ETL packages: read one by one (T-460); an entry still UNREAD is one that no wave has read yet -----------------
    # etl/adhd
    (
        "etl/adhd/adhd_publications_etl.py",
        "strptime",
        'dt = datetime.strptime(f"{day} {month} {year}", "%d %b %Y")',
    ): "SOURCE: PubDate of an article of the PubMed feed, its day, month and year as the XML prints them, read for the day the record says it was published; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/adhd/adhd_publications_etl.py",
        "strptime",
        'dt = datetime.strptime(f"01 {month} {year}", "%d %b %Y")',
    ): "SOURCE: PubDate of an article of the PubMed feed that names a month and no day: the first of that month, read for the day the record says it was published; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    # etl/analytics
    (
        "etl/analytics/weekly_digest_etl.py",
        "timestamp",
        "cutoff = now.timestamp() - LOOKBACK_DAYS * 86400",
    ): "OURS: the epoch of the clock of the module, made aware by _now_in_utc(), less the days of the window; it is taken from that clock and no date is read by hand.",
    (
        "etl/analytics/weekly_digest_etl.py",
        "strptime",
        'event_time = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=UTC).timestamp()  # named in UTC (T-334)',
    ): "SOURCE: the name of a file of event of the courses watcher, fourteen digits that are the wall clock of UTC at which the watcher wrote it; the name of a file is no stamp of ours, and the zone is given on the line.",
    (
        "etl/analytics/weekly_digest_etl.py",
        "timestamp",
        'event_time = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=UTC).timestamp()  # named in UTC (T-334)',
    ): "OURS: the epoch of the moment the line builds from the name of the file with the zone of UTC; no other date is read by hand.",
    (
        "etl/analytics/weekly_digest_etl.py",
        "timestamp",
        "if event_time >= now.timestamp() - LOOKBACK_DAYS * 86400:",
    ): "OURS: the epoch of the clock of the module, made aware by _now_in_utc(), less the days of the window, against which an event is counted; no date is read by hand.",
    # etl/arxiv
    (
        "etl/arxiv/hf_daily_papers_etl.py",
        "fromisoformat",
        "checked_ts = in_utc(datetime.fromisoformat(str(checked_at))).timestamp()",
    ): "OURS: when the citations of a paper were last checked, which _cache_entry_is_fresh() reads from the cache; in_utc() gives a stamp without its zone the zone of UTC before its epoch is taken, so one instant reads the same with Z, with an offset and without a zone.",
    (
        "etl/arxiv/hf_daily_papers_etl.py",
        "timestamp",
        "checked_ts = in_utc(datetime.fromisoformat(str(checked_at))).timestamp()",
    ): "OURS: the epoch of the stamp of the line, when the citations of a paper were last checked, taken after in_utc() gave it the zone of UTC or kept the one it names; the three shapes of one instant give one epoch.",
    (
        "etl/arxiv/hf_daily_papers_etl.py",
        "timestamp",
        "now_ts = now_ts if now_ts is not None else datetime.now(UTC).timestamp()",
    ): "OURS: the epoch of the clock of the process, read with the zone of UTC, from which the cache of the citations counts its week; the line reads no date by hand.",
    # etl/base.py and the script at the root of etl/
    (
        "etl/base.py",
        "timestamp",
        "cutoff = in_utc(utc_now()).timestamp() - (days * 86400)",
    ): "OURS: the epoch of the cutoff of the retention purge, taken from the clock of the process and from no date read by hand; utc_now() is the clock of UTC without its zone and in_utc() names it there before timestamp(), which would take a value without its zone for the time of the machine (T-409).",
    (
        "etl/youtube_shorts_ocr_etl.py",
        "strptime",
        'dt = datetime.strptime(upload_date, "%Y%m%d")',
    ): "SOURCE: the upload date of a short, which yt-dlp gives in its listing as eight digits, YYYYMMDD; the line is read in the loop over that listing, and no stamp of ours reaches it.",
    # etl/courses
    (
        "etl/courses/aws_skill_builder_etl.py",
        "fromisoformat",
        "first_detected_at=datetime.fromisoformat(detected_at) if detected_at else now,",
    ): "OURS: when a course was first detected, read from the previous file by its address and handed to first_detected_at, a field of the model that takes a stamp of any shape to its instant in UTC; a course read again keeps its instant with Z, with an offset and without a zone.",
    (
        "etl/courses/gcp_skills_boost_etl.py",
        "fromisoformat",
        "first_detected_at=datetime.fromisoformat(detected_at) if detected_at else now,",
    ): "OURS: when a course was first detected, read from the previous file by its address and handed to first_detected_at, a field of the model that takes a stamp of any shape to its instant in UTC; a course read again keeps its instant with Z, with an offset and without a zone.",
    (
        "etl/courses/ms_applied_skills_etl.py",
        "fromisoformat",
        "first_detected = datetime.datetime.fromisoformat(self.previous_state[url])",
    ): "OURS: when a credential was first detected, read from the previous file by its address and handed to first_detected_at, a field of the model that takes a stamp of any shape to its instant in UTC, or to the clock of the run when the text names no moment; a credential read again keeps its instant with Z, with an offset and without a zone.",
    (
        "etl/courses/ms_applied_skills_etl.py",
        "fromisoformat",
        "published_date = datetime.datetime.fromisoformat(last_modified_str)",
    ): "SOURCE: the date the catalog of Microsoft Learn gives for the last change of a credential, last_modified, an ISO 8601 date-time; it is read from the answer of the catalog, and no stamp of ours reaches the line.",
    (
        "etl/courses/udemy_spreadsheet_etl.py",
        "strptime",
        'scraped_at = datetime.strptime(str(date_added).strip(), "%Y-%m-%d")',
    ): "SOURCE: the day a course was added to the spreadsheet, its column Date Added, as a day in one of the two ways the sheet writes it, YYYY-MM-DD or MM/DD/YYYY; a day carries no zone, and no stamp of ours reaches the line.",
    (
        "etl/courses/udemy_spreadsheet_etl.py",
        "strptime",
        'scraped_at = datetime.strptime(str(date_added).strip(), "%m/%d/%Y")',
    ): "SOURCE: the day a course was added to the spreadsheet, its column Date Added, as a day in the second of the two ways the sheet writes it, MM/DD/YYYY, after the first refused it; a day carries no zone, and no stamp of ours reaches the line.",
    # etl/expanded
    (
        "etl/expanded/github_analytics_etl.py",
        "fromisoformat",
        "return datetime.fromisoformat(date_str)",
    ): "SOURCE: the dates the site gives a repository, created_at, updated_at and pushed_at, as ISO 8601 texts with a Z; _parse_date() is called on the answer of the request alone, and no stamp of ours reaches the line.",
    (
        "etl/expanded/hashnode_etl.py",
        "fromisoformat",
        'published_at = datetime.fromisoformat(raw["publishedAt"].replace("Z", "+00:00"))',
    ): "SOURCE: the publication date of a post, publishedAt, which the GraphQL answer of the site gives as an ISO 8601 date-time with a Z; it is read in _transform_post() from that answer, and no stamp of ours reaches the line.",
    (
        "etl/expanded/hashnode_etl.py",
        "fromisoformat",
        'updated_at = datetime.fromisoformat(raw["updatedAt"].replace("Z", "+00:00"))',
    ): "SOURCE: the date a post was last changed, updatedAt, which the GraphQL answer of the site gives as an ISO 8601 date-time with a Z; it is read in _transform_post() from that answer, and no stamp of ours reaches the line.",
    (
        "etl/expanded/newsapi_etl.py",
        "fromisoformat",
        "published_at = datetime.fromisoformat(published_at_str)",
    ): "SOURCE: the publication date of an article, publishedAt, which the answer of the news API gives as an ISO 8601 date-time with a Z, turned into an offset by the line above; it is read in _transform_article() from that answer, and no stamp of ours reaches the line.",
    (
        "etl/expanded/openalex_etl.py",
        "fromisoformat",
        'publication_date = datetime.fromisoformat(created_date.replace("Z", "+00:00"))',
    ): "SOURCE: the day a work was created, created_date, which the answer of OpenAlex gives as an ISO 8601 date; it is read in the transformation of one work, and no stamp of ours reaches the line.",
    (
        "etl/expanded/package_registry_etl.py",
        "fromisoformat",
        "return datetime.fromisoformat(date_str)",
    ): "SOURCE: the dates the registry gives a package, created_at, updated_at and published_at, as ISO 8601 texts with a Z; _parse_date() is called on the answer of the request alone, and no stamp of ours reaches the line.",
    (
        "etl/expanded/stackexchange_etl.py",
        "fromisoformat",
        'return datetime.fromisoformat(date_str.replace("Z", "+00:00"))',
    ): "SOURCE: creation_date and last_activity_date of a question as the API gives them, a Unix time in the answers so far (the line before takes it with the zone of UTC) and an ISO 8601 date otherwise; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    # etl/games
    (
        "etl/games/games_get_deals.py",
        "strptime",
        'pub_date = datetime.strptime(pub_date_str, "%a, %d %b %Y %H:%M:%S %z") if pub_date_str else None',
    ): "SOURCE: the publication date of an entry of the deals feed or of the bundles feed, which the RSS feed writes as RFC 2822 with its offset; the line is read in the loop over the entries, and no stamp of ours reaches it.",
    (
        "etl/games/games_get_deals.py",
        "strptime",
        'published = datetime.strptime(published_str, "%a, %d %b %Y %H:%M:%S %z") if published_str else None',
    ): "SOURCE: the publication date of a giveaway, which the RSS feed writes as RFC 2822 with its offset; it is read from an entry of the feed, and no stamp of ours reaches the line.",
    (
        "etl/games/games_get_deals.py",
        "strptime",
        'expires = datetime.strptime(expires_str, "%a, %d %b %Y %H:%M:%S %z") if expires_str else None',
    ): "SOURCE: the day a giveaway ends, cut from the text of its entry after the words that say it expires, as RFC 2822 with its offset; it is the date of the source, and no stamp of ours reaches the line.",
    (
        "etl/games/games_get_humblebundles.py",
        "fromisoformat",
        'return utc_stamp(datetime.fromisoformat(value.strip().replace("Z", "+00:00")))',
    ): "SOURCE: the end date of a bundle, which the page embeds in its data for each tile, as an ISO 8601 date-time; a date that names no zone is taken as UTC by utc_stamp(), and no stamp of ours reaches the line.",
    (
        "etl/games/games_get_humblebundles.py",
        "fromisoformat",
        "end_date = datetime.fromisoformat(date_val).isoformat()",
    ): "SOURCE: the end date of a bundle, an ISO 8601 text among the data a page embeds, read on the branch after the one that reads the same field as an epoch with the zone of UTC; the date is the page's, and no stamp of ours reaches the line.",
    # etl/github
    (
        "etl/github/stack_eol_etl.py",
        "fromisoformat",
        "return date.fromisoformat(value)",
    ): "SOURCE: a day of the end-of-life calendar of a product, YYYY-MM-DD, which the answer of the source gives for each cycle; a day carries no zone, and no stamp of ours reaches the line.",
    (
        "etl/github/stack_eol_etl.py",
        "fromisoformat",
        'dates = [date.fromisoformat(c["eol"]) for c in cycles if c.get("eol")]',
    ): "SOURCE: the day of the nearest end of life, read back from the cycles that parse_iso_date() normalized in the same run from the answer of the source; the text is a day, YYYY-MM-DD, and no stamp of ours reaches the line.",
    (
        "etl/github/trendshift_etl.py",
        "fromisoformat",
        'parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))',
    ): "OURS: the first sighting of a repository, which load_first_seen() reads from the previous files, and the dates the source gives a repository and the start of its period; a value without its zone leaves _datetime_or_none() with the zone of UTC and one with an offset keeps its instant, so a sighting reads the same with Z, with an offset and without a zone, and min() compares aware moments only.",
    # etl/goldigging
    (
        "etl/goldigging/epic_free_games_etl.py",
        "fromisoformat",
        'moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))',
    ): "SOURCE: the dates an offer of the mirror starts and ends, startsAt, endsAt and publishedAt, as ISO 8601 texts with a Z; _utc_iso() is called on one offer of the answer, and no stamp of ours reaches the line.",
    (
        "etl/goldigging/epic_free_games_etl.py",
        "fromisoformat",
        'return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M UTC")',
    ): "SOURCE: the end date of an offer, read back from the text _utc_iso() built in the same run from the date of the mirror, always in UTC with its offset; the line only lays it out for the «Fecha» column, and no stamp of ours reaches it.",
    (
        "etl/goldigging/goldigging_pluralsight_courses.py",
        "fromisoformat",
        'item["published_date"] = datetime.fromisoformat(item["published_date"].replace("Z", "+00:00"))',
    ): "SOURCE: the publication date of a course, published_date, as the listing gives it, an ISO 8601 text with a Z or without a zone; the line is read in transform() from the listing, and no stamp of ours reaches it.",
    (
        "etl/goldigging/goldigging_youtube_posts.py",
        "strptime",
        'published_at = datetime.strptime(upload_date, "%Y%m%d").isoformat() + "Z"',
    ): "SOURCE: the upload date of a video, which the listing of the channel gives as eight digits, YYYYMMDD; the line reads that listing and appends a Z, and no stamp of ours reaches it.",
    (
        "etl/goldigging/goldigging_youtube_posts.py",
        "fromisoformat",
        'moment = datetime.fromisoformat(stamp.strip().replace("Z", "+00:00"))',
    ): "OURS: when a theme of channels was last fetched, which theme_is_due() and run_order() read from the state file; a stamp without its zone is taken as UTC and one with an offset is turned into UTC, so one instant reads the same with Z, with an offset and without a zone.",
    ("etl/goldigging/gumroad_scraper_etl.py", "fromisoformat", 'item["fetched_at"] = datetime.fromisoformat(item["fetched_at"].replace("Z", "+00:00"))'): UNREAD_WHY,
    ("etl/goldigging/gumroad_scraper_etl.py", "fromisoformat", 'item["parsed_at"] = datetime.fromisoformat(item["parsed_at"].replace("Z", "+00:00"))'): UNREAD_WHY,
    (
        "etl/goldigging/humble_books_etl.py",
        "fromisoformat",
        "return datetime.fromisoformat(value) if value else None",
    ): "SOURCE: the dates a bundle of books starts and ends, which the page prints in the data-start-date and data-end-date of its cards, as ISO 8601 dates; a day carries no zone, and no stamp of ours reaches the line.",
    # etl/intelligence
    (
        "etl/intelligence/lesswrong_etl.py",
        "fromisoformat",
        'dt = datetime.fromisoformat(published_str.replace("Z", "+00:00"))',
    ): "SOURCE: the publication date of a post, which the GraphQL answer of the site gives as postedAt, an ISO 8601 date-time with a Z; it is read in the loop over that answer, and no stamp of ours reaches the line.",
    # etl/news (the package has its own guards for what its scripts write; none read what they read)
    (
        "etl/news/_feed.py",
        "fromisoformat",
        "return datetime.fromisoformat(published_raw).isoformat()",
    ): "SOURCE: the publication date of an entry as its feed wrote it, published, which published_date() reads for two feeds of the family: ISO 8601 with an offset in the first branch, and a date without an offset, or ending in Z, in the last; it becomes the date of the entry, and no stamp of ours reaches the line.",
    (
        "etl/news/_feed.py",
        "strptime",
        "return datetime.strptime(utc_name_as_offset(published_raw), RFC_2822).isoformat()",
    ): "SOURCE: the publication date of an entry as an RSS feed wrote it, RFC 2822 (Sat, 05 Dec 2026 10:00:00 GMT), with a zone name that means UTC written as +00:00 so that the date keeps its zone; the date of the entry, and no stamp of ours reaches the line.",
    (
        "etl/news/_feed.py",
        "strptime",
        'return datetime.strptime(published_raw, "%a, %d %b %Y %H:%M:%S %Z").isoformat()',
    ): "SOURCE: the publication date of an entry as an RSS feed wrote it, RFC 2822 with a zone name that the format before did not read, read here through %Z, which drops the zone; the date of the entry, and no stamp of ours reaches the line.",
    (
        "etl/news/microsiervos_etl.py",
        "strptime",
        'dt = datetime.strptime(utc_name_as_offset(date_str), "%a, %d %b %Y %H:%M:%S %z")',
    ): "SOURCE: published of an entry of the feed, an RSS date in RFC 2822 with its offset (a zone name that means UTC is written as +00:00 first), which parse_date() reads into UTC; a date of the source on its way into the file.",
    (
        "etl/news/news_get_arstechnica.py",
        "strptime",
        'return datetime.strptime(date_str, "%a, %d %b %Y %H:%M:%S %z").isoformat()',
    ): "SOURCE: published of an entry of the feed, an RSS date in RFC 2822 with its offset, which _parse_date() reads into the date of the entry; a date of the source on its way into the file.",
    (
        "etl/news/news_get_arstechnica.py",
        "fromisoformat",
        'return datetime.fromisoformat(date_str.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published of an entry of the feed when it is ISO 8601 and not RFC 2822, with Z written as +00:00 first; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_azure_blog.py",
        "strptime",
        "return datetime.strptime(offset_form, fmt).isoformat()",
    ): "SOURCE: published of an entry of the feed, an RSS date in RFC 2822 with its offset or with a zone name, read in one of two formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_azure_blog.py",
        "fromisoformat",
        'return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published of an entry of the feed when it is ISO 8601 and not RFC 2822, with a zone name that means UTC written as an offset first; a date of the source on its way into the file.",
    (
        "etl/news/news_get_cloud_updates.py",
        "fromisoformat",
        "return datetime.fromisoformat(text).isoformat()",
    ): "SOURCE: published of an entry of one of the three feeds of the module, read as ISO 8601 first; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_cloud_updates.py",
        "strptime",
        "return datetime.strptime(text, fmt).isoformat()",
    ): "SOURCE: published of an entry of one of the three feeds of the module, an RSS date or an ISO date read in one of three formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_google_ai_blog.py",
        "fromisoformat",
        "return datetime.fromisoformat(date_str).isoformat()",
    ): "SOURCE: published or updated of an entry of the feed, ISO 8601 as Atom writes it, with Z written as +00:00 first; a date of the source on its way into the file.",
    (
        "etl/news/news_get_google_ai_blog.py",
        "strptime",
        "return datetime.strptime(utc_name_as_offset(date_str), fmt).isoformat()",
    ): "SOURCE: published or updated of an entry of the feed when it is an RSS date in RFC 2822 and not ISO 8601; a date of the source on its way into the file.",
    (
        "etl/news/news_get_hackernews_ask.py",
        "fromisoformat",
        'created_at = datetime.fromisoformat(created_at_str.replace("Z", "+00:00"))',
    ): "SOURCE: created_at of an Ask HN post as the search of the site gives it, ISO 8601 with Z; it gives the age of the post, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_indiehackers.py",
        "fromisoformat",
        'parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))',
    ): "SOURCE: the instant in the data-t attribute of the time link of a story card, as the scraped page carries it, ISO 8601 with Z; _published_iso() turns it into the publication date of the post.",
    (
        "etl/news/news_get_lemmy.py",
        "strptime",
        "return datetime.strptime(offset_form, fmt).isoformat()",
    ): "SOURCE: published of an entry of the community feeds, an RSS date in RFC 2822 with its offset or with a zone name, read in one of two formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_lemmy.py",
        "fromisoformat",
        'return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published of an entry of the community feeds when it is ISO 8601 and not RFC 2822; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_lobsters.py",
        "strptime",
        'return datetime.strptime(date_str, "%a, %d %b %Y %H:%M:%S %z").isoformat()',
    ): "SOURCE: published of an entry of the feed, an RSS date in RFC 2822 with its offset, which _parse_date() reads into the date of the entry; a date of the source on its way into the file.",
    (
        "etl/news/news_get_lobsters.py",
        "fromisoformat",
        'return datetime.fromisoformat(date_str.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published of an entry of the feed when it is ISO 8601 and not RFC 2822, with Z written as +00:00 first; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_mit_techreview.py",
        "strptime",
        "return datetime.strptime(offset_form, fmt).isoformat()",
    ): "SOURCE: published of an entry of the feed, an RSS date in RFC 2822 with its offset or with a zone name, read in one of two formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_mit_techreview.py",
        "fromisoformat",
        'return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published of an entry of the feed when it is ISO 8601 and not RFC 2822; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_newsapi.py",
        "fromisoformat",
        "published_at_dt = datetime.fromisoformat(published_at_str)",
    ): "SOURCE: publishedAt of an article as the answer of NewsAPI gives it, ISO 8601 with Z, written as +00:00 by the line above; it is read from that answer, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_phoronix.py",
        "strptime",
        "return datetime.strptime(offset_form, fmt).isoformat()",
    ): "SOURCE: published of an entry of the feed, an RSS date in RFC 2822 with its offset or with a zone name, read in one of two formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_phoronix.py",
        "fromisoformat",
        'return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published of an entry of the feed when it is ISO 8601 and not RFC 2822; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_producthunt_radar.py",
        "strptime",
        "return datetime.strptime(offset_form, fmt).isoformat()",
    ): "SOURCE: published or updated of an entry of the feed, an RSS date in RFC 2822 with its offset or with a zone name, read in one of two formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_producthunt_radar.py",
        "fromisoformat",
        'return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published or updated of an entry of the feed when it is ISO 8601, as Atom writes it, and not RFC 2822; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_selfhosted.py",
        "strptime",
        "return datetime.strptime(offset_form, fmt).isoformat()",
    ): "SOURCE: published of an entry of the feeds of the platforms the module reads, an RSS date in RFC 2822 with its offset or with a zone name, read in one of two formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_selfhosted.py",
        "fromisoformat",
        'return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published of an entry of the feeds of the platforms the module reads when it is ISO 8601 and not RFC 2822; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_spanish_tech.py",
        "fromisoformat",
        "return datetime.fromisoformat(text).isoformat()",
    ): "SOURCE: published of an entry of one of the four feeds of the module, read as ISO 8601 first; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_spanish_tech.py",
        "strptime",
        "return datetime.strptime(text, fmt).isoformat()",
    ): "SOURCE: published of an entry of one of the four feeds of the module, an RSS date or an ISO date read in one of three formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_sth.py",
        "strptime",
        "return datetime.strptime(offset_form, fmt).isoformat()",
    ): "SOURCE: published of an entry of the feed, an RSS date in RFC 2822 with its offset or with a zone name, read in one of two formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_sth.py",
        "fromisoformat",
        'return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published of an entry of the feed when it is ISO 8601 and not RFC 2822; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_unraid_forums.py",
        "strptime",
        "return datetime.strptime(offset_form, fmt).isoformat()",
    ): "SOURCE: published of an entry of a feed of the forums the module reads, an RSS date in RFC 2822 with its offset or with a zone name, read in one of two formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_unraid_forums.py",
        "fromisoformat",
        'return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published of an entry of a feed of the forums the module reads when it is ISO 8601 and not RFC 2822; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_valencia_local.py",
        "fromisoformat",
        "return datetime.fromisoformat(text).isoformat()",
    ): "SOURCE: published of an entry of one of the local feeds of the module, read as ISO 8601 first; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_valencia_local.py",
        "strptime",
        "return datetime.strptime(text, fmt).isoformat()",
    ): "SOURCE: published of an entry of one of the local feeds of the module, an RSS date or an ISO date read in one of three formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_verge_ai.py",
        "strptime",
        "return datetime.strptime(offset_form, fmt).isoformat()",
    ): "SOURCE: published of an entry of the feed, an RSS date in RFC 2822 with its offset or with a zone name, read in one of two formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_verge_ai.py",
        "fromisoformat",
        'return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published of an entry of the feed when it is ISO 8601 and not RFC 2822; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_wired.py",
        "strptime",
        "return datetime.strptime(offset_form, fmt).isoformat()",
    ): "SOURCE: published of an entry of the feed, an RSS date in RFC 2822 with its offset or with a zone name, read in one of two formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_wired.py",
        "fromisoformat",
        'return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published of an entry of the feed when it is ISO 8601 and not RFC 2822; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/news_get_xataka.py",
        "strptime",
        "return datetime.strptime(offset_form, fmt).isoformat()",
    ): "SOURCE: published of an entry of the feed, an RSS date in RFC 2822 with its offset or with a zone name, read in one of two formats; a date of the source on its way into the file.",
    (
        "etl/news/news_get_xataka.py",
        "fromisoformat",
        'return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: published of an entry of the feed when it is ISO 8601 and not RFC 2822; a date of the source on its way into the file, and no stamp of ours reaches the line.",
    (
        "etl/news/valencia_events/dates.py",
        "fromisoformat",
        'moment = datetime.fromisoformat(raw.split("[")[0].replace("Z", "+00:00"))',
    ): "SOURCE: a start time of an event as a source carries it, a full ISO timestamp that Meetup gives in UTC (a zone name in brackets is dropped first), which _madrid_calendar_date() reads for the calendar day it has in Valencia; it comes through to_iso_date() from the raw record of a source.",
    (
        "etl/news/valencia_events/dates.py",
        "fromisoformat",
        'moment = datetime.fromisoformat(text.replace("Z", "+00:00"))',
    ): "SOURCE: a full ISO timestamp that a source gives an event (the start and end of Meetup, the date_text), which parse_moment() reads with the zone it carries and moves to the clock of Madrid at its instant; a value without its zone is refused (None), never read as the clock of the machine. The same line in parse_local_moment() reads a timestamp of a source without its zone as the wall clock of Valencia, and one with a zone at its instant. The stamps of the state file (first_detected_at, last_seen_at) are read by parse_stamp() through read_stamp(): no stamp of ours reaches either line.",
    (
        "etl/news/valencia_events/dates.py",
        "fromisoformat",
        "return date.fromisoformat(iso)",
    ): "SOURCE: the start or end day of an event, YYYY-MM-DD as to_iso_date() normalised it from the date a source prints; a day carries neither a clock nor a zone, and no stamp of ours reaches the line.",
    (
        "etl/news/valencia_events/sources/ayuntamiento.py",
        "fromisoformat",
        "return date.fromisoformat(text) if text else None",
    ): "SOURCE: startDateSort of an entry of the agenda, a day in YYYY-MM-DD by which the source sorts its entries; a day carries neither a clock nor a zone, and no stamp of ours reaches the line.",
    (
        "etl/news/valencia_events/sources/filmoteca.py",
        "fromisoformat",
        "return date.fromisoformat(match.group(1))",
    ): "SOURCE: the day at the end of the path of the ticket link of a screening, YYYY-MM-DD, which _ticket_date() takes for the day of the screening; a day of a source, and no stamp of ours reaches the line.",
    # etl/opensource, etl/price_watch, etl/security, etl/skills_mcp
    (
        "etl/opensource/opensource_projects_etl.py",
        "fromisoformat",
        'return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))',
    ): "OURS: when GitHub was last asked about a repository and the date of its post, which _naive_utc_text() reads from the file next to the naive clock of the module: one with a zone is taken to UTC and one without is kept, so one instant reads the same with Z, with an offset and without a zone; _site_clock() reads a date of the site on the clock of Madrid.",
    (
        "etl/price_watch/state.py",
        "fromisoformat",
        "return _utc(datetime.fromisoformat(str(stamp)))",
    ): "OURS: when a platform of a product was last read, which is_due() reads from the state file; _utc() gives a stamp without its zone the zone of UTC and turns one with an offset into UTC, so the day of a reading is the same with Z, with an offset and without a zone.",
    (
        "etl/security/security_feeds_etl.py",
        "strptime",
        "return datetime.strptime(published_raw, fmt).isoformat()",
    ): "SOURCE: the publication date of an entry of a security feed, which an RSS feed writes as RFC 2822, with its zone as an offset or as a name; _parse_date() is called on the date of the feed alone, and no stamp of ours reaches the line.",
    (
        "etl/security/security_feeds_etl.py",
        "fromisoformat",
        'return datetime.fromisoformat(published_raw.replace("Z", "+00:00")).isoformat()',
    ): "SOURCE: the publication date of an entry of a security feed in ISO 8601, tried after the two formats of RFC 2822 refused it; the line reads the date of the feed alone, and no stamp of ours reaches it.",
    (
        "etl/skills_mcp/common.py",
        "fromisoformat",
        'parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))',
    ): "OURS: the first sighting of an item, which load_first_seen() reads from the previous files, and the dates the sources give a server or a repository; a value without its zone leaves datetime_or_none() with the zone of UTC and one with an offset keeps its instant, so a sighting reads the same with Z, with an offset and without a zone, and min() compares aware moments only.",
    # etl/spanish_public_aid, etl/stl
    (
        "etl/spanish_public_aid/_portal_base.py",
        "strptime",
        "return datetime.strptime(text, fmt).date()",
    ): "SOURCE: a date of the BDNS as its payloads and its queries print it, a day in one of three ways, read for the day of a call or of a concession; only the day is kept, a day carries neither a clock nor a zone, and no stamp of ours reaches the line.",
    (
        "etl/spanish_public_aid/godella_ayudas_etl.py",
        "strptime",
        "return datetime.strptime(text, fmt).date()",
    ): "SOURCE: a date of the API of Godella as it mixes them, a day alone or a day with a clock, read for the day of a call; only the day is kept, and no stamp of ours reaches the line.",
    (
        "etl/spanish_public_aid/gva_subvenciones_etl.py",
        "strptime",
        "return datetime.strptime(text[:10], fmt).date()",
    ): "SOURCE: a date of the export of GVA Oberta as it prints it, a day in the CSV or in the HTML, read for the day of a concession; only the day is kept, and no stamp of ours reaches the line.",
    (
        "etl/stl/common.py",
        "fromisoformat",
        'parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))',
    ): "OURS: the first sighting of a model, which load_first_seen() reads from the previous files, and the publication date the site gives a model; a value without its zone leaves as_datetime() with the zone of UTC and one with an offset keeps its instant, so a sighting reads the same with Z, with an offset and without a zone, and min() compares aware moments only.",
}
