"""Unit tests for the two cloud-course ETLs (T-146 AWS Skill Builder, T-147 GCP Skills Boost).

Nothing here touches the network: the page fetchers are stubbed and every
BaseETL write goes to a temporary project root. The shapes of the fixtures
reproduce what the two sites answered on 2026-11-27.
"""

import html
import json
import logging
import urllib.error
from datetime import UTC, datetime
from pathlib import Path

import pytest

from src.config.settings import get_settings
from src.etl.base import ETLError  # What BaseETL.run() raises once a stage has used its retries
from src.etl.courses import aws_skill_builder_etl as aws
from src.etl.courses import gcp_skills_boost_etl as gcp
from src.exceptions.base import error_text
from src.models.course import AwsSkillBuilderModel
from Tests.etl import etl_log_types_support as s
from Tests.etl.clocks import madrid_clock, utc_clock

OLD_DETECTED = "2026-11-20T10:00:00+00:00"


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """Send every BaseETL write (data, checkpoints, circuit breaker, run summaries) to tmp_path instead of the real data/."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    yield


# --- GCP Skills Boost ---------------------------------------------------------------------------


def _gcp_item(item_id, title, item_type="lab"):
    return {"type": item_type, "title": title, "description": f"About {title}", "path": f"/focuses/{item_id}?catalog_rank=%7B%22rank%22%3A{item_id}%7D&parent=catalog", "duration": "1 hour", "level": "introductory"}


def _gcp_pages(default_pages, spanish_pages):
    """A page fetcher keyed by (page, locale) that records the calls it gets."""
    calls = []

    def fetch(page, locale=None):
        calls.append((page, locale))
        pages = spanish_pages if locale == "es" else default_pages
        return pages[page - 1] if page <= len(pages) else None

    return fetch, calls


def test_catalog_path_drops_the_ranking_query():
    path = gcp.catalog_path("/focuses/134707?catalog_rank=%7B%22rank%22%3A1%7D&parent=catalog")

    assert path == "/focuses/134707"
    assert gcp.catalog_path(None) == ""


def test_extract_walks_every_page_in_english_and_again_in_spanish(monkeypatch):
    default = [[_gcp_item(i, f"Lab {i}") for i in range(200)], [_gcp_item(i, f"Course {i}", "course") for i in range(200, 250)]]
    spanish = [[_gcp_item(i, "Laboratorio 1" if i == 1 else f"Lab {i}") for i in range(200)], [_gcp_item(i, f"Course {i}", "course") for i in range(200, 250)]]
    fetch, calls = _gcp_pages(default, spanish)
    monkeypatch.setattr(gcp.time, "sleep", lambda seconds: None)
    etl = gcp.GcpSkillsBoostETL(name="gcp_test")
    monkeypatch.setattr(etl, "_fetch_page", fetch)

    items = etl.extract()

    assert len(items) == 250
    assert calls == [(1, None), (2, None), (1, "es"), (2, "es")]  # a short page is the last one: no request past it
    assert items[1]["title_es"] == "Laboratorio 1" and items[2]["title_es"] == "Lab 2"


def test_extract_stops_when_the_site_answers_something_that_is_not_a_list(monkeypatch):
    fetch, calls = _gcp_pages([[_gcp_item(i, f"Lab {i}") for i in range(gcp.PER_PAGE)]], [[_gcp_item(i, f"Lab {i}") for i in range(gcp.PER_PAGE)]])
    monkeypatch.setattr(gcp.time, "sleep", lambda seconds: None)
    etl = gcp.GcpSkillsBoostETL(name="gcp_test")
    monkeypatch.setattr(etl, "_fetch_page", fetch)

    assert len(etl.extract()) == gcp.PER_PAGE
    assert calls == [(1, None), (2, None), (1, "es"), (2, "es")]  # page 2 is `{"data": []}` for both locales


def test_extract_fails_loudly_when_the_first_page_is_not_a_list(monkeypatch):
    etl = gcp.GcpSkillsBoostETL(name="gcp_test")
    monkeypatch.setattr(etl, "_fetch_page", lambda page, locale=None: None)

    with pytest.raises(ValueError, match="did not answer a catalog list"):
        etl.extract()


def test_transform_builds_one_record_per_path_and_keeps_the_old_detection_dates(tmp_path):
    previous = [{"url": "https://partner.skills.google/focuses/1?catalog_rank=%7B%22rank%22%3A1%7D&parent=catalog", "first_detected_at": OLD_DETECTED}, {"url": "https://partner.skills.google/focuses/9?catalog_rank=%7B%22rank%22%3A9%7D&parent=catalog", "first_detected_at": OLD_DETECTED}]
    courses_file = tmp_path / "data" / "courses" / "gcp_skills_boost.json"
    courses_file.parent.mkdir(parents=True)
    courses_file.write_text(json.dumps(previous), encoding="utf-8")
    etl = gcp.GcpSkillsBoostETL(name="gcp_test")
    assert etl.courses_file == courses_file  # the project root of the settings, not the working directory
    items = [_gcp_item(1, "Create a VPC using Cloud Shell"), dict(_gcp_item(1, "Create a VPC using Cloud Shell")), _gcp_item(2, "Translated lab"), {"type": "lab", "title": "No path"}]
    items[2]["title_es"] = "Laboratorio traducido"

    records = {record["url"]: record for record in etl.transform(items)}

    assert list(records) == ["https://partner.skills.google/focuses/1", "https://partner.skills.google/focuses/2"]  # no query string, no duplicate, nothing without a path
    assert records["https://partner.skills.google/focuses/1"]["first_detected_at"].startswith("2026-11-20T10:00:00")  # kept although the old URL carried the query
    assert records["https://partner.skills.google/focuses/2"]["first_detected_at"][:4] >= "2026"
    assert records["https://partner.skills.google/focuses/1"]["language"] == "en"
    assert records["https://partner.skills.google/focuses/2"]["language"] == "en+es"
    assert records["https://partner.skills.google/focuses/2"]["course_type"] == "lab"


def test_transform_fails_when_no_item_has_a_title_and_a_path():
    etl = gcp.GcpSkillsBoostETL(name="gcp_test")

    with pytest.raises(ValueError, match="catalog format changed"):
        etl.transform([{"type": "lab"}])


def test_run_leaves_the_previous_file_alone_when_nothing_comes_back(monkeypatch, tmp_path):
    courses_file = tmp_path / "data" / "courses" / "gcp_skills_boost.json"
    courses_file.parent.mkdir(parents=True)
    courses_file.write_text('[{"title": "Kept"}]', encoding="utf-8")
    monkeypatch.setattr(gcp.time, "sleep", lambda seconds: None)
    etl = gcp.GcpSkillsBoostETL(name="gcp_test")
    monkeypatch.setattr(etl, "_fetch_page", lambda page, locale=None: [])

    etl.run()

    assert courses_file.read_text(encoding="utf-8") == '[{"title": "Kept"}]'


# --- AWS Skill Builder on Class Central -----------------------------------------------------------


def _course(course_id, name, slug=None, level="beginner", free=True, ratings=0, average=None, subject="AI", spans=("1 hour", "Self-Paced")):
    return {"id": course_id, "name": name, "slug": slug or f"course-{course_id}", "level": level, "free": free, "ratings": ratings, "average": average, "subject": subject, "spans": spans}


def _listing(*courses):
    """A Class Central page: every course sits in one <li> and is linked three times with the same facts."""
    items = []
    for course in courses:
        props = html.escape(json.dumps({"course_name": course["name"], "course_id": course["id"], "course_level": course["level"], "course_language": "English", "course_provider": "AWS Skill Builder", "course_subject": course["subject"], "course_num_rating": course["ratings"], "course_avg_rating": course["average"], "course_is_free": course["free"]}), quote=True)
        links = "".join(f'<a class="link{i}" data-track-click="course_click" data-track-props="{props}" href="/course/{course["slug"]}">text</a>' for i in range(3))
        provider_link = '<a data-track-props=\'{"catalog_type":"institution","catalog_title":"Amazon Web Services"}\' href="/institution/aws">Amazon Web Services</a>'
        spans = "".join(f"<span>{text}</span>" for text in ("Add to list", *course["spans"]))
        items.append(f'<li class="course-list-course"><div>{provider_link}{links}<div>{spans}</div></div></li>')
    return f"<html><body><ul>{''.join(items)}</ul></body></html>"


def _aws_etl(monkeypatch, pages, sleep_log=None):
    """An AWS ETL whose page fetcher answers from `pages` (keyed by (lang, sort, page)) and records every call."""
    calls = []

    def fetch(lang, sort, page):
        calls.append((lang, sort, page))
        answer = pages[(lang, sort, page)]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(aws.time, "sleep", lambda seconds: sleep_log.append(seconds) if sleep_log is not None else None)
    etl = aws.AwsSkillBuilderETL(name="aws_test")
    monkeypatch.setattr(etl, "_fetch_page", fetch)
    return etl, calls


SPANISH_PAGE = _listing(_course(1, "Introducción a AWS"), _course(2, "Cómo usar Amazon Bedrock (Español LATAM)", spans=("2 hours", "No Longer Offered")))
ENGLISH_PAGE = _listing(_course(3, "Introduction to Blockchain", ratings=8, average=4.75, subject="R&D"), _course(4, "Amazon Bedrock Getting Started (Español LATAM)"), _course(5, "AWS SimuLearn: 데이터 레이크 보안"))


def test_parse_listing_reads_the_facts_embedded_in_each_course_link():
    courses = aws.parse_listing(ENGLISH_PAGE, "en")

    assert [course["title"] for course in courses] == ["Introduction to Blockchain", "Amazon Bedrock Getting Started (Español LATAM)", "AWS SimuLearn: 데이터 레이크 보안"]  # three links, one record
    first = courses[0]
    assert first["url"] == "https://www.classcentral.com/course/course-3"
    assert (first["level"], first["is_free"], first["rating"], first["rating_count"], first["subject"], first["duration"]) == ("Beginner", True, 4.75, 8, "R&D", "1 hour")
    assert first["no_longer_offered"] is False
    assert aws.parse_listing(SPANISH_PAGE, "es")[1]["no_longer_offered"] is True
    assert aws.parse_listing(SPANISH_PAGE, "es")[1]["duration"] == "2 hours"


@pytest.mark.parametrize(
    ("title", "language", "expected"),
    [
        ("Introduction to Blockchain", "en", True),
        ("Introducción a AWS", "es", True),
        ("Cómo usar Amazon Bedrock (Español LATAM)", "es", True),
        ("Cómo usar Amazon Bedrock (Español LATAM)", "en", False),  # tagged English by Class Central
        ("Introduction to Amazon Route 53 Resolver (Korean)", "en", False),
        ("Principes de base de PostgreSQL : architecture (Français)", "en", False),
        ("AWS SimuLearn: 데이터 레이크 보안", "en", False),
        ("AWS SimuLearn: スパイドローンの検出", "en", False),
        ("Curso de inglés para developers (Español de España)", "es", True),
        ("", "en", False),
    ],
)
def test_is_in_language_judges_the_title_not_the_tag(title, language, expected):
    assert aws.is_in_language(title, language) is expected


def test_extract_reads_two_pages_of_each_listing_with_pauses(monkeypatch):
    pages = {("spanish", "created-up", 1): SPANISH_PAGE, ("spanish", "created-up", 2): SPANISH_PAGE, ("english", "rating-up", 1): ENGLISH_PAGE, ("english", "rating-up", 2): ENGLISH_PAGE}
    sleeps = []
    etl, calls = _aws_etl(monkeypatch, pages, sleeps)

    courses = etl.extract()

    assert calls == [("spanish", "created-up", 1), ("spanish", "created-up", 2), ("english", "rating-up", 1), ("english", "rating-up", 2)]
    assert sleeps == [aws.REQUEST_DELAY_SECONDS] * 3  # a pause between requests, none after the last one
    assert len(courses) == 10 and {course["language"] for course in courses} == {"es", "en"}


def test_extract_stops_at_a_rate_limit_and_keeps_what_it_read(monkeypatch):
    pages = {("spanish", "created-up", 1): SPANISH_PAGE, ("spanish", "created-up", 2): SPANISH_PAGE, ("english", "rating-up", 1): aws.ClassCentralRateLimited("429")}
    etl, calls = _aws_etl(monkeypatch, pages)

    assert len(etl.extract()) == 4  # the two Spanish pages; the English listing is left for the next run
    assert len(calls) == 3


def test_extract_fails_when_no_page_could_be_read(monkeypatch):
    etl, _ = _aws_etl(monkeypatch, {("spanish", "created-up", 1): aws.ClassCentralRateLimited("429")})

    with pytest.raises(aws.ClassCentralRateLimited):
        etl.extract()


CUT = b'[{"title": "Kept from the run bef'  # cut where a run died while writing: not JSON


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


def test_aws_through_a_run_a_file_of_the_run_before_that_cannot_be_read_ends_the_run_with_error_and_writes_nothing(monkeypatch, caplog):
    """T-496. Both listings are read, and then the transform reads the file of the run before, which was cut where a run died. Until 2026-12-09 the transform answered an empty map for it, with a line of warning, and the run went on: the file was written again with the courses of this run alone, every course of the runs before was lost with its date of first detection, and the run ended well. The run ends with ``ETLError``: the file stays byte for byte."""
    pages = {("spanish", "created-up", 1): SPANISH_PAGE, ("spanish", "created-up", 2): SPANISH_PAGE, ("english", "rating-up", 1): ENGLISH_PAGE, ("english", "rating-up", 2): ENGLISH_PAGE}
    etl, calls = _aws_etl(monkeypatch, pages)
    etl.max_retries = 0  # one attempt of the stage, so nobody waits before a retry
    etl.courses_file.parent.mkdir(parents=True)
    etl.courses_file.write_bytes(CUT)
    reason = f"The file of the run before could not be read whole (JSONDecodeError: {_what_the_decoder_says(CUT.decode())}): the run ends here and leaves the file as it is"

    with caplog.at_level(logging.WARNING, logger=aws.logger.name):
        with pytest.raises(ETLError) as caught:
            etl.run()

    assert error_text(caught.value) == f"ETLError: ETL process 'aws_test' failed: ETLError: {reason}"
    assert etl.courses_file.read_bytes() == CUT  # the file of the run before, byte for byte: not what the run read alone
    assert len(calls) == 4  # both listings were read once before the transform failed
    assert s.loud(caplog, aws.logger.name) == [s.Said("ERROR", reason, False)]


def test_aws_a_rate_limit_on_the_first_page_is_named_in_the_summary_with_the_words_of_the_module(monkeypatch, tmp_path):
    """``ClassCentralRateLimited`` is built from the module's own words and chains nothing, so the summary of the run keeps them: which page and which listing. Chained to the request error, ``error_text`` would keep the class alone (T-410)."""

    def limited(request):
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, None)

    asked = _urlopen_that(monkeypatch, limited)
    etl = aws.AwsSkillBuilderETL(name="aws_test", max_retries=0)
    said = "ClassCentralRateLimited: Class Central rate-limited page 1 of the spanish listing (HTTP 429)."

    with pytest.raises(ETLError) as failed:
        etl.run()

    assert str(failed.value) == f"ETL process 'aws_test' failed: {said}" and len(asked) == 1
    summary = json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert summary["errors_detail"][0]["message"] == said
    assert KEY not in json.dumps(summary) and KEYED not in json.dumps(summary)


def test_extract_fails_when_the_first_page_lists_no_course(monkeypatch):
    etl, _ = _aws_etl(monkeypatch, {("spanish", "created-up", 1): "<html>Just a moment...</html>"})

    with pytest.raises(ValueError, match="listed no AWS Skill Builder course"):
        etl.extract()


def test_transform_adds_the_new_courses_to_the_earlier_ones_and_keeps_their_detection_dates(tmp_path):
    previous = [
        {"url": "https://www.classcentral.com/course/course-1", "title": "Introducción a AWS", "language": "es", "first_detected_at": OLD_DETECTED},
        {"url": "https://www.classcentral.com/course/course-old", "title": "A course of an earlier run", "language": "en", "first_detected_at": OLD_DETECTED},
        {"url": "https://www.classcentral.com/course/course-legacy", "title": "AWS SimuLearn: 엣지에서의 ETL", "first_detected_at": OLD_DETECTED},
    ]
    courses_file = tmp_path / "data" / "courses" / "aws_skill_builder.json"
    courses_file.parent.mkdir(parents=True)
    courses_file.write_text(json.dumps(previous), encoding="utf-8")
    etl = aws.AwsSkillBuilderETL(name="aws_test")
    assert etl.courses_file == courses_file
    read = aws.parse_listing(SPANISH_PAGE, "es") + aws.parse_listing(ENGLISH_PAGE, "en")

    records = {record["url"]: record for record in etl.transform(read)}

    assert set(records) == {"https://www.classcentral.com/course/course-1", "https://www.classcentral.com/course/course-2", "https://www.classcentral.com/course/course-3", "https://www.classcentral.com/course/course-old"}  # the Korean one and the legacy record are out
    assert records["https://www.classcentral.com/course/course-1"]["first_detected_at"].startswith("2026-11-20T10:00:00")
    assert records["https://www.classcentral.com/course/course-3"]["first_detected_at"][:4] >= "2026"
    assert {records[url]["language"] for url in records} == {"es", "en"}


def test_description_is_one_readable_line():
    course = aws.parse_listing(_listing(_course(3, "Introduction to Blockchain", ratings=8, average=4.75, free=False, spans=("1 hour 15 minutes", "No Longer Offered"))), "en")[0]

    assert aws.describe(course) == "Beginner · 1 hour 15 minutes · 4.8/5 (8 ratings) · Paid · No longer offered"
    assert aws.describe(dict(course, level=None, duration=None, rating=None, rating_count=0, no_longer_offered=False, is_free=True)) == "Free"


def test_the_models_of_the_two_etls_carry_the_language():
    from src.models.course import AwsSkillBuilderModel, GcpSkillsBoostModel

    assert AwsSkillBuilderModel(title="t", url="https://example.org", language="es").language == "es"
    assert GcpSkillsBoostModel(title="t", url="https://example.org", language="en+es").language == "en+es"
    assert Path(get_settings().project_root).exists()


# --- What is said of a request that failed (T-410, points 3 and 5) ------------------------------------------------
#
# Both ETLs read their pages with ``urlopen``. Their two handlers say of the error its class and, for an error status, the
# status: never its message, which can name the address that was asked for, a key in it included. The run fails as before.

KEYED = "https://example.invalid"  # a made-up host: no site is asked
KEY = "NOT-A-REAL-KEY"  # a made-up key


def _refused(request):
    """What ``urlopen`` raises for an error status: an ``HTTPError`` that carries the address asked and the status."""
    raise urllib.error.HTTPError(request.full_url, 503, "Service Unavailable", {}, None)


def _no_answer(request):
    """What ``urlopen`` raises when there is no answer: a ``URLError`` whose reason names the address asked."""
    raise urllib.error.URLError(f"Name or service not known for {request.full_url}")


def _urlopen_that(monkeypatch, urlopen_raises):
    """``urlopen`` raising as told, and the addresses it was asked for, in order."""
    asked = []

    def urlopen(request, *args, **kwargs):
        asked.append(request.full_url)
        urlopen_raises(request)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    return asked


def _says_neither_address_nor_key(said):
    """No line prints a traceback, names the made-up host or names the key."""
    assert all(line.traceback is False and KEYED not in line.message and KEY not in line.message for line in said)


def _keeps_the_previous_file(tmp_path, name):
    """The file of the run before, as production holds it: returned with the text it must still hold afterwards."""
    folder = tmp_path / "data" / "courses"
    folder.mkdir(parents=True)
    (folder / f"{name}.json").write_text('[{"title": "Kept"}]', encoding="utf-8")
    return '[{"title": "Kept"}]'


@pytest.mark.parametrize(("urlopen_raises", "said"), [(_refused, "HTTPError 503"), (_no_answer, "URLError")], ids=["an error status", "no answer"])
def test_aws_says_of_a_page_that_could_not_be_read_the_class_of_the_error_and_its_status_never_the_address(monkeypatch, tmp_path, caplog, urlopen_raises, said):
    """The page is asked for at a made-up address that carries a key, and ``urlopen`` raises as it does for a site that refuses or does not answer."""
    monkeypatch.setattr(aws, "BASE_URL", KEYED)
    monkeypatch.setattr(aws, "PROVIDER_PATH", f"/provider?key={KEY}")
    monkeypatch.setattr(aws.time, "sleep", lambda seconds: None)
    asked = _urlopen_that(monkeypatch, urlopen_raises)
    etl = aws.AwsSkillBuilderETL(name="aws_test")
    etl.max_retries = 0  # one attempt of the stage, so nobody waits before a retry
    kept = _keeps_the_previous_file(tmp_path, "aws_skill_builder")

    with caplog.at_level(logging.WARNING, logger=aws.logger.name), pytest.raises(ETLError, match="ETL process 'aws_test' failed"):
        etl.run()

    assert asked == [f"{KEYED}/provider?key={KEY}?sort=created-up&lang=spanish&page=1"]
    assert s.loud(caplog, aws.logger.name) == [s.Said("ERROR", f"Failed to fetch Class Central page 1 of the spanish listing: {said}", False)]
    summary = json.loads((Path(etl.output_dir) / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert (summary["success"], summary["status"]) == (False, "failed")
    assert [(detail["type"], detail["message"]) for detail in summary["errors_detail"]] == [(said.split(" ")[0], said)]
    _says_neither_address_nor_key([s.Said("ERROR", json.dumps(summary), False)])
    assert etl.courses_file.read_text(encoding="utf-8") == kept


@pytest.mark.parametrize(("urlopen_raises", "said"), [(_refused, "HTTPError 503"), (_no_answer, "URLError")], ids=["an error status", "no answer"])
def test_gcp_says_of_a_page_that_could_not_be_read_the_class_of_the_error_and_its_status_never_the_address(monkeypatch, tmp_path, caplog, urlopen_raises, said):
    """The catalog is asked for at a made-up address that carries a key, and ``urlopen`` raises as it does for a site that refuses or does not answer."""
    monkeypatch.setattr(gcp, "CATALOG_URL", f"{KEYED}/catalog/list?key={KEY}")
    monkeypatch.setattr(gcp.time, "sleep", lambda seconds: None)
    asked = _urlopen_that(monkeypatch, urlopen_raises)
    etl = gcp.GcpSkillsBoostETL(name="gcp_test")
    etl.max_retries = 0
    kept = _keeps_the_previous_file(tmp_path, "gcp_skills_boost")

    with caplog.at_level(logging.WARNING, logger=gcp.logger.name), pytest.raises(ETLError, match="ETL process 'gcp_test' failed"):
        etl.run()

    assert asked == [f"{KEYED}/catalog/list?key={KEY}?page=1&per_page=200"]
    assert s.loud(caplog, gcp.logger.name) == [s.Said("ERROR", f"Failed to fetch GCP Skills Boost page 1: {said}", False)]
    summary = json.loads((Path(etl.output_dir) / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert (summary["success"], summary["status"]) == (False, "failed")
    assert [(detail["type"], detail["message"]) for detail in summary["errors_detail"]] == [(said.split(" ")[0], said)]
    _says_neither_address_nor_key([s.Said("ERROR", json.dumps(summary), False)])
    assert etl.courses_file.read_text(encoding="utf-8") == kept


# --- The stamps of a course name their zone (T-409) ----------------------------------------------------------------------
#
# A stamp Watchtower writes into data/ ends with ``+00:00``, and ``first_detected_at`` of a course already known is read from
# the previous file whatever way it says the instant: with ``+00:00``, with ``Z`` or without a zone, which is UTC. The AWS ETL
# keeps the courses the run did not read again: they go through the model once more, so that their stamps name their zone too.
# The GCP ETL builds every record again on each run.

PLAIN = "2026-11-20T10:00:00.123456"  # as a run wrote a stamp before the zone
ZONED = "2026-11-20T10:00:00.123456+00:00"
ZULU = "2026-11-20T10:00:00.123456Z"
DETECTED = datetime(2026, 11, 20, 10, 0, 0, 123456, tzinfo=UTC)
FROZEN = datetime(2026, 12, 6, 17, 5, tzinfo=UTC)  # 18:05 in Madrid in December: what the clocks of the two ETLs answer
STAMPS = ("created_at", "scraped_at", "first_detected_at")
CLOCKS = [madrid_clock, utc_clock]
NOW = "2026-12-06T17:05:00+00:00"  # the clock of an ETL, frozen: the same text under both clocks


def _every_stamp_names_its_zone(rows):
    return all(row[stamp].endswith("+00:00") for row in rows for stamp in STAMPS)


# AWS Skill Builder on Class Central


def _aws_row(slug, *stamps):
    """A course as the ETL writes it, with ``created_at``, ``scraped_at`` and ``first_detected_at`` set to ``stamps``."""
    row = AwsSkillBuilderModel(title=f"Course {slug}", url=f"{aws.BASE_URL}/course/{slug}", language="en", rating=4.5, rating_count=7).model_dump(mode="json")
    row.update(zip(STAMPS, stamps))
    return row


def _aws_previous_file(tmp_path, *rows):
    courses_file = tmp_path / "data" / "courses" / "aws_skill_builder.json"
    courses_file.parent.mkdir(parents=True)
    courses_file.write_text(json.dumps(list(rows)), encoding="utf-8")
    return courses_file


AWS_PAGES = {("spanish", "created-up", 1): SPANISH_PAGE, ("spanish", "created-up", 2): "<html><body></body></html>"}  # the second page lists nothing: the run keeps what it read
COURSE_1, COURSE_2, COURSE_OLD, COURSE_ZULU, COURSE_UNREAD = (f"{aws.BASE_URL}/course/{slug}" for slug in ("course-1", "course-2", "course-old", "course-zulu", "course-unread"))
KEPT = (COURSE_OLD, COURSE_ZULU, COURSE_UNREAD)


@pytest.mark.parametrize("clock", CLOCKS, ids=["under Madrid's clock", "under UTC's clock"])
def test_aws_writes_every_stamp_of_its_file_with_the_zone_and_keeps_the_detection_instants(tmp_path, monkeypatch, clock):
    """The previous file says one instant three ways: three of its courses in one way each and one in the three at once. The run reads one course again.

    Kept or read again, every stamp of the file written ends with ``+00:00``. A course kept keeps its instants and its other
    fields as they were; a course read again keeps the instant it was detected and is written again by the model.
    """
    previous = [_aws_row("course-1", ZONED, ZONED, ZONED), _aws_row("course-old", PLAIN, PLAIN, PLAIN), _aws_row("course-zulu", ZULU, ZULU, ZULU), _aws_row("course-unread", PLAIN, ZONED, ZULU)]
    courses_file = _aws_previous_file(tmp_path, *previous)
    before = {row["url"]: row for row in previous}
    monkeypatch.setattr(aws, "datetime", clock(FROZEN))
    etl, _ = _aws_etl(monkeypatch, AWS_PAGES)
    etl.max_retries = 0

    etl.run()

    saved = {row["url"]: row for row in json.loads(courses_file.read_text(encoding="utf-8"))}
    assert list(saved) == [COURSE_1, COURSE_OLD, COURSE_ZULU, COURSE_UNREAD, COURSE_2]
    assert saved[COURSE_1]["first_detected_at"] == ZONED  # read again: detected when the previous file says
    assert saved[COURSE_2]["first_detected_at"] == NOW  # new
    assert _every_stamp_names_its_zone(saved.values()), "every stamp of the file written names its zone"
    for url in KEPT:  # kept: the same instants, written with their zone; nothing else moves
        assert [saved[url][stamp] for stamp in STAMPS] == [ZONED, ZONED, ZONED]
        assert {key: value for key, value in saved[url].items() if key not in STAMPS} == {key: value for key, value in before[url].items() if key not in STAMPS}
    assert datetime.fromisoformat(saved[COURSE_OLD]["created_at"]) == DETECTED
    assert datetime.fromisoformat(saved[COURSE_2]["first_detected_at"]) == FROZEN


@pytest.mark.parametrize("kept", [ZONED, ZULU, PLAIN], ids=["with +00:00", "with Z", "without a zone"])
def test_aws_reads_the_detection_instant_the_same_way_whatever_the_file_wrote_it(tmp_path, monkeypatch, kept):
    """The file of the run before says the instant one way; the file written says it with its zone, and names the same instant."""
    _aws_previous_file(tmp_path, _aws_row("course-1", kept, kept, kept), _aws_row("course-old", kept, kept, kept))
    monkeypatch.setattr(aws, "datetime", madrid_clock(FROZEN))
    etl, _ = _aws_etl(monkeypatch, AWS_PAGES)

    records = {record["url"]: record for record in etl.transform(aws.parse_listing(SPANISH_PAGE, "es"))}

    assert records[COURSE_1]["first_detected_at"] == ZONED  # read again
    assert records[COURSE_OLD]["first_detected_at"] == ZONED  # kept
    assert records[COURSE_2]["first_detected_at"] == NOW


def test_aws_keeps_as_it_came_a_course_of_the_previous_file_that_the_model_no_longer_takes(tmp_path, monkeypatch, caplog):
    """A stamp is no reason to lose a course nor to fail a run: the row is written as the file had it, and the run says how many."""
    titleless = {"url": f"{aws.BASE_URL}/course/course-titleless", "language": "en", "first_detected_at": PLAIN}
    _aws_previous_file(tmp_path, _aws_row("course-old", PLAIN, PLAIN, PLAIN), titleless)
    monkeypatch.setattr(aws, "datetime", utc_clock(FROZEN))
    etl, _ = _aws_etl(monkeypatch, AWS_PAGES)
    etl.max_retries = 0

    with caplog.at_level(logging.WARNING, logger=aws.logger.name):
        etl.run()

    saved = {row["url"]: row for row in json.loads(etl.courses_file.read_text(encoding="utf-8"))}
    assert saved[titleless["url"]] == titleless
    assert saved[COURSE_OLD]["first_detected_at"] == ZONED
    assert saved[COURSE_2]["first_detected_at"] == NOW
    assert s.loud(caplog, aws.logger.name) == [
        s.Said("WARNING", "Page 2 of the spanish listing listed no course: keeping the 2 courses read so far.", False),  # the run, as before
        s.Said("WARNING", "Courses of the previous file kept as they came, not written again through the model: 1", False),
    ]


# GCP Skills Boost


@pytest.mark.parametrize("clock", CLOCKS, ids=["under Madrid's clock", "under UTC's clock"])
def test_gcp_writes_every_stamp_of_its_file_with_the_zone_and_keeps_the_detection_instants(tmp_path, monkeypatch, clock):
    """The previous file says one instant three ways. The run builds every record again: a known course keeps the instant it was
    detected, a new one takes the clock of the run, and a course the catalog no longer lists is not kept."""
    previous = [
        {"url": "https://partner.skills.google/focuses/1", "title": "Create a VPC using Cloud Shell", "first_detected_at": ZONED},
        {"url": "https://partner.skills.google/focuses/2?catalog_rank=%7B%22rank%22%3A2%7D&parent=catalog", "title": "Translated lab", "first_detected_at": PLAIN},
        {"url": "https://partner.skills.google/focuses/3", "title": "A course the catalog no longer lists", "first_detected_at": ZULU},
    ]
    courses_file = tmp_path / "data" / "courses" / "gcp_skills_boost.json"
    courses_file.parent.mkdir(parents=True)
    courses_file.write_text(json.dumps(previous), encoding="utf-8")
    items = [_gcp_item(1, "Create a VPC using Cloud Shell"), _gcp_item(2, "Translated lab"), _gcp_item(4, "A new lab")]
    spanish = [_gcp_item(1, "Create a VPC using Cloud Shell"), _gcp_item(2, "Laboratorio traducido"), _gcp_item(4, "Un laboratorio nuevo")]
    fetch, _ = _gcp_pages([items], [spanish])
    monkeypatch.setattr(gcp, "datetime", clock(FROZEN))
    monkeypatch.setattr(gcp.time, "sleep", lambda seconds: None)
    etl = gcp.GcpSkillsBoostETL(name="gcp_test")
    monkeypatch.setattr(etl, "_fetch_page", fetch)
    etl.max_retries = 0

    etl.run()

    saved = {row["url"]: row for row in json.loads(courses_file.read_text(encoding="utf-8"))}
    assert list(saved) == ["https://partner.skills.google/focuses/1", "https://partner.skills.google/focuses/2", "https://partner.skills.google/focuses/4"]
    assert [saved[url]["first_detected_at"] for url in saved] == [ZONED, ZONED, NOW]
    assert _every_stamp_names_its_zone(saved.values()), "every stamp of the file written names its zone"
    assert datetime.fromisoformat(saved["https://partner.skills.google/focuses/2"]["first_detected_at"]) == DETECTED
    assert datetime.fromisoformat(saved["https://partner.skills.google/focuses/4"]["first_detected_at"]) == FROZEN
