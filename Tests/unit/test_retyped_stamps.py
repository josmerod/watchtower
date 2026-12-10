"""A model that re-types a date of the base keeps the date of the source: it does not inherit the auto-set. The guard.

``TimestampedModel`` (``src/models/base.py``) types ``updated_at`` as ``Stamp``, and its validator ``set_updated_at``
fills the field with the clock when a build gives ``None``. A model whose ``updated_at`` is a date of the SOURCE re-types
the field with a plain ``datetime``. But a validator is bound by the NAME of the field, whatever its type, so such a
model inherited the auto-set all the same: built with ``updated_at=None``, as the ETLs build a record whose source gives
no date, the field took ``utc_now()``, naive, and a dump wrote it without its zone. In production, the 87 packages of the
cycle of 2026-12-06 came out with the moment of the run in ``updated_at``, and not a date of any package. The guard of the
writers does not see it: it reads the syntax of each module, and here the clock is called in the base class and lands in
a field of the subclass.

How pydantic binds validators (``pydantic/_internal/_decorators.py``, ``DecoratorInfos.build``, 2.13): the validators of
a class are gathered along its MRO, the oldest base first, into a dict keyed by the NAME the function has in the class
namespace ("not the field name!"); then the validators of the class itself update that dict. So a validator of the same
name in a subclass REPLACES the base's, for that subclass and for its own subclasses, and a validator of another name is
only ADDED: both run for the field, the base's first. That is proven below on throwaway classes.

The rule: a class under ``src`` that descends from ``TimestampedModel``, at any depth, and declares ``created_at`` or
``updated_at`` again with a type other than ``Stamp`` must not have the auto-set of the base bound to ``updated_at``, and,
built with ``updated_at=None``, it keeps ``None``. ``created_at`` has no validator in the base: it is in the rule because a
model that takes the creation date of the source takes its update date too, and the walk reads both.

How the guard reads: the syntax tree of every module under ``src`` finds the classes. A class descends from the base
when one of its bases is named ``TimestampedModel``, or as the module imported it (``... import TimestampedModel as
TS``), or as a class that descends from it; a type between the brackets of a generic base
(``BaseETL[dict[str, Any], PackageModel]``) is not a base. Each class found is then imported and asked as a class, so a
class of the same name that is not of the base is left alone. The failure names the model, its file and the line of the
field.

``STILL_INHERITS`` would name a model that breaks the rule and stays as it is, with the reason why. It is empty: the
three models the rule found were fixed. An entry that no longer matches a model that breaks it fails too, so the list
cannot rot.
"""

import ast
import importlib
import re
from collections.abc import Iterator
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from pydantic import BaseModel, ValidationError, field_validator

import src.models.base as the_base
from src.models.base import TimestampedModel

CHECKOUT = Path(__file__).resolve().parents[2]
SRC = CHECKOUT / "src"
THE_BASE = "TimestampedModel"
AUTO_SET = "set_updated_at"  # the name the validator of the base has: the name a subclass declares to take its place
DATES = ("created_at", "updated_at")
NOW = datetime(2026, 12, 6, 22, 43, 51)  # the clock, pinned where the inherited validator reads it
THE_AUTO_SET = vars(TimestampedModel)[AUTO_SET].__func__  # the function of the base, as pydantic binds it

# The models the rule found, all fixed since: the walk must still reach them, or it reads nothing. The third, the post
# of hashnode, went with its ETL (T-508).
FIXED = {"src.models.package_registry.PackageModel", "src.models.github_analytics.GithubRepoModel"}

# A model that breaks the rule and stays as it is, by ``module.Class``, with the reason. Empty: the two models the rule
# found were fixed.
STILL_INHERITS: dict[str, str] = {}


class Retyped(NamedTuple):
    """A class that declares a date of the base again with a type other than ``Stamp``."""

    module: str  # its dotted name
    file: str  # its file, relative to the checkout
    name: str
    line: int
    again: dict[str, tuple[int, str]]  # the field: its line and its annotation as written

    @property
    def where(self) -> str:
        return f"{self.module}.{self.name}"


# The reader itself is tested on this module below: every kind of class the walk meets and must tell apart.
SAMPLE = '''
from typing import Annotated
from src.models.base import TimestampedModel as TS
from src.models.base import Stamp, TimestampedModel


class Direct(TimestampedModel):
    created_at: datetime | None = None
    updated_at: datetime | None = None


class UnderIt(Direct):
    """Of the second depth: it declares nothing again."""


class OfTheSecondDepth(TimestampedModel):
    pass


class ReTypedTwoDeep(OfTheSecondDepth):
    updated_at: datetime | None = None


class WantsTheClock(TimestampedModel):
    updated_at: Stamp | None = None


class NotOfTheBase:
    updated_at: datetime | None = None


class ThroughAModule(src.models.base.TimestampedModel):
    updated_at: datetime | None = None


class ThroughAnAlias(TS):
    updated_at: datetime | None = None


class AParameterOfItsBase(BaseETL[dict[str, Any], Direct]):
    updated_at: datetime | None = None


class OfItsOwnType(TimestampedModel):
    updated_at: Annotated[datetime | None, PlainSerializer(utc_stamp, return_type=str)]


from sample.models import ThroughAnAlias as Aliased


class OfAnAliasedBase(Aliased):
    """Of the second depth, under a base the module imported under another name."""

    updated_at: datetime | None = None
'''


def _imported_as(tree: ast.Module) -> dict[str, str]:
    """The names the module gives to what it imports under another name: the local name, and the name it was imported under."""
    return {alias.asname: alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names if alias.asname}


def _base_names(node: ast.ClassDef, imported_as: dict[str, str]) -> set[str]:
    """The names of the bases a class declares, each under the name it was imported with: ``TimestampedModel``, ``models.base.TimestampedModel``; not a type between the brackets of a generic base."""
    names = {base.id for base in node.bases if isinstance(base, ast.Name)} | {base.attr for base in node.bases if isinstance(base, ast.Attribute)}
    return {imported_as.get(name, name) for name in names}


def _declared_again(node: ast.ClassDef) -> dict[str, tuple[int, str]]:
    """The two dates the class declares in its own body with a type other than ``Stamp``: the field, its line and the annotation as written."""
    again = {}
    for statement in node.body:
        if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name) and statement.target.id in DATES:
            written = ast.unparse(statement.annotation)
            if not re.search(r"\bStamp\b", written):
                again[statement.target.id] = (statement.lineno, written)
    return again


def retyped(trees: dict[str, tuple[str, ast.Module]]) -> list[Retyped]:
    """Every class of ``trees`` (its dotted name, its file and its tree) that descends from ``TimestampedModel`` and declares one of the two dates again."""
    classes = [(module, file, node, _imported_as(tree)) for module, (file, tree) in trees.items() for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    descendants = {THE_BASE}
    grew = True
    while grew:  # a class descends from the base through a class that descends from it, at any depth
        grew = False
        for _module, _file, node, imported_as in classes:
            if node.name not in descendants and _base_names(node, imported_as) & descendants:
                descendants.add(node.name)
                grew = True
    found = [Retyped(module, file, node.name, node.lineno, again) for module, file, node, _imported in classes if node.name in descendants and (again := _declared_again(node))]
    return sorted(found, key=lambda found: (found.module, found.name))


def _trees() -> dict[str, tuple[str, ast.Module]]:
    """Every module under ``src``: its file and its tree, by its dotted name."""
    trees = {}
    for path in sorted(SRC.rglob("*.py")):
        if "__pycache__" not in path.parts:
            parts = list(path.relative_to(CHECKOUT).with_suffix("").parts)
            trees[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = (path.relative_to(CHECKOUT).as_posix(), ast.parse(path.read_text(encoding="utf-8")))
    return trees


RETYPED = retyped(_trees())


def _the_class(found: Retyped) -> type[BaseModel] | None:
    """The class as Python holds it; ``None`` when a class of that name does not descend from the base after all (the walk went by the name).

    A class the walk saw and its module has no name for: said, because the guard cannot read what is nested.
    """
    cls = getattr(importlib.import_module(found.module), found.name, None)
    assert cls is not None, f"{found.file}:{found.line}: the walk saw {found.name} there and its module has no name for it: it is nested, and the guard cannot read it here"
    return cls if isinstance(cls, type) and issubclass(cls, TimestampedModel) else None


def validators_of(cls: type[BaseModel], field: str) -> list[tuple[str, str]]:
    """The validators ``cls`` holds for ``field``, in the order they run: the name each has in its class, and the class and the function it comes from."""
    return [(name, f"{decorator.func.__qualname__.split('.')[-2]}.{decorator.func.__name__}") for name, decorator in cls.__pydantic_decorators__.field_validators.items() if field in decorator.info.fields]


def inherits_the_auto_set(cls: type[BaseModel]) -> bool:
    """Whether the validator bound to ``updated_at`` under the name of the base's is the function of the base: the auto-set, as it is."""
    bound = cls.__pydantic_decorators__.field_validators.get(AUTO_SET)
    return bound is not None and "updated_at" in bound.info.fields and getattr(bound.func, "__func__", bound.func) is THE_AUTO_SET


def _plain(cls: type[BaseModel]) -> dict[str, Any]:
    """A value for every required field of ``cls`` but ``updated_at``: enough to pass its type, where the model asks no more."""
    values: dict[str, Any] = {}
    for name, field in cls.model_fields.items():
        if name == "updated_at" or not field.is_required():
            continue
        annotation = field.annotation
        if isinstance(annotation, type) and issubclass(annotation, Enum):
            values[name] = next(iter(annotation))
            continue
        text = str(annotation)
        for known, value in (("HttpUrl", "https://example.invalid/"), ("datetime", "2026-01-01T00:00:00"), ("date", "2026-01-01"), ("bool", True), ("int", 1), ("float", 1.0), ("list", []), ("dict", {})):  # the address is made up: no such host
            if known in text:
                values[name] = value
                break
        else:
            values[name] = "x"
    return values


def takes_the_clock(cls: type[BaseModel], found: Retyped) -> bool:
    """Whether a build with ``updated_at=None``, as the ETLs build a record whose source gives no date, ends with something in the field."""
    try:
        record = cls.model_validate({**_plain(cls), "updated_at": None})
    except ValidationError as error:
        raise AssertionError(f"{found.file}:{found.line}: {found.name} cannot be built to read its updated_at: {error.errors(include_url=False)}. Give its required fields a value they accept in _plain()") from error
    return record.updated_at is not None


@pytest.fixture(autouse=True)
def _the_clock_pinned(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The inherited validator reads ``utc_now`` in the module of the base: were the clock to land, it would be ``NOW``."""
    monkeypatch.setattr(the_base, "utc_now", lambda: NOW)
    yield


def test_a_validator_of_the_same_name_replaces_the_one_of_the_base_and_one_of_another_name_is_only_added() -> None:
    """How pydantic binds a validator, on three throwaway classes: by the name of the function, along the MRO, the oldest first."""
    class ReTyped(TimestampedModel):
        updated_at: datetime | None = None

    class OfTheSameName(ReTyped):
        @field_validator("updated_at", mode="before")
        @classmethod
        def set_updated_at(cls, v: datetime | None) -> datetime | None:
            return v

    class OfAnotherName(ReTyped):
        @field_validator("updated_at", mode="before")
        @classmethod
        def keep_updated_at(cls, v: datetime | None) -> datetime | None:
            return v

    assert validators_of(ReTyped, "updated_at") == [("set_updated_at", "TimestampedModel.set_updated_at")]
    assert validators_of(OfTheSameName, "updated_at") == [("set_updated_at", "OfTheSameName.set_updated_at")]  # replaced: the one entry is the subclass's
    assert validators_of(OfAnotherName, "updated_at") == [("set_updated_at", "TimestampedModel.set_updated_at"), ("keep_updated_at", "OfAnotherName.keep_updated_at")]  # added: two entries, the base's first

    assert (inherits_the_auto_set(ReTyped), inherits_the_auto_set(OfTheSameName), inherits_the_auto_set(OfAnotherName)) == (True, False, True)
    assert ReTyped(updated_at=None).updated_at == NOW  # the auto-set as it is
    assert OfTheSameName(updated_at=None).updated_at is None  # the base's is replaced: nothing fills the field
    assert OfAnotherName(updated_at=None).updated_at == NOW  # the base's runs first and fills it; the other then returns what it got


def test_the_walk_sees_a_retyped_date_at_any_depth_and_nothing_else() -> None:
    """The reader, on the module above: the classes that descend from the base and declare a date again, whatever the type they give it, and no other."""

    def line(fragment: str) -> int:
        return next(number for number, text in enumerate(SAMPLE.split("\n"), 1) if fragment in text)

    found = retyped({"sample.models": ("sample/models.py", ast.parse(SAMPLE))})
    by_name = {entry.name: entry for entry in found}

    assert sorted(by_name) == ["Direct", "OfAnAliasedBase", "OfItsOwnType", "ReTypedTwoDeep", "ThroughAModule", "ThroughAnAlias"]  # and not UnderIt, OfTheSecondDepth, WantsTheClock, NotOfTheBase or AParameterOfItsBase
    assert found[0] == ("sample.models", "sample/models.py", "Direct", line("class Direct("), {"created_at": (line("created_at: datetime | None = None"), "datetime | None"), "updated_at": (line("updated_at: datetime | None = None"), "datetime | None")})
    assert by_name["ReTypedTwoDeep"].again == {"updated_at": (line("class ReTypedTwoDeep(") + 1, "datetime | None")}
    assert by_name["OfItsOwnType"].again == {"updated_at": (line("updated_at: Annotated["), "Annotated[datetime | None, PlainSerializer(utc_stamp, return_type=str)]")}
    assert by_name["ThroughAnAlias"].again == {"updated_at": (line("class ThroughAnAlias(") + 1, "datetime | None")}  # the base, under the name the module imported it with
    assert by_name["OfAnAliasedBase"].line == line("class OfAnAliasedBase(")  # under a base the module imported under another name


def test_a_model_that_retypes_a_date_does_not_inherit_the_auto_set() -> None:
    """Every class of ``src`` that descends from the base and declares a date again: the auto-set is not bound to its ``updated_at``, and a build with ``None`` keeps ``None``."""
    said = []
    walked = set()
    for found in RETYPED:
        cls = _the_class(found)
        if cls is None:  # another class of the name of a descendant: not of the base, not of the rule
            continue
        walked.add(found.where)
        if "updated_at" not in found.again:  # created_at alone: no validator of the base fills it
            continue
        broken = [said_of for said_of, is_broken in (("inherits TimestampedModel.set_updated_at", inherits_the_auto_set(cls)), ("takes the clock of the build in updated_at", takes_the_clock(cls, found))) if is_broken]
        if broken and found.where not in STILL_INHERITS:
            the_line, written = found.again["updated_at"]
            said.append(f"{found.file}:{the_line}: {found.name} declares updated_at again, as `{written}`, and {'; '.join(broken)}. The auto-set of TimestampedModel belongs to a stamp of ours: in a date of the source it puts the clock of the build, naive, and a dump writes it without its zone. Declare a validator of the same name that returns the value as it came (PackageModel does), or type the field Stamp.")
    assert not said, "\n" + "\n".join(said)
    assert FIXED <= walked, f"the walk no longer sees {sorted(FIXED - walked)}: renamed, or it no longer declares a date again. Update FIXED"


def test_every_entry_of_the_list_still_names_a_model_that_inherits_the_auto_set() -> None:
    """A model fixed, renamed or typed ``Stamp`` again: its entry goes with it. The list is empty today; this holds the next entry to the same rule."""
    walked = {found.where: found for found in RETYPED}
    for where, reason in STILL_INHERITS.items():
        assert where in walked, f"{where} is no longer walked: renamed, or it no longer declares a date again. Remove the entry"
        cls = _the_class(walked[where])
        assert "updated_at" in walked[where].again and cls is not None and inherits_the_auto_set(cls), f"{where} no longer inherits the auto-set. Remove the entry"
        assert len(reason) >= 25 and reason.endswith("."), "say why it stays, in a sentence"
