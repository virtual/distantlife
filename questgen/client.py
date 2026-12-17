"""HTTP client for the local Ollama model server.

The client is deliberately small: it lists installed models and performs one
structured chat completion.  Task code owns prompt construction, schema
validation, and retry-on-invalid-content; the client only retries transport
failures.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

import requests

from questgen.config import DEFAULT_OLLAMA_BASE_URL, Config


class LLMError(RuntimeError):
    """Raised when the model server cannot be reached or returns an error."""


class LLMResponseError(LLMError):
    """Raised when a model response is not the expected structured object."""


@dataclass(frozen=True)
class ModelInfo:
    name: str
    size: int | None = None
    digest: str | None = None
    modified_at: str | None = None


class LLMClient(Protocol):
    def list_models(self) -> list[ModelInfo]:
        """Return the models installed on the server."""

    def generate(
        self,
        *,
        model: str,
        system: str,
        user: str,
        schema: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return a structured JSON object from one chat completion."""


class OllamaClient:
    def __init__(
        self,
        base_url: str = DEFAULT_OLLAMA_BASE_URL,
        *,
        timeout_seconds: float = 180.0,
        max_retries: int = 2,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self._session = session or requests.Session()

    def list_models(self) -> list[ModelInfo]:
        response = self._request("GET", "/api/tags")
        try:
            payload = response.json()
        except ValueError as exc:
            raise LLMResponseError("Ollama /api/tags did not return JSON") from exc

        raw_models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(raw_models, list):
            raise LLMResponseError("Ollama /api/tags response is missing a models list")

        models: list[ModelInfo] = []
        for item in raw_models:
            if not isinstance(item, dict):
                continue
            name = item.get("name") or item.get("model")
            if not isinstance(name, str) or not name.strip():
                continue
            size = item.get("size")
            models.append(
                ModelInfo(
                    name=name.strip(),
                    size=size if isinstance(size, int) else None,
                    digest=item.get("digest") if isinstance(item.get("digest"), str) else None,
                    modified_at=(
                        item.get("modified_at")
                        if isinstance(item.get("modified_at"), str)
                        else None
                    ),
                )
            )
        return models

    def generate(
        self,
        *,
        model: str,
        system: str,
        user: str,
        schema: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            # Reasoning models can spend the whole context on thinking and
            # return an empty message.  These calls need structured JSON only.
            "think": False,
        }
        if schema is not None:
            payload["format"] = schema
        if options:
            payload["options"] = options

        response = self._request("POST", "/api/chat", json=payload)
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMResponseError("Ollama /api/chat did not return JSON") from exc

        message = data.get("message") if isinstance(data, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            thinking = message.get("thinking") if isinstance(message, dict) else None
            if isinstance(thinking, str) and thinking.strip():
                raise LLMResponseError(
                    "Ollama /api/chat returned reasoning but no message content; "
                    "disable thinking or increase the model context"
                )
            raise LLMResponseError("Ollama /api/chat response is missing message content")

        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise LLMResponseError("Ollama message content is not valid JSON") from exc

        if not isinstance(parsed, dict):
            raise LLMResponseError("Ollama message content must be a JSON object")
        return parsed

    def _request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        try:
            from tenacity import (
                Retrying,
                retry_if_exception_type,
                stop_after_attempt,
                wait_exponential,
            )
        except ImportError as exc:
            raise LLMError("tenacity is required for model retries; install it") from exc

        retryer = Retrying(
            stop=stop_after_attempt(self.max_retries + 1),
            wait=wait_exponential(multiplier=0.5, max=4),
            retry=retry_if_exception_type(requests.RequestException),
            reraise=True,
        )
        try:
            return retryer(self._request_once, method, path, **kwargs)
        except requests.RequestException as exc:
            raise LLMError(f"cannot reach Ollama at {self.base_url}: {exc}") from exc

    def _request_once(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        response = self._session.request(
            method,
            f"{self.base_url}{path}",
            timeout=self.timeout_seconds,
            **kwargs,
        )

        if response.status_code >= 400:
            body = (response.text or "").strip()[:500]
            raise LLMError(f"Ollama returned HTTP {response.status_code} for {path}: {body}")
        return response


def client_from_config(config: Config) -> LLMClient:
    """Build the configured model client."""
    if config.llm.provider == "ollama":
        return OllamaClient(
            base_url=config.llm.base_url,
            timeout_seconds=config.llm.timeout_seconds,
            max_retries=config.llm.max_retries,
        )
    raise LLMError(f"unsupported LLM provider: {config.llm.provider}")
