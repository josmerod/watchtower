"""The OpenAlex API key (T-259): the one place that reads it and puts it on a request.

Without a key every request counts against a budget shared by everyone behind the same IP (``$0.10`` a day),
and a cycle that starts after it is gone ends with no records. A free key raises the budget ten times.
OpenAlex takes it two ways, ``?api_key=`` or ``Authorization: Bearer`` (documentation of 2026-11-29,
https://help.openalex.org/api/llm-quick-reference). Both ETLs send the header, so the key is in no URL:
the HF papers ETL logs the URL of a failed lookup, the OpenAlex ETL logs the error ``requests`` raises, and
both carry the query string. ``OPENALEX_MAILTO`` is still sent as before; the polite pool no longer exists.

The key never reaches a log line: nothing here returns it except to put it in the headers of a request.
"""

from __future__ import annotations

import os


def openalex_api_key() -> str | None:
    """The key from the environment, or ``None`` without one (unset or blank: an empty key is no key)."""
    value = os.environ.get("OPENALEX_API_KEY", "").strip()
    return value or None


def openalex_auth_headers() -> dict[str, str]:
    """``{"Authorization": "Bearer <key>"}`` with a key and ``{}`` without one, to merge into the headers of a request."""
    value = openalex_api_key()
    return {"Authorization": f"Bearer {value}"} if value else {}
