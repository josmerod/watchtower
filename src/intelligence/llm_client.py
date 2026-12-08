"""LLM Client Abstraction and Implementations."""

import abc
import json
from typing import Any, TypeVar

from openai import OpenAI
from pydantic import BaseModel

from src.config.models import LLMProvider
from src.config.settings import get_settings
from src.exceptions.base import error_text
from src.utils.logging import get_logger

logger = get_logger(__name__)


class LLMClient(abc.ABC):
    """Abstract base class for LLM clients."""

    @abc.abstractmethod
    def analyze_text(self, text: str, prompt: str, system_message: str = "You are a helpful AI assistant.") -> str:
        """Analyze text and return raw string response.

        Args:
            text: The content to analyze.
            prompt: Specific instructions for analysis.
            system_message: System role definition.

        Returns:
            str: The LLM's response.
        """
        pass

    # TModel: concrete pydantic class passed in as `schema`; the return is an instance of it
    TModel = TypeVar("TModel", bound=BaseModel)

    @abc.abstractmethod
    def extract_structured_data(self, text: str, schema: type[TModel], prompt: str) -> TModel | None:
        """Extract structured data matching a Pydantic schema.

        Args:
            text: Content to analyze.
            schema: Pydantic model class to validate against.
            prompt: Instructions for extraction.

        Returns:
            Optional[TModel]: Instance of schema or None if failure.
        """
        pass


class OpenAIClient(LLMClient):
    """OpenAI API implementation."""

    def __init__(self, api_key: str, model: str = "gpt-4o-mini", base_url: str | None = None):
        """Initialize OpenAI client."""
        self.client = OpenAI(api_key=api_key, base_url=base_url)
        self.model = model

    def analyze_text(self, text: str, prompt: str, system_message: str = "You are a helpful AI assistant.") -> str:
        """Analyze text using Chat Completions API."""
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": system_message}, {"role": "user", "content": f"{prompt}\n\nContext:\n{text[:10000]}"}],  # Truncate to avoid context limits
                temperature=0.3,
            )
            return response.choices[0].message.content or ""
        except Exception as e:
            # The message of a failed request repeats what the provider answered and the address asked for, key included (T-479)
            logger.error(f"OpenAI API error: {error_text(e)}")
            return f"Error analyzing text: {error_text(e)}"

    def extract_structured_data(self, text: str, schema: Any, prompt: str) -> Any | None:
        """Extract structured data using OpenAI tools/function calling."""

        # Check if using a custom provider (base_url != default)
        # OpenAI Python SDK defaults base_url to "https://api.openai.com/v1"
        is_custom_provider = str(self.client.base_url) != "https://api.openai.com/v1/"

        # Strategy 1: Manual JSON Parsing (Preferred for Custom Providers like z.ai, vllm)
        if is_custom_provider:
            try:
                schema_json = json.dumps(schema.model_json_schema(), indent=2)
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": f"You are a helpful AI assistant. Output ONLY valid JSON matching this schema:\n{schema_json}"},
                        {"role": "user", "content": f"{prompt}\n\nContext:\n{text[:15000]}"},
                    ],
                    response_format={"type": "json_object"},
                    temperature=0.1,
                )
                content = response.choices[0].message.content
                if content:
                    return schema.model_validate_json(content)
            except Exception as e:
                logger.warning(f"Manual extraction failed for custom provider ({error_text(e)}). Trying strict mode...")

        # Strategy 2: Strict Structured Outputs (Beta SDK) - Default for OpenAI
        try:
            completion = self.client.beta.chat.completions.parse(
                model=self.model,
                messages=[{"role": "system", "content": "Extract the requested information structured exactly according to the schema."}, {"role": "user", "content": f"{prompt}\n\nContext:\n{text[:15000]}"}],
                response_format=schema,
            )
            return completion.choices[0].message.parsed
        except Exception as e:
            # If we haven't tried manual yet (i.e., we are standard OpenAI), try manual as fallback
            if not is_custom_provider:
                logger.warning(f"Strict structured extraction failed ({error_text(e)}). Falling back to manual parsing.")
                try:
                    schema_json = json.dumps(schema.model_json_schema(), indent=2)
                    response = self.client.chat.completions.create(
                        model=self.model,
                        messages=[
                            {"role": "system", "content": f"You are a helpful AI assistant. Output ONLY valid JSON matching this schema:\n{schema_json}"},
                            {"role": "user", "content": f"{prompt}\n\nContext:\n{text[:15000]}"},
                        ],
                        response_format={"type": "json_object"},
                        temperature=0.1,
                    )
                    content = response.choices[0].message.content
                    if content:
                        return schema.model_validate_json(content)
                except Exception as ex:
                    logger.error(f"Manual fallback also failed: {error_text(ex)}")
            else:
                logger.error(f"Structured extraction (strict) also failed: {error_text(e)}")

            return None


class MockLLMClient(LLMClient):
    """Mock client for testing/dev without API keys."""

    def analyze_text(self, text: str, prompt: str, system_message: str = "") -> str:
        return "[MOCK] AI analysis of text."

    def extract_structured_data(self, text: str, schema: Any, prompt: str) -> Any | None:
        """Give an empty instance of ``schema`` when it allows one, and None when it does not.

        What ``schema()`` raises for that is caught by its class (T-495): a model that refuses an empty instance (a ``ValueError``) and
        a schema that takes no empty call (a ``TypeError``) give None, as the real client does when it cannot answer. Anything else
        comes out: a bare ``except`` answered None for a broken schema too.
        """
        try:
            return schema()
        except (TypeError, ValueError):
            return None


def get_llm_client() -> LLMClient:
    """Factory to get the configured LLM client."""
    settings = get_settings()
    config = settings.llm

    if config.provider == LLMProvider.OPENAI:
        if not config.openai_api_key:
            logger.warning("OpenAI Provider selected but no API Key found. Falling back to Mock.")
            return MockLLMClient()
        return OpenAIClient(api_key=config.openai_api_key, model=config.model, base_url=config.openai_base_url)

    elif config.provider == LLMProvider.ANTHROPIC:
        # Placeholder for future implementation
        logger.warning("Anthropic not yet implemented. Falling back to Mock.")
        return MockLLMClient()

    else:
        return MockLLMClient()
