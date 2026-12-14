from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from questgen.client import OllamaClient
from questgen.config import (
    DEFAULT_OLLAMA_BASE_URL,
    ConfigError,
    ModelsConfig,
    load_config,
)


class QuestgenConfigTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)

    def tearDown(self):
        self._temp.cleanup()

    def write_config(self, text: str) -> Path:
        path = self.root / "questgen.toml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_defaults_without_config(self):
        config = load_config(root=self.root, environ={})

        self.assertIsNone(config.config_path)
        self.assertEqual("ollama", config.llm.provider)
        self.assertEqual(DEFAULT_OLLAMA_BASE_URL, config.llm.base_url)
        self.assertEqual(180.0, config.llm.timeout_seconds)
        self.assertEqual(2, config.llm.max_retries)
        self.assertEqual("qwen3:8b", config.models.english)
        self.assertEqual("aya-expanse:8b", config.models.hebrew)
        self.assertEqual("aya-expanse:8b", config.models.summary)
        self.assertEqual("qwen3:8b", config.models.quiz)
        self.assertEqual(0.2, config.generation.temperature)
        self.assertEqual(42, config.generation.seed)
        self.assertEqual(8192, config.generation.num_ctx)
        self.assertEqual(self.root.resolve(), config.root)
        self.assertEqual(self.root.resolve() / "content", config.resolve(config.paths.content))
        self.assertEqual(
            self.root.resolve() / ".local/questgen/locks",
            config.resolve(config.paths.locks),
        )

    def test_loads_toml_values(self):
        self.write_config(
            """
[llm]
provider = "ollama"
base_url = "http://example.test:1234"
timeout_seconds = 12.5
max_retries = 0

[models]
english = "english-model"
hebrew = "hebrew-model"
summary = "summary-model"
quiz = "quiz-model"

[generation]
temperature = 0.7
seed = 7
num_ctx = 1024

[paths]
content = "my-content"
quests = "my-quests"
prompts = "my-prompts"
runs = "my-runs"
locks = "my-locks"
db = "my.db"
"""
        )

        config = load_config(root=self.root, environ={})

        self.assertEqual("http://example.test:1234", config.llm.base_url)
        self.assertEqual(12.5, config.llm.timeout_seconds)
        self.assertEqual(0, config.llm.max_retries)
        self.assertEqual("english-model", config.models.english)
        self.assertEqual("hebrew-model", config.models.hebrew)
        self.assertEqual("summary-model", config.models.summary)
        self.assertEqual("quiz-model", config.models.quiz)
        self.assertEqual(0.7, config.generation.temperature)
        self.assertEqual(7, config.generation.seed)
        self.assertEqual(1024, config.generation.num_ctx)
        self.assertEqual(Path("my-content"), config.paths.content)
        self.assertEqual(Path("my-locks"), config.paths.locks)
        self.assertEqual(Path("my.db"), config.paths.db)

    def test_environment_overrides_file(self):
        self.write_config(
            """
[llm]
timeout_seconds = 99

[models]
english = "file-model"

[paths]
content = "file-content"
"""
        )

        config = load_config(
            root=self.root,
            environ={
                "QUESTGEN_LLM_TIMEOUT_SECONDS": "5",
                "QUESTGEN_MODELS_ENGLISH": "env-model",
                "QUESTGEN_CONTENT_DIR": "env-content",
                "QUESTGEN_GENERATION_NUM_CTX": "2048",
            },
        )

        self.assertEqual(5.0, config.llm.timeout_seconds)
        self.assertEqual("env-model", config.models.english)
        self.assertEqual(Path("env-content"), config.paths.content)
        self.assertEqual(2048, config.generation.num_ctx)

    def test_explicit_relative_config_path(self):
        self.write_config("[models]\nenglish = \"relative-model\"\n")

        config = load_config("questgen.toml", root=self.root, environ={})

        self.assertEqual((self.root / "questgen.toml").resolve(), config.config_path)
        self.assertEqual(self.root.resolve(), config.root)
        self.assertEqual("relative-model", config.models.english)

    def test_missing_explicit_config_raises(self):
        with self.assertRaises(ConfigError):
            load_config("missing.toml", root=self.root, environ={})

    def test_invalid_toml_raises(self):
        self.write_config("[models\nenglish = \"broken\"\n")

        with self.assertRaises(ConfigError):
            load_config(root=self.root, environ={})

    def test_invalid_values_raise(self):
        cases = {
            "empty model": '[models]\nenglish = ""\n',
            "temperature too high": "[generation]\ntemperature = 3\n",
            "negative temperature": "[generation]\ntemperature = -1\n",
            "zero context": "[generation]\nnum_ctx = 0\n",
            "zero timeout": "[llm]\ntimeout_seconds = 0\n",
            "negative retries": "[llm]\nmax_retries = -1\n",
            "empty base url": '[llm]\nbase_url = ""\n',
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                self.write_config(text)
                with self.assertRaises(ConfigError):
                    load_config(root=self.root, environ={})

    @unittest.skipUnless(
        os.name == "posix",
        "POSIX absolute paths are not absolute on Windows",
    )
    def test_absolute_paths_are_preserved(self):
        self.write_config('[paths]\ncontent = "/tmp/questgen-content"\n')

        config = load_config(root=self.root, environ={})

        self.assertEqual(
            Path("/tmp/questgen-content").resolve(),
            config.resolve(config.paths.content),
        )

    def test_models_required_is_unique_and_ordered(self):
        models = ModelsConfig(
            english="a",
            hebrew="a",
            summary="b",
            quiz="b",
        )

        self.assertEqual(("a", "b"), models.required())

    def test_ollama_client_default_uses_shared_base_url(self):
        self.assertEqual(DEFAULT_OLLAMA_BASE_URL, OllamaClient().base_url)


if __name__ == "__main__":
    unittest.main()
