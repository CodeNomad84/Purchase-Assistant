"""One strict JSON-mode chat completion for text-only assistant calls.

The extraction pipeline keeps its own richer call (text plus page images, one very large schema);
this is the small path a grounded answer needs. It validates the *transport* (HTTP, JSON object)
and captures provider-reported token usage, but leaves the answer schema to the caller: a reply that
does not match it is rejected by the caller as a schema failure, never coerced.
"""

import json
from typing import Any

import httpx

from procurement.core.config import Settings
from procurement.services.ai.metering import (
    AiRuntime,
    AiUsage,
    chat_completions_url,
    parse_usage,
)


class AiUnavailableError(Exception):
    """The provider was unreachable or answered something that cannot be used."""


def describe_error(exc: BaseException) -> str:
    """Short, sanitised text: never the URL, headers, key or the prompt."""
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    return f"{type(exc).__name__}: {text[:160]}" if text else type(exc).__name__


async def complete_json(
    settings: Settings,
    runtime: AiRuntime,
    *,
    system: str,
    user: str,
    usage_out: list[AiUsage] | None = None,
    max_output_tokens: int | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Ask for one JSON object. Raises :class:`AiUnavailableError` on every unusable outcome.

    ``transport`` exists for tests (an ``httpx.MockTransport``): production callers leave it None
    and get a real connection.
    """
    if not runtime.api_key or not runtime.text_model:
        raise AiUnavailableError("no text model configured")
    payload: dict[str, Any] = {
        "model": runtime.text_model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if max_output_tokens is not None:
        payload["max_tokens"] = max_output_tokens
    url = chat_completions_url(runtime.api_base)
    try:
        async with httpx.AsyncClient(
            timeout=settings.ai_timeout_seconds, transport=transport
        ) as client:
            response = await client.post(
                url, json=payload, headers={"Authorization": f"Bearer {runtime.api_key}"}
            )
    except httpx.HTTPError as exc:
        raise AiUnavailableError(describe_error(exc)) from exc
    if response.status_code != 200:
        raise AiUnavailableError(f"HTTP {response.status_code}")
    try:
        body = response.json()
    except ValueError as exc:
        raise AiUnavailableError(f"response was not JSON ({describe_error(exc)})") from exc
    # Tokens are billed even when the reply is unusable, so usage is captured before parsing.
    usage = parse_usage(body)
    if usage is not None and usage_out is not None:
        usage_out.append(usage)
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AiUnavailableError(f"unexpected response shape ({describe_error(exc)})") from exc
    if not isinstance(content, str) or not content.strip():
        raise AiUnavailableError("the reply was empty")
    try:
        decoded = json.loads(content)
    except ValueError as exc:
        raise AiUnavailableError(f"the reply was not JSON ({describe_error(exc)})") from exc
    if not isinstance(decoded, dict):
        raise AiUnavailableError("the reply was not a JSON object")
    return decoded
