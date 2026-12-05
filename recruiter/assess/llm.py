"""One fixed model behind an OpenAI-compatible chat API (`POST <base>/chat/completions`), for the etalon run.

The shells bring their own model (an MCP harness answers itself, Hermes lends its auxiliary model); a run that
must be repeatable with the same model goes through this instead. The key is read by the caller from the
environment and never printed: an error from the provider is shown by its status and a word-like error code
only (`rate_limit_exceeded`), never by its text, which may echo the request — the resume — or the key.
"""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import urlsplit

TIMEOUT_S = 240
LOCAL = ("localhost", "127.0.0.1", "::1")


class ModelError(RuntimeError):
    """The model could not be asked (network, an error status, an answer without text)."""


def check_base_url(base_url: str) -> str:
    """https, or http on this machine only (a local model server); no credentials or query in the address."""
    parts = urlsplit(base_url.strip())
    if parts.scheme not in ("https", "http") or not parts.hostname:      # the address is not echoed: it may hold a key
        raise ValueError("the model address must be an http(s) URL such as https://api.example.com/v1")
    if parts.scheme == "http" and parts.hostname not in LOCAL:
        raise ValueError("the model address must use https (http only for a model on this machine)")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("the model address must not carry a login, a query or a fragment; the key goes in the "
                         "environment")
    return base_url.strip().rstrip("/")


def fixed_temperature(reasoning_effort: str | None) -> bool:
    """Whether a request goes with temperature 0: always, unless a reasoning effort other than `none` is named."""
    return not reasoning_effort or reasoning_effort == "none"


class ChatModel:
    """`async with ChatModel(...) as generate: text = await generate(messages)` — temperature 0. A reasoning effort,
    when named, goes with every request: OpenAI's reasoning models take temperature 0 only with reasoning `none`, so
    with any other effort no temperature is sent and the model's own applies."""

    def __init__(self, base_url: str, model: str, api_key: str, timeout: float = TIMEOUT_S, session_factory=None,
                 reasoning_effort: str | None = None):
        self.url = check_base_url(base_url) + "/chat/completions"
        self.model, self.api_key, self.timeout = model, api_key, timeout
        self.reasoning_effort = reasoning_effort
        self._factory = session_factory
        self._session = None

    async def __aenter__(self):
        if self._factory is None:
            import aiohttp
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.timeout))
        else:
            self._session = self._factory()
        return self

    async def __aexit__(self, *exc):
        await self._session.close()

    async def __call__(self, messages: list[dict]) -> str:
        """The reply text. Errors name the status and the provider's error code only: an error body may echo the
        request — the resume — or the key. A redirect is an error too: the request is not sent on to another address."""
        body = {"model": self.model, "messages": messages}
        if fixed_temperature(self.reasoning_effort):
            body["temperature"] = 0
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        try:
            async with self._session.post(self.url, json=body, headers=headers, allow_redirects=False) as resp:
                raw = await resp.read()
                status = resp.status
        except asyncio.TimeoutError as exc:
            raise ModelError(f"the model did not answer within {self.timeout:.0f} s") from exc
        except Exception as exc:
            if isinstance(exc, OSError) or type(exc).__module__.startswith("aiohttp"):   # network, broken answer
                raise ModelError(f"the model could not be reached ({type(exc).__name__})") from exc
            raise
        if status != 200:
            raise ModelError(f"the model answered {status}" + (f" ({code})" if (code := _code(raw)) else ""))
        try:                                            # strict UTF-8: a garbled answer is an error, not a fit
            text = json.loads(raw.decode("utf-8"))["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ModelError("the model's answer is not a chat completion") from exc
        if not isinstance(text, str) or not text.strip():
            raise ModelError("the model's answer has no text")
        return text


CODE = re.compile(r"[a-z_]{3,40}")              # a word, not a value: no digits or dashes of a key or an id


def _code(raw: bytes) -> str:
    """The provider's error code or type (`invalid_api_key`, `rate_limit_exceeded`), never its message."""
    try:
        err = json.loads(raw.decode("utf-8", errors="replace")).get("error")
    except (ValueError, AttributeError):
        return ""
    if not isinstance(err, dict):
        return ""
    for key in ("code", "type"):
        value = err.get(key)
        if isinstance(value, str) and CODE.fullmatch(value):
            return value
    return ""
