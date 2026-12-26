"""Async DeepSeek text-generation adapter.

The adapter reads its defaults from ``textGeneration`` in ``config.example.json``
and reads the API key from the environment variable named by ``apiKeyEnv``.
Exception messages are deliberately fixed and never include credentials,
prompts, response bodies, or underlying transport exception text.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx

DEFAULT_MODEL = "deepseek-flash"
DEFAULT_API_KEY_ENV = "DEEPSEEK_API_KEY"
DEFAULT_TIMEOUT_SECONDS = 30.0


class DeepSeekError(Exception):
    """Base class for sanitized DeepSeek adapter errors."""


class DeepSeekConfigError(DeepSeekError, ValueError):
    """Raised when configuration or credentials are invalid or missing."""


class DeepSeekRequestError(DeepSeekError, ValueError):
    """Raised when caller-supplied request arguments are invalid."""


class DeepSeekHTTPError(DeepSeekError):
    """Raised for a non-2xx HTTP response without exposing the body."""

    def __init__(self, status_code: int) -> None:
        self.status_code = int(status_code)
        super().__init__(
            f"DeepSeek request failed with HTTP status {self.status_code}"
        )

    @property
    def status(self) -> int:
        return self.status_code


class DeepSeekTransportError(DeepSeekError):
    """Raised for a sanitized transport-level failure."""


class DeepSeekResponseError(DeepSeekError):
    """Raised when an HTTP response cannot be parsed safely."""


class DeepSeekStreamError(DeepSeekResponseError):
    """Raised when a streaming response is malformed."""


class DeepSeekTruncatedStreamError(DeepSeekStreamError):
    """Raised when a streaming response ends before ``[DONE]``."""


try:

    class DeepSeekTimeoutError(DeepSeekError, TimeoutError):
        """Raised when the total request deadline is exceeded."""

except TypeError:  # pragma: no cover - defensive for unusual Python builds

    class DeepSeekTimeoutError(DeepSeekError):
        """Raised when the total request deadline is exceeded."""


# Compatibility aliases for callers using slightly different names.
DeepSeekProviderError = DeepSeekError
DeepSeekTimeout = DeepSeekTimeoutError
DeepSeekHTTPStatusError = DeepSeekHTTPError
DeepSeekMalformedResponseError = DeepSeekResponseError


class Usage(dict):
    """Token usage mapping that also supports attribute access."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


class GenerationResult(dict):
    """Structured text result with ``text`` and ``usage`` fields.

    It behaves like a dict (``result["text"]`` / ``result["usage"]``) and also
    exposes the same fields as attributes (``result.text`` / ``result.usage``).
    """

    def __init__(self, text: str, usage: Mapping[str, Any] | None = None) -> None:
        parsed_usage = usage if isinstance(usage, Usage) else Usage(usage or {})
        super().__init__(text=text, usage=parsed_usage)

    def __getattr__(self, name: str) -> Any:
        if name == "content":
            return self["text"]
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


TextGenerationResult = GenerationResult
DeepSeekTextResult = GenerationResult


def _default_config_path() -> Path:
    configured = Path(__file__).resolve().parents[3] / "config.example.json"
    if configured.is_file():
        return configured
    cwd_config = Path.cwd() / "config.example.json"
    if cwd_config.is_file():
        return cwd_config
    return configured


def load_text_generation_config(
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Load and return the ``textGeneration`` section of a JSON config file."""

    path = Path(config_path) if config_path is not None else _default_config_path()
    raw: Any = None
    failed = False
    try:
        with path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError, TypeError):
        failed = True
    if failed:
        raise DeepSeekConfigError("Unable to load DeepSeek configuration")
    if not isinstance(raw, Mapping):
        raise DeepSeekConfigError("DeepSeek configuration must be a JSON object")
    section = raw.get("textGeneration")
    if not isinstance(section, Mapping):
        raise DeepSeekConfigError(
            "DeepSeek configuration is missing textGeneration"
        )
    return dict(section)


def _extract_text_generation_section(
    config: Mapping[str, Any] | str | Path,
) -> dict[str, Any]:
    if isinstance(config, (str, Path)):
        return load_text_generation_config(config)
    if not isinstance(config, Mapping):
        raise DeepSeekConfigError("DeepSeek configuration must be an object")
    section = config["textGeneration"] if "textGeneration" in config else config
    if not isinstance(section, Mapping):
        raise DeepSeekConfigError("DeepSeek textGeneration must be an object")
    return dict(section)


def _require_non_empty_string(value: Any, message: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DeepSeekConfigError(message)
    return value.strip()


def _normalize_timeout(value: Any, error_type: type[DeepSeekError]) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise error_type("timeout must be a positive finite number")
    normalized = float(value)
    if not math.isfinite(normalized) or normalized <= 0:
        raise error_type("timeout must be a positive finite number")
    return normalized


def _decode_json(
    payload: str | bytes, *, stream: bool
) -> tuple[Any, DeepSeekError | None]:
    try:
        return json.loads(payload), None
    except (ValueError, TypeError):
        if stream:
            return None, DeepSeekStreamError("DeepSeek stream contained malformed data")
        return None, DeepSeekResponseError("DeepSeek returned malformed JSON")


def _malformed(*, stream: bool) -> DeepSeekError:
    if stream:
        return DeepSeekStreamError("DeepSeek stream was malformed")
    return DeepSeekResponseError("DeepSeek response was malformed")


def _parse_usage(
    raw: Any, *, stream: bool
) -> tuple[Usage, DeepSeekError | None]:
    if raw is None:
        return Usage(), None
    if not isinstance(raw, Mapping):
        return Usage(), _malformed(stream=stream)
    usage = Usage()
    token_fields = {"prompt_tokens", "completion_tokens", "total_tokens"}
    for key, value in raw.items():
        if not isinstance(key, str):
            return Usage(), _malformed(stream=stream)
        if key in token_fields:
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 0
            ):
                return Usage(), _malformed(stream=stream)
        usage[key] = value
    return usage, None


def _normalize_messages(
    messages: Any, prompt: str | None
) -> list[dict[str, str]]:
    if messages is None:
        if prompt is None:
            raise DeepSeekRequestError("A prompt or messages must be provided")
        if not isinstance(prompt, str):
            raise DeepSeekRequestError("prompt must be a string")
        source: Any = prompt
    else:
        if prompt is not None:
            raise DeepSeekRequestError(
                "Provide either messages or prompt, not both"
            )
        source = messages

    if isinstance(source, str):
        return [{"role": "user", "content": source}]
    if isinstance(source, Mapping):
        source = [source]
    if isinstance(source, (bytes, bytearray)) or not isinstance(source, Sequence):
        raise DeepSeekRequestError(
            "messages must be a string or a sequence of message objects"
        )
    if not source:
        raise DeepSeekRequestError("messages must not be empty")

    normalized: list[dict[str, str]] = []
    for item in source:
        if not isinstance(item, Mapping):
            raise DeepSeekRequestError("Each message must be an object")
        role = item.get("role")
        content = item.get("content")
        if not isinstance(role, str) or not role:
            raise DeepSeekRequestError(
                "Each message must have a non-empty string role"
            )
        if not isinstance(content, str):
            raise DeepSeekRequestError(
                "Each message must have string content"
            )
        normalized.append({"role": role, "content": content})
    return normalized


def _parse_non_stream_body(body: bytes) -> tuple[str, Usage]:
    data, decode_error = _decode_json(body, stream=False)
    if decode_error is not None:
        raise decode_error
    if not isinstance(data, Mapping):
        raise DeepSeekResponseError("DeepSeek response was malformed")
    if "error" in data:
        raise DeepSeekResponseError("DeepSeek returned an error response")

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise DeepSeekResponseError("DeepSeek response was malformed")
    choice = choices[0]
    if not isinstance(choice, Mapping):
        raise DeepSeekResponseError("DeepSeek response was malformed")
    message = choice.get("message")
    if not isinstance(message, Mapping):
        raise DeepSeekResponseError("DeepSeek response was malformed")
    content = message.get("content")
    if not isinstance(content, str):
        raise DeepSeekResponseError("DeepSeek response was malformed")

    usage, usage_error = _parse_usage(data.get("usage"), stream=False)
    if usage_error is not None:
        raise usage_error
    return content, usage


async def _consume_stream(response: httpx.Response) -> tuple[str, Usage]:
    parts: list[str] = []
    usage = Usage()
    saw_choice = False
    saw_done = False
    failure: DeepSeekError | None = None

    try:
        async for raw_line in response.aiter_lines():
            line = raw_line.rstrip("\r")
            if not line:
                continue
            if line.startswith(":"):
                continue
            if not line.startswith("data:"):
                field = line.split(":", 1)[0]
                if field in ("event", "id", "retry"):
                    continue
                failure = _malformed(stream=True)
                break

            data_text = line[5:]
            if data_text.startswith(" "):
                data_text = data_text[1:]
            data_text = data_text.strip()
            if not data_text:
                failure = _malformed(stream=True)
                break
            if data_text == "[DONE]":
                saw_done = True
                break

            chunk, decode_error = _decode_json(data_text, stream=True)
            if decode_error is not None:
                failure = decode_error
                break
            if not isinstance(chunk, Mapping):
                failure = _malformed(stream=True)
                break
            if "error" in chunk:
                failure = DeepSeekResponseError("DeepSeek returned an error response")
                break

            usage_raw = chunk.get("usage")
            if usage_raw is not None:
                parsed_usage, usage_error = _parse_usage(usage_raw, stream=True)
                if usage_error is not None:
                    failure = usage_error
                    break
                usage = parsed_usage

            choices = chunk.get("choices")
            if choices is None and usage_raw is not None:
                choices = []
            if not isinstance(choices, list):
                failure = _malformed(stream=True)
                break
            if not choices:
                if usage_raw is None:
                    failure = _malformed(stream=True)
                    break
                continue

            saw_choice = True
            for choice in choices:
                if not isinstance(choice, Mapping):
                    failure = _malformed(stream=True)
                    break
                delta = choice.get("delta")
                if not isinstance(delta, Mapping):
                    failure = _malformed(stream=True)
                    break
                content = delta.get("content")
                if content is not None:
                    if not isinstance(content, str):
                        failure = _malformed(stream=True)
                        break
                    if content:
                        parts.append(content)
                finish_reason = choice.get("finish_reason")
                if finish_reason is not None and not isinstance(
                    finish_reason, str
                ):
                    failure = _malformed(stream=True)
                    break
            if failure is not None:
                break
    except httpx.TimeoutException:
        raise
    except httpx.HTTPError:
        failure = DeepSeekTruncatedStreamError(
            "DeepSeek stream was truncated before completion"
        )
    except (UnicodeError, ValueError):
        failure = _malformed(stream=True)

    if failure is not None:
        raise failure
    if not saw_done:
        raise DeepSeekTruncatedStreamError(
            "DeepSeek stream was truncated before completion"
        )
    if not saw_choice:
        raise _malformed(stream=True)
    return "".join(parts), usage


class DeepSeekTextProvider:
    """Asynchronous DeepSeek text adapter using the chat-completions API."""

    def __init__(
        self,
        config: Mapping[str, Any] | str | Path | None = None,
        *,
        config_path: str | Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        timeout: float | None = None,
        env: Mapping[str, str] | None = None,
        environ: Mapping[str, str] | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        api_key_env: str | None = None,
    ) -> None:
        if config is not None:
            section = _extract_text_generation_section(config)
        elif config_path is not None:
            section = load_text_generation_config(config_path)
        else:
            section = load_text_generation_config()

        configured_base_url = (
            base_url if base_url is not None else section.get("baseUrl")
        )
        self._base_url = _require_non_empty_string(
            configured_base_url, "DeepSeek baseUrl must be a non-empty string"
        ).rstrip("/")
        if not (
            self._base_url.startswith("https://")
            or self._base_url.startswith("http://")
        ):
            raise DeepSeekConfigError(
                "DeepSeek baseUrl must use http:// or https://"
            )
        self._chat_completions_url = f"{self._base_url}/chat/completions"

        configured_model = model if model is not None else section.get("model")
        if configured_model is None:
            configured_model = DEFAULT_MODEL
        self._model = _require_non_empty_string(
            configured_model, "DeepSeek model must be a non-empty string"
        )

        configured_key_env = (
            api_key_env
            if api_key_env is not None
            else section.get("apiKeyEnv", DEFAULT_API_KEY_ENV)
        )
        self._api_key_env = _require_non_empty_string(
            configured_key_env,
            "DeepSeek apiKeyEnv must be a non-empty string",
        )

        configured_timeout = section.get("timeout")
        if timeout is not None:
            self._timeout = _normalize_timeout(timeout, DeepSeekConfigError)
        elif configured_timeout is not None:
            self._timeout = _normalize_timeout(
                configured_timeout, DeepSeekConfigError
            )
        else:
            self._timeout = DEFAULT_TIMEOUT_SECONDS

        realtime = section.get("realtime")
        if realtime is not None and not isinstance(realtime, Mapping):
            raise DeepSeekConfigError(
                "DeepSeek textGeneration.realtime must be an object"
            )
        configured_stream = (
            realtime.get("stream", False)
            if isinstance(realtime, Mapping)
            else False
        )
        if not isinstance(configured_stream, bool):
            raise DeepSeekConfigError(
                "DeepSeek realtime.stream must be a boolean"
            )
        self._default_stream = configured_stream

        if env is not None:
            if not isinstance(env, Mapping):
                raise DeepSeekConfigError("env must be a mapping")
            self._env: Mapping[str, str] = env
        elif environ is not None:
            if not isinstance(environ, Mapping):
                raise DeepSeekConfigError("environ must be a mapping")
            self._env = environ
        else:
            self._env = os.environ

        if api_key is not None and not isinstance(api_key, str):
            raise DeepSeekConfigError("api_key must be a string")
        self._explicit_api_key = api_key

        if client is not None and not isinstance(client, httpx.AsyncClient):
            raise DeepSeekConfigError("client must be an httpx.AsyncClient")
        self._client: httpx.AsyncClient | None = client
        if transport is not None:
            self._transport: httpx.AsyncBaseTransport | None = transport
        elif client is not None:
            self._transport = getattr(client, "_transport", None)
        else:
            self._transport = None

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def model(self) -> str:
        return self._model

    @property
    def api_key_env(self) -> str:
        return self._api_key_env

    @property
    def timeout(self) -> float:
        return self._timeout

    @property
    def default_stream(self) -> bool:
        return self._default_stream

    @property
    def client(self) -> httpx.AsyncClient | None:
        return self._client

    async def __aenter__(self) -> "DeepSeekTextProvider":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        await self.aclose()
        return False

    async def aclose(self) -> None:
        """Close the currently associated HTTP client, if still open."""

        client = self._client
        if client is not None and not client.is_closed:
            await client.aclose()

    async def close(self) -> None:
        await self.aclose()

    def _resolve_api_key(self) -> str:
        if self._explicit_api_key is not None:
            candidate: Any = self._explicit_api_key
        else:
            candidate = self._env.get(self._api_key_env)
        if not isinstance(candidate, str) or not candidate.strip():
            raise DeepSeekConfigError(
                "DeepSeek API key is missing from environment variable "
                f"{self._api_key_env}"
            )
        key = candidate.strip()
        if "\r" in key or "\n" in key:
            raise DeepSeekConfigError("DeepSeek API key is invalid")
        return key

    def _resolve_stream_flag(self, stream: bool | None) -> bool:
        if stream is None:
            return self._default_stream
        if not isinstance(stream, bool):
            raise DeepSeekRequestError("stream must be a boolean")
        return stream

    def _resolve_request_timeout(self, timeout: float | None) -> float:
        if timeout is None:
            return self._timeout
        return _normalize_timeout(timeout, DeepSeekRequestError)

    def _acquire_client(self, timeout: float) -> httpx.AsyncClient:
        if self._client is not None and not self._client.is_closed:
            return self._client
        client = httpx.AsyncClient(
            transport=self._transport,
            timeout=httpx.Timeout(timeout),
        )
        self._client = client
        return client

    async def _close_after_request(self, client: httpx.AsyncClient) -> None:
        if client.is_closed:
            return
        try:
            await client.aclose()
        except Exception:
            pass

    async def _execute_request(
        self,
        messages: list[dict[str, str]],
        *,
        stream: bool,
        timeout: float,
    ) -> GenerationResult:
        api_key = self._resolve_api_key()
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
        }
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "stream": stream,
            "thinking": {"type": "disabled"},
        }
        if stream:
            payload["stream_options"] = {"include_usage": True}

        client = self._acquire_client(timeout)
        http_timeout = httpx.Timeout(timeout)
        try:
            if stream:
                async with client.stream(
                    "POST",
                    self._chat_completions_url,
                    headers=headers,
                    json=payload,
                    timeout=http_timeout,
                ) as response:
                    if not (200 <= response.status_code < 300):
                        raise DeepSeekHTTPError(response.status_code)
                    text, usage = await _consume_stream(response)
                return GenerationResult(text=text, usage=usage)

            response = await client.post(
                self._chat_completions_url,
                headers=headers,
                json=payload,
                timeout=http_timeout,
            )
            if not (200 <= response.status_code < 300):
                raise DeepSeekHTTPError(response.status_code)
            text, usage = _parse_non_stream_body(response.content)
            return GenerationResult(text=text, usage=usage)
        finally:
            await self._close_after_request(client)

    async def generate(
        self,
        messages: Any = None,
        *,
        prompt: str | None = None,
        stream: bool | None = None,
        timeout: float | None = None,
    ) -> GenerationResult:
        """Generate text and return structured text and token usage.

        ``messages`` may be a string prompt, a single message mapping, or a
        sequence of chat messages. ``stream`` overrides the configured default.
        """

        normalized_messages = _normalize_messages(messages, prompt)
        stream_flag = self._resolve_stream_flag(stream)
        effective_timeout = self._resolve_request_timeout(timeout)

        result: GenerationResult | None = None
        error: DeepSeekError | None = None
        try:
            result = await asyncio.wait_for(
                self._execute_request(
                    normalized_messages,
                    stream=stream_flag,
                    timeout=effective_timeout,
                ),
                timeout=effective_timeout,
            )
        except asyncio.CancelledError:
            raise
        except DeepSeekError:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            error = DeepSeekTimeoutError("DeepSeek request timed out")
        except httpx.TimeoutException:
            error = DeepSeekTimeoutError("DeepSeek request timed out")
        except httpx.HTTPError:
            error = DeepSeekTransportError(
                "DeepSeek request failed due to a transport error"
            )
        except Exception:
            error = DeepSeekError("DeepSeek request failed")

        if error is not None:
            raise error
        if result is None:  # pragma: no cover - defensive
            raise DeepSeekError("DeepSeek request failed")
        return result

    async def complete(
        self,
        messages: Any = None,
        *,
        prompt: str | None = None,
        stream: bool | None = None,
        timeout: float | None = None,
    ) -> GenerationResult:
        return await self.generate(
            messages, prompt=prompt, stream=stream, timeout=timeout
        )

    async def chat(
        self,
        messages: Any = None,
        *,
        prompt: str | None = None,
        stream: bool | None = None,
        timeout: float | None = None,
    ) -> GenerationResult:
        return await self.generate(
            messages, prompt=prompt, stream=stream, timeout=timeout
        )

    async def generate_text(
        self,
        messages: Any = None,
        *,
        prompt: str | None = None,
        stream: bool | None = None,
        timeout: float | None = None,
    ) -> GenerationResult:
        return await self.generate(
            messages, prompt=prompt, stream=stream, timeout=timeout
        )

    async def generate_stream(
        self,
        messages: Any = None,
        *,
        prompt: str | None = None,
        timeout: float | None = None,
    ) -> GenerationResult:
        return await self.generate(
            messages, prompt=prompt, stream=True, timeout=timeout
        )

    async def stream(
        self,
        messages: Any = None,
        *,
        prompt: str | None = None,
        timeout: float | None = None,
    ) -> GenerationResult:
        return await self.generate(
            messages, prompt=prompt, stream=True, timeout=timeout
        )


# Compatibility aliases for alternative adapter naming.
DeepSeekProvider = DeepSeekTextProvider
DeepSeekTextAdapter = DeepSeekTextProvider
DeepSeekAdapter = DeepSeekTextProvider


def create_deepseek_provider(
    config: Mapping[str, Any] | str | Path | None = None,
    **kwargs: Any,
) -> DeepSeekTextProvider:
    return DeepSeekTextProvider(config=config, **kwargs)


__all__ = [
    "DEFAULT_API_KEY_ENV",
    "DEFAULT_MODEL",
    "DEFAULT_TIMEOUT_SECONDS",
    "DeepSeekAdapter",
    "DeepSeekConfigError",
    "DeepSeekError",
    "DeepSeekHTTPError",
    "DeepSeekHTTPStatusError",
    "DeepSeekMalformedResponseError",
    "DeepSeekProvider",
    "DeepSeekProviderError",
    "DeepSeekRequestError",
    "DeepSeekResponseError",
    "DeepSeekStreamError",
    "DeepSeekTextAdapter",
    "DeepSeekTextProvider",
    "DeepSeekTextResult",
    "DeepSeekTimeout",
    "DeepSeekTimeoutError",
    "DeepSeekTransportError",
    "DeepSeekTruncatedStreamError",
    "GenerationResult",
    "TextGenerationResult",
    "Usage",
    "create_deepseek_provider",
    "load_text_generation_config",
]
