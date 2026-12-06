"""Stdlib OpenAI-compatible LLM client with Secret redaction and fail-closed retries."""

from __future__ import annotations

import hmac
import json
import random
import time
import urllib.error
import urllib.request


class Secret:
    """Opaque string wrapper that redacts its value in str/repr output."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError("Secret value must be str")
        self._value = value

    def expose(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret(***)"

    def __str__(self) -> str:
        return "Secret(***)"

    def __bool__(self) -> bool:
        return bool(self._value)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and hmac.compare_digest(self._value, other._value)


class LlmError(RuntimeError):
    """Fail-closed error raised on LLM transport, HTTP, or response errors."""


def _completions_url(base_url: str) -> str:
    clean = base_url.rstrip("/")
    if clean.endswith("/v1/chat/completions"):
        return clean
    if clean.endswith("/v1"):
        return f"{clean}/chat/completions"
    return f"{clean}/v1/chat/completions"


def chat_completions(
    base_url: str,
    api_key: Secret,
    model: str,
    messages: list[dict[str, str]],
    *,
    timeout_s: float = 30.0,
    max_retries: int = 2,
) -> dict[str, object]:
    """Call an OpenAI-compatible /v1/chat/completions endpoint with jittered 429/503 retries."""
    if not isinstance(api_key, Secret):
        raise TypeError("api_key must be Secret")
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")
    url = _completions_url(base_url)
    body = json.dumps({"model": model, "messages": messages}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key.expose()}",
    }
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                raw = resp.read().decode("utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict) or not isinstance(data.get("choices"), list):
                raise LlmError("invalid chat completion payload")
            return data
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 503) and attempt < max_retries:
                delay = 0.05 * (2**attempt) + random.uniform(0.0, 0.05)
                time.sleep(delay)
                continue
            raise LlmError(f"upstream HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LlmError(f"upstream request failed: {type(exc).__name__}") from exc
    raise LlmError("upstream retries exhausted")
