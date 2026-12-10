"""The enumerations of the models are `StrEnum` (T-304).

Until T-304 the 30 classes were `(str, Enum)`, and ruff and mypy were configured for 3.10, so neither said that 3.11
has `StrEnum`. A member prints its value now, in `str()` and in an f-string alike; before, it printed `Class.MEMBER`.
Six went with the models nothing reached (T-309), `SkillLevel` with the user profile its engine consumed (T-507), and
`HashnodePublicationType` with the Hashnode ETL the user retired (T-508): 22 are left.
"""

import importlib
import inspect
from enum import Enum, StrEnum

import pytest

MODULES = [
    "src.config.models",
    "src.models.ai_research_model",
    "src.models.github_analytics",
    "src.models.kaggle",
    "src.models.news",
    "src.models.openalex",
    "src.models.package_registry",
    "src.models.price_watch",
    "src.models.spanish_public_aid",
    "src.models.stackexchange",
]


def _string_enums() -> dict[type[Enum], str]:
    """Every enumeration of the modules whose members are strings, with the module it lives in."""
    found: dict[type[Enum], str] = {}
    for name in MODULES:
        module = importlib.import_module(name)
        for attribute, value in vars(module).items():
            if inspect.isclass(value) and issubclass(value, Enum) and issubclass(value, str) and value.__module__ == name:
                found[value] = name
    return found


def test_the_modules_hold_the_twenty_two_string_enumerations():
    assert len(_string_enums()) == 22


@pytest.mark.parametrize("cls", sorted(_string_enums(), key=lambda c: c.__name__))
def test_every_string_enumeration_is_a_strenum(cls):
    assert issubclass(cls, StrEnum)
    assert all(isinstance(member.value, str) for member in cls)


@pytest.mark.parametrize("cls", sorted(_string_enums(), key=lambda c: c.__name__))
def test_a_member_prints_its_value(cls):
    for member in cls:
        assert str(member) == member.value
        assert f"{member}" == member.value
        assert "{}".format(member) == member.value
        assert member == member.value
        assert cls(member.value) is member
