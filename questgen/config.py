"""Configuration loading for the quest generation pipeline.

The pipeline reads a small TOML file (``questgen.toml`` by default) and allows
environment overrides for model names, endpoints, and paths.  Keeping the
configuration explicit makes it possible to switch models without editing task
code and to run the same commands in development and CI.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

DEFAULT_CONFIG_NAME = "questgen.toml"
DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"


class ConfigError(ValueError):
    """Raised when the questgen configuration is missing or invalid."""


@dataclass(frozen=True)
class LLMConfig:
    provider: str = "ollama"
    base_url: str = DEFAULT_OLLAMA_BASE_URL
    timeout_seconds: float = 180.0
    max_retries: int = 2


@dataclass(frozen=True)
class ModelsConfig:
    english: str = "qwen3:8b"
    hebrew: str = "aya-expanse:8b"
    summary: str = "aya-expanse:8b"
    quiz: str = "qwen3:8b"

    def required(self) -> tuple[str, ...]:
        """Return the unique model names the pipeline expects to be installed."""
        return tuple(dict.fromkeys((self.english, self.hebrew, self.summary, self.quiz)))


@dataclass(frozen=True)
class GenerationConfig:
    temperature: float = 0.2
    seed: int = 42
    num_ctx: int = 8192


@dataclass(frozen=True)
class PathsConfig:
    content: Path = Path("content")
    quests: Path = Path("quests")
    prompts: Path = Path("questgen/prompts")
    runs: Path = Path(".local/questgen/runs")
    locks: Path = Path(".local/questgen/locks")
    db: Path = Path("distantlife.db")


@dataclass(frozen=True)
class Config:
    root: Path
    config_path: Path | None
    llm: LLMConfig
    models: ModelsConfig
    generation: GenerationConfig
    paths: PathsConfig

    def resolve(self, path: Path) -> Path:
        """Resolve a configured path relative to the project root."""
        expanded = path.expanduser()
        return expanded if expanded.is_absolute() else (self.root / expanded)


def load_config(
    config_path: str | Path | None = None,
    *,
    root: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Config:
    """Load questgen configuration.

    Args:
        config_path: Optional explicit path.  Relative paths are resolved against
            ``root``.  When omitted, ``QUESTGEN_CONFIG`` is used if set, otherwise
            ``<root>/questgen.toml`` is used when it exists.
        root: Project root.  Defaults to the current working directory.
        environ: Environment mapping.  Defaults to ``os.environ``.  Useful for
            tests that need deterministic overrides.
    """
    env = os.environ if environ is None else environ
    root_path = Path(root).expanduser().resolve() if root is not None else Path.cwd().resolve()

    selected = config_path if config_path is not None else env.get("QUESTGEN_CONFIG") or None
    loaded_path: Path | None = None
    if selected is None:
        candidate = root_path / DEFAULT_CONFIG_NAME
        if candidate.is_file():
            loaded_path = candidate.resolve()
    else:
        candidate = Path(selected).expanduser()
        if not candidate.is_absolute():
            candidate = root_path / candidate
        if not candidate.is_file():
            raise ConfigError(f"config file not found: {candidate}")
        loaded_path = candidate.resolve()

    if loaded_path is not None:
        root_path = loaded_path.parent

    data: dict[str, Any] = {}
    if loaded_path is not None:
        try:
            data = tomllib.loads(loaded_path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"invalid TOML in {loaded_path}: {exc}") from exc

    llm_section = _section(data, "llm")
    models_section = _section(data, "models")
    generation_section = _section(data, "generation")
    paths_section = _section(data, "paths")

    provider = _string(
        _pick(env, "QUESTGEN_LLM_PROVIDER", llm_section, "provider", "ollama"),
        "llm.provider",
    )
    base_url = _string(
        _pick(
            env,
            "QUESTGEN_LLM_BASE_URL",
            llm_section,
            "base_url",
            DEFAULT_OLLAMA_BASE_URL,
        ),
        "llm.base_url",
    )
    timeout_seconds = _float(
        _pick(env, "QUESTGEN_LLM_TIMEOUT_SECONDS", llm_section, "timeout_seconds", 180.0),
        "llm.timeout_seconds",
    )
    if timeout_seconds <= 0:
        raise ConfigError("llm.timeout_seconds must be greater than zero")

    max_retries = _int(
        _pick(env, "QUESTGEN_LLM_MAX_RETRIES", llm_section, "max_retries", 2),
        "llm.max_retries",
    )
    if max_retries < 0:
        raise ConfigError("llm.max_retries must be zero or greater")

    models = ModelsConfig(
        english=_string(
            _pick(env, "QUESTGEN_MODELS_ENGLISH", models_section, "english", "qwen3:8b"),
            "models.english",
        ),
        hebrew=_string(
            _pick(
                env,
                "QUESTGEN_MODELS_HEBREW",
                models_section,
                "hebrew",
                "aya-expanse:8b",
            ),
            "models.hebrew",
        ),
        summary=_string(
            _pick(
                env,
                "QUESTGEN_MODELS_SUMMARY",
                models_section,
                "summary",
                "aya-expanse:8b",
            ),
            "models.summary",
        ),
        quiz=_string(
            _pick(env, "QUESTGEN_MODELS_QUIZ", models_section, "quiz", "qwen3:8b"),
            "models.quiz",
        ),
    )

    temperature = _float(
        _pick(env, "QUESTGEN_GENERATION_TEMPERATURE", generation_section, "temperature", 0.2),
        "generation.temperature",
    )
    if temperature < 0 or temperature > 2:
        raise ConfigError("generation.temperature must be between 0 and 2")

    seed = _int(
        _pick(env, "QUESTGEN_GENERATION_SEED", generation_section, "seed", 42),
        "generation.seed",
    )

    num_ctx = _int(
        _pick(env, "QUESTGEN_GENERATION_NUM_CTX", generation_section, "num_ctx", 8192),
        "generation.num_ctx",
    )
    if num_ctx <= 0:
        raise ConfigError("generation.num_ctx must be greater than zero")

    paths = PathsConfig(
        content=Path(
            _string(
                _pick(env, "QUESTGEN_CONTENT_DIR", paths_section, "content", "content"),
                "paths.content",
            )
        ),
        quests=Path(
            _string(
                _pick(env, "QUESTGEN_QUESTS_DIR", paths_section, "quests", "quests"),
                "paths.quests",
            )
        ),
        prompts=Path(
            _string(
                _pick(env, "QUESTGEN_PROMPTS_DIR", paths_section, "prompts", "questgen/prompts"),
                "paths.prompts",
            )
        ),
        runs=Path(
            _string(
                _pick(env, "QUESTGEN_RUNS_DIR", paths_section, "runs", ".local/questgen/runs"),
                "paths.runs",
            )
        ),
        locks=Path(
            _string(
                _pick(env, "QUESTGEN_LOCKS_DIR", paths_section, "locks", ".local/questgen/locks"),
                "paths.locks",
            )
        ),
        db=Path(
            _string(
                _pick(env, "QUESTGEN_DB_PATH", paths_section, "db", "distantlife.db"),
                "paths.db",
            )
        ),
    )

    return Config(
        root=root_path,
        config_path=loaded_path,
        llm=LLMConfig(
            provider=provider,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        ),
        models=models,
        generation=GenerationConfig(
            temperature=temperature,
            seed=seed,
            num_ctx=num_ctx,
        ),
        paths=paths,
    )


def _section(data: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a TOML table")
    return value


def _pick(
    env: Mapping[str, str],
    env_key: str,
    section: Mapping[str, Any],
    key: str,
    default: Any,
) -> Any:
    if env_key in env:
        return env[env_key]
    return section.get(key, default)


def _string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{label} must be a non-empty string")
    return value.strip()


def _float(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ConfigError(f"{label} must be a number")
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{label} must be a number") from exc


def _int(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise ConfigError(f"{label} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError as exc:
            raise ConfigError(f"{label} must be an integer") from exc
    raise ConfigError(f"{label} must be an integer")
