"""Test doubles for the quest generation pipeline."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from copy import deepcopy
from typing import Any

from questgen.client import ModelInfo


class FakeLLMClient:
    """A deterministic client for tests and offline development.

    ``responses`` may contain dictionaries (returned as deep copies), callables
    (called with the ``generate`` keyword arguments), or exceptions (raised).
    """

    def __init__(
        self,
        responses: Iterable[Any] | None = None,
        models: Iterable[str | ModelInfo] | None = None,
    ) -> None:
        self._responses = list(responses or [])
        self._models = [
            ModelInfo(name=model) if isinstance(model, str) else model
            for model in (models or [])
        ]
        self.calls: list[dict[str, Any]] = []

    def list_models(self) -> list[ModelInfo]:
        return list(self._models)

    def generate(
        self,
        *,
        model: str,
        system: str,
        user: str,
        schema: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        call = {
            "model": model,
            "system": system,
            "user": user,
            "schema": schema,
            "options": options,
        }
        self.calls.append(call)

        if not self._responses:
            raise AssertionError("FakeLLMClient has no responses left")

        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        if isinstance(response, Callable):
            return response(**call)
        if isinstance(response, dict):
            return deepcopy(response)
        raise TypeError(f"unsupported fake response type: {type(response)!r}")


__all__ = ["FakeLLMClient"]
