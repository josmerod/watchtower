"""The stamps of ours in the models: typed ``Stamp``, naive in memory, the zone in every dump (T-409).

``scraped_at``, ``fetched_at``, ``first_detected_at``... were typed ``datetime`` with ``utc_now()`` as their default, and a dump
wrote them without their zone. They take the type ``Stamp`` of ``src/models/base.py``: the clock in memory does not change (naive
UTC), and every dump names the zone. A field is known by what it writes, not by its annotation: ``Stamp`` is a ``datetime`` with
validators and a serializer around it.
"""

import importlib
import json
import pkgutil
from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

import src.models as the_package
import src.utils.datetime_utils as the_clocks
from src.models.base import Stamp
from src.utils.datetime_utils import utc_stamp

# The clock of the models, and the text it is written as.
MOMENT = datetime(2026, 12, 6, 12, 0, 0)
ZONED = "2026-12-06T12:00:00+00:00"

# Every field of the models under ``src/models`` that holds a stamp of ours, with the class that declares it.
OWN = [
    ("cinema", "CinemaSession", "first_detected_at"),
    ("cinema", "CinemaSession", "updated_at"),
    ("course", "CourseModel", "scraped_at"),
    ("course", "MsAppliedSkillModel", "first_detected_at"),
    ("course", "AwsSkillBuilderModel", "first_detected_at"),
    ("course", "GcpSkillsBoostModel", "first_detected_at"),
    ("ecommerce", "ShoppyProduct", "fetched_at"),
    ("ecommerce", "ShoppyProduct", "parsed_at"),
    ("ecommerce", "ShoppyRawData", "fetched_at"),
    ("ecommerce", "GumroadProduct", "fetched_at"),
    ("ecommerce", "GumroadProduct", "parsed_at"),
    ("ecommerce", "GumroadRawData", "fetched_at"),
    ("ecommerce", "TravelDeal", "fetched_at"),
    ("ecommerce", "TravelDeal", "parsed_at"),
    ("ecommerce", "TravelDealRawData", "fetched_at"),
    ("ecommerce", "LifetimeDeal", "last_checked_at"),
    ("github_analytics", "GithubRepoModel", "scraped_at"),
    ("hashnode", "HashnodePostModel", "scraped_at"),
    ("kaggle", "KaggleDatasetModel", "scraped_at"),
    ("news", "NewsArticleModel", "scraped_at"),
    ("newsapi", "NewsApiArticleModel", "scraped_at"),
    ("openalex", "OpenAlexWorkModel", "scraped_at"),
    ("package_registry", "PackageModel", "scraped_at"),
    ("opensource_model", "OpenSourceProjectItem", "github_checked_at"),
    ("spanish_public_aid", "SpanishPublicAidModel", "last_updated"),
    ("spanish_public_aid", "SpanishPublicAidModel", "scraping_timestamp"),
    ("spanish_public_aid", "AidStatisticsModel", "last_updated"),
    ("stackexchange", "StackExchangeQuestionModel", "scraped_at"),
    ("user_profile_model", "UserProfile", "viewed_papers"),
    ("user_profile_model", "UserProfile", "profile_created_at"),
    ("user_profile_model", "UserProfile", "last_active_at"),
]

# A field with one of these names is a stamp of ours wherever it is declared under ``src/models``.
OUR_NAMES = {"scraped_at", "fetched_at", "parsed_at", "first_detected_at", "last_checked_at", "github_checked_at", "scraping_timestamp", "profile_created_at", "last_active_at"}


def every_model() -> dict[str, type[BaseModel]]:
    """Every model class declared under ``src/models``, by ``module.Class``."""
    found: dict[str, type[BaseModel]] = {}
    for info in pkgutil.walk_packages(the_package.__path__, "src.models."):
        for name, klass in vars(importlib.import_module(info.name)).items():
            if isinstance(klass, type) and issubclass(klass, BaseModel) and klass.__module__ == info.name:
                found[f"{info.name}.{name}"] = klass
    return found


def the_model(module: str, name: str) -> type[BaseModel]:
    return getattr(importlib.import_module(f"src.models.{module}"), name)


def holds_a_dict(klass: type[BaseModel], name: str) -> bool:
    return "dict" in str(klass.model_fields[name].annotation)


def written(klass: type[BaseModel], name: str, value: object) -> str:
    """What a dump of ``klass`` writes under ``name`` when the field holds ``value``, as JSON text."""
    dumped = klass.model_construct(**{name: value}).model_dump(include={name})[name]
    return json.dumps(dumped, default=str, sort_keys=True)


def zoned_text(value: datetime) -> str:
    return f'"{utc_stamp(value)}"'


def is_stamp(klass: type[BaseModel], name: str) -> bool:
    """Whether the field writes the zone: what the type does, whatever the annotation says."""
    try:
        value: object = {"a": MOMENT} if holds_a_dict(klass, name) else MOMENT
        expected = '{"a": "2026-12-06T12:00:00+00:00"}' if holds_a_dict(klass, name) else f'"{ZONED}"'
        return written(klass, name, value) == expected
    except Exception:
        return False


def names_a_date(klass: type[BaseModel]) -> list[str]:
    """The fields of ``klass`` typed ``datetime`` in any way, ``Stamp`` included."""
    return [name for name, field in klass.model_fields.items() if "datetime" in str(field.annotation)]


def test_a_stamp_of_ours_is_typed_stamp():
    models = every_model()
    missing = [f"{module}.{klass}.{field}" for module, klass, field in OWN if f"src.models.{module}.{klass}" not in models]
    assert not missing, missing
    unstamped = [f"{module}.{klass}.{field}" for module, klass, field in OWN if not is_stamp(models[f"src.models.{module}.{klass}"], field)]
    assert not unstamped, unstamped


def test_no_stamp_of_ours_is_left_typed_datetime():
    left = []
    for where, klass in every_model().items():
        for name in names_a_date(klass):
            field = klass.model_fields[name]
            if (name in OUR_NAMES or (field.default_factory is not None and getattr(field.default_factory, "__name__", "") == "utc_now")) and not is_stamp(klass, name):
                left.append(f"{where}.{name}")
    assert not left, left


@pytest.mark.parametrize(("module", "name", "field"), OWN, ids=[f"{module}.{klass}.{field}" for module, klass, field in OWN])
def test_a_dump_of_a_stamp_names_the_zone(module: str, name: str, field: str):
    klass = the_model(module, name)
    value: object = {"a": MOMENT} if field == "viewed_papers" else MOMENT
    expected = '{"a": "2026-12-06T12:00:00+00:00"}' if field == "viewed_papers" else f'"{ZONED}"'
    assert written(klass, field, value) == expected
    in_json = klass.model_construct(**{field: value}).model_dump(mode="json", include={field})[field]
    assert json.dumps(in_json, sort_keys=True) == expected


@pytest.mark.parametrize("text", ["2026-12-06T12:00:00+00:00", "2026-12-06T12:00:00Z", "2026-12-06T12:00:00", "2026-12-06 12:00:00+00:00", "2026-12-06T13:00:00+01:00"])
def test_the_type_reads_every_form_and_writes_one(text: str):
    adapter = TypeAdapter(Stamp)
    moment = adapter.validate_python(text)
    assert moment == MOMENT and moment.tzinfo is None  # the clock of the models, whatever the file said
    assert adapter.dump_python(MOMENT) == ZONED
    assert adapter.dump_json(MOMENT).decode() == f'"{ZONED}"'


def test_the_type_reads_a_moment_and_keeps_its_instant():
    adapter = TypeAdapter(Stamp)
    assert adapter.validate_python(MOMENT) == MOMENT
    assert adapter.validate_python(MOMENT.replace(tzinfo=UTC)) == MOMENT
    assert adapter.validate_python(MOMENT.replace(tzinfo=UTC).astimezone(timezone(timedelta(hours=-5)))) == MOMENT


def test_the_type_refuses_what_names_no_moment():
    with pytest.raises(ValidationError):
        TypeAdapter(Stamp).validate_python("yesterday")
    with pytest.raises(ValidationError):
        TypeAdapter(Stamp).validate_python("")


def test_a_dict_of_stamps_dumps_each_with_its_zone():
    adapter = TypeAdapter(dict[str, Stamp])
    read = adapter.validate_python({"a": "2026-12-06T12:00:00Z", "b": "2026-12-06T12:00:00", "c": MOMENT.replace(tzinfo=UTC)})
    assert read == {"a": MOMENT, "b": MOMENT, "c": MOMENT} and all(moment.tzinfo is None for moment in read.values())
    assert adapter.dump_python(read) == {"a": ZONED, "b": ZONED, "c": ZONED}


@pytest.mark.parametrize("clock", ["madrid", "utc"])
def test_the_default_of_a_stamp_is_the_clock_of_the_models(clock: str):
    from Tests.etl.clocks import madrid_clock, utc_clock

    with_default = 0
    for module, name, field in OWN:
        default_factory = the_model(module, name).model_fields[field].default_factory
        if default_factory is None:
            continue
        with_default += 1
        with pytest.MonkeyPatch.context() as patch:
            # The factory is ``utc_now``, bound to the class when it was created: it reads ``datetime`` where it is defined, in
            # ``src/utils/datetime_utils.py``. A clock set on the module of the model does not reach it, nor does the name
            # ``utc_now`` replaced in the module of the clocks: the class holds the function it had when the model was created.
            patch.setattr(the_clocks, "datetime", (madrid_clock if clock == "madrid" else utc_clock)(MOMENT.replace(tzinfo=UTC)))
            default = default_factory()
        assert default == MOMENT, f"{module}.{name}.{field}"  # the wall clock of UTC, whatever the zone of the process
        assert written(the_model(module, name), field, default) == zoned_text(default)
    assert with_default == 16, with_default


def a_value(field) -> object:
    """A value for a required field, by its annotation: enough to pass the type, where the model asks no more."""
    annotation = str(field.annotation)
    for known, value in (("HttpUrl", "https://example.invalid/"), ("datetime", "2026-01-01T00:00:00"), ("date", "2026-01-01"), ("bool", True), ("int", 1), ("float", 1.0), ("list", []), ("dict", {})):
        if known in annotation:
            return value
    return "x"


def test_a_model_reads_what_its_dump_wrote():
    """Round trip through JSON for every model of the list that validates with plain values for its other fields."""
    ran = 0
    for module, name, field in OWN:
        klass = the_model(module, name)
        value: object = {"a": MOMENT} if field == "viewed_papers" else MOMENT
        plain = {other: a_value(info) for other, info in klass.model_fields.items() if other != field and info.is_required()}
        try:
            text = klass.model_validate({**plain, field: value}).model_dump_json(include={field})
        except ValidationError:
            continue  # a validator of the model asks for more than a plain value: its own tests read it
        ran += 1
        assert getattr(klass.model_validate({**plain, **json.loads(text)}), field) == value, f"{module}.{name}.{field}"
        for form in ("2026-12-06T12:00:00+00:00", "2026-12-06T12:00:00Z", "2026-12-06T12:00:00"):
            back = klass.model_validate({**plain, field: {"a": form} if field == "viewed_papers" else form})
            assert getattr(back, field) == value, f"{module}.{name}.{field} read {form}"
    assert ran >= 8, ran
