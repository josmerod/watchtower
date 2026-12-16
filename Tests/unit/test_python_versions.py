"""The interpreter of the image, the one of CI's main job and the floor of pyproject.toml stay in step (T-515).

The image runs 3.13 since 2026-12-16 and the main job of CI installs the same version, so what the suite tests is what
production runs. The declared minimum is read by nobody else: the second job of CI installs it and runs the suite without
the browsers. When one of the three moves, the others move in the same change, or this fails.
"""

import re
import tomllib
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]


def test_the_image_ci_and_the_declared_minimum_agree() -> None:
    dockerfile = (CHECKOUT / "deployment" / "Dockerfile").read_text(encoding="utf-8")
    bases = re.findall(r"^FROM python:(\d+\.\d+)-slim", dockerfile, flags=re.MULTILINE)
    assert len(bases) == 1, bases

    workflow = (CHECKOUT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    image = re.findall(r'^\s+PYTHON_IMAGE: "(\d+\.\d+)"$', workflow, flags=re.MULTILINE)
    floor = re.findall(r'^\s+PYTHON_FLOOR: "(\d+\.\d+)"$', workflow, flags=re.MULTILINE)
    assert len(image) == len(floor) == 1, (image, floor)

    pyproject = tomllib.loads((CHECKOUT / "pyproject.toml").read_text(encoding="utf-8"))
    minimum = re.fullmatch(r">=(\d+\.\d+)(?:\.\d+)?", pyproject["project"]["requires-python"])
    assert minimum, pyproject["project"]["requires-python"]

    assert bases[0] == image[0]
    assert minimum.group(1) == floor[0]


def test_both_jobs_of_ci_read_the_two_variables_and_none_writes_a_version() -> None:
    """A version written in a job drifts from the image the day the image moves."""
    workflow = (CHECKOUT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert workflow.count('uv python install "$PYTHON_IMAGE"') == 1
    assert workflow.count('uv python install "$PYTHON_FLOOR"') == 1
    assert not re.search(r"uv python install \d", workflow)
