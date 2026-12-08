"""Shared Pydantic models for quest generation.

The full authoring schema (lines, episodes, sentences, review state) lands in
the content-schema phase.  This module currently holds the small primitives
shared by the client and the first generation tasks.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Gender = Literal["male", "female"]
Locale = Literal["en", "he"]


class LLMOptions(BaseModel):
    """Options passed to the model server for one completion."""

    model_config = ConfigDict(extra="forbid")

    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    seed: int = 42
    num_ctx: int = Field(default=8192, gt=0)

    def to_ollama_options(self) -> dict[str, object]:
        return {
            "temperature": self.temperature,
            "seed": self.seed,
            "num_ctx": self.num_ctx,
        }


__all__ = ["Gender", "LLMOptions", "Locale"]
