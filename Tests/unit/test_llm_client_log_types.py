"""What the LLM client says of an error (T-479): what ``error_text`` keeps, handler by handler.

``OpenAIClient`` talks to a provider through the OpenAI SDK, and every handler wrote the error as it was; ``analyze_text``
also hands it back as its answer. The message of a failed request repeats what the provider answered, with whatever key it
echoes, and the errors of the transport repeat the address that was asked for: both say ``error_text`` now. The level, the
logger and the words stay, and so does what each handler does next: go on to the next strategy, answer None, or answer the
message.

No request is made: the two calls of the SDK are doubled, and a call that no test doubles raises before it could reach the
network. The errors are built the way the SDK raises them. The address and the key below are made up.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from types import SimpleNamespace
from typing import NoReturn

import httpx
import openai
import pytest
from pydantic import BaseModel

from src.intelligence.llm_client import OpenAIClient

LOGGER = "src.intelligence.llm_client"
HOST = "example.invalid"  # made up
KEY = "NOT-A-REAL-KEY"  # made up
KEYED = f"https://{HOST}/v1/chat/completions?key={KEY}"  # made up: the address of a completion, as the error of a transport repeats it
CUSTOM = f"https://{HOST}/v1"  # made up: a base address of our own, which tells the client to try the manual strategy first
TEXT = "A text, made up, long enough to be analyzed."
PROMPT = "Summarize the text."


class Answer(BaseModel):
    summary: str


def refused() -> NoReturn:
    """Raise what the SDK raises for a refusal: the body of the provider is its message, and it echoes the key and the address."""
    request = httpx.Request("POST", KEYED)
    body = f"{{'error': {{'message': 'Incorrect API key provided: {KEY}; see {KEYED}'}}}}"
    response = httpx.Response(401, request=request, text=body)
    raise openai.AuthenticationError(f"Error code: 401 - {body}", response=response, body=body) from None


def unreachable() -> NoReturn:
    """Raise what the SDK raises when the transport fails: no message of its own, and the error of the transport beneath."""
    request = httpx.Request("POST", KEYED)
    try:
        raise httpx.ConnectError(f"cannot reach {KEYED}", request=request)
    except httpx.ConnectError as err:
        raise openai.APIConnectionError(request=request) from err


def no_choice() -> NoReturn:
    """Raise a local error: an answer that holds no choice."""
    raise KeyError("choices")


class Case:
    """An error a request fails with, and what a line may say of it: the class, with its status, for an error of the SDK;
    the message with its class for a local one. Called with the arguments of the call it doubles, it raises."""

    def __init__(self, raise_it: Callable[[], NoReturn], said: str) -> None:
        self.raise_it = raise_it
        self.said = said

    def __call__(self, *args: object, **kwargs: object) -> NoReturn:
        self.raise_it()


CASES = [Case(refused, "AuthenticationError 401"), Case(unreachable, "APIConnectionError"), Case(no_choice, "KeyError: 'choices'")]
IDS = ["the provider refuses", "the transport fails", "a local error"]


def raising(raise_it: Callable[[], NoReturn]) -> Callable[..., NoReturn]:
    """A double of a call of the SDK that raises, whatever it is called with."""
    return Case(raise_it, "")


def answering(content: str) -> Callable[..., object]:
    """A double of a completion: an answer whose only choice says ``content``."""

    def create(*args: object, **kwargs: object) -> object:
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    return create


def parsed() -> Callable[..., object]:
    """A double of a strict parse: an answer whose only choice is already parsed."""
    choice = SimpleNamespace(message=SimpleNamespace(parsed=Answer(summary="Made up, and parsed.")))
    completion = SimpleNamespace(choices=[choice])

    def parse(*args: object, **kwargs: object) -> object:
        return completion

    return parse


def never(*args: object, **kwargs: object) -> None:
    raise AssertionError("a call of the SDK was doubled by nobody: it would have asked the network")


def client(monkeypatch: pytest.MonkeyPatch, *, base_url: str | None = None, create: Callable[..., object] = never, parse: Callable[..., object] = never) -> OpenAIClient:
    """A client on doubles of the two calls of the SDK. One that a test does not name raises: it never reaches the network."""
    double = OpenAIClient(api_key=KEY, base_url=base_url)
    monkeypatch.setattr(double.client.chat.completions, "create", create)
    monkeypatch.setattr(double.client.beta.chat.completions, "parse", parse)
    return double


def said(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """What the logger of the module said, at WARNING or above, in order."""
    return [record for record in caplog.records if record.name == LOGGER and record.levelno >= logging.WARNING]


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_the_analysis_says_the_class_of_the_error(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, case: Case) -> None:
    """A completion is asked for, and it fails: the line says what ``error_text`` keeps, and so does the answer the method
    gives back, as before."""
    double = client(monkeypatch, create=case)

    assert double.analyze_text(TEXT, PROMPT) == f"Error analyzing text: {case.said}"

    (record,) = said(caplog)
    assert record.levelno == logging.ERROR
    assert record.getMessage() == f"OpenAI API error: {case.said}"


def test_a_custom_provider_that_refuses_the_manual_strategy_says_the_class(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """A provider of our own refuses the manual strategy, and the transport fails on the strict one: both lines say what
    ``error_text`` keeps, and nothing is extracted, as before."""
    double = client(monkeypatch, base_url=CUSTOM, create=raising(refused), parse=raising(unreachable))

    assert double.extract_structured_data(TEXT, Answer, PROMPT) is None

    manual, strict = said(caplog)
    assert manual.levelno == logging.WARNING
    assert manual.getMessage() == "Manual extraction failed for custom provider (AuthenticationError 401). Trying strict mode..."
    assert strict.levelno == logging.ERROR
    assert strict.getMessage() == "Structured extraction (strict) also failed: APIConnectionError"


def test_a_strict_extraction_that_fails_says_the_class_twice(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The strict strategy is refused and the manual fallback cannot reach the provider: both lines say what ``error_text``
    keeps, and nothing is extracted, as before."""
    double = client(monkeypatch, create=raising(unreachable), parse=raising(refused))

    assert double.extract_structured_data(TEXT, Answer, PROMPT) is None

    strict, manual = said(caplog)
    assert strict.levelno == logging.WARNING
    assert strict.getMessage() == "Strict structured extraction failed (AuthenticationError 401). Falling back to manual parsing."
    assert manual.levelno == logging.ERROR
    assert manual.getMessage() == "Manual fallback also failed: APIConnectionError"


def test_an_answer_that_is_no_json_says_the_class_of_the_model_error(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The provider answers words where JSON was asked for: the model cannot be built out of them, and the message of that
    error names an address of its own (the documentation of the model library). The line says the class alone, then the strict
    strategy fails locally and keeps its message."""
    double = client(monkeypatch, base_url=CUSTOM, create=answering("not json, made up"), parse=raising(no_choice))

    assert double.extract_structured_data(TEXT, Answer, PROMPT) is None

    manual, strict = said(caplog)
    assert manual.getMessage() == "Manual extraction failed for custom provider (ValidationError). Trying strict mode..."
    assert strict.getMessage() == "Structured extraction (strict) also failed: KeyError: 'choices'"
    assert "errors.pydantic.dev" not in manual.getMessage()


def test_what_is_extracted_is_what_it_was(monkeypatch: pytest.MonkeyPatch) -> None:
    """The two strategies that succeed answer the same as before: an instance of the model, built by hand or parsed."""
    manual = client(monkeypatch, base_url=CUSTOM, create=answering('{"summary": "Made up, by hand."}'), parse=raising(no_choice))
    strict = client(monkeypatch, parse=parsed())

    assert manual.extract_structured_data(TEXT, Answer, PROMPT) == Answer(summary="Made up, by hand.")
    assert strict.extract_structured_data(TEXT, Answer, PROMPT) == Answer(summary="Made up, and parsed.")
