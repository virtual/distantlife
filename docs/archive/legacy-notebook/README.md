# Legacy story-generation notebook

This directory preserves the original Jupyter/Ollama story-generation tooling
for historical reference only. It is no longer part of the authoring workflow.

Use the admin UI and the `questgen` pipeline instead:

- `docs/quest-authoring-pipeline.md` — workflow, validation, and publish gates
- `scripts/questgen` — doctor, generation, validation, worker, and publish CLI
- `/admin/quests/` — quest line, episode, Hebrew, summary, quiz, and publish screens

The notebook and its prompt reference were moved here from `notebooks/`. Large
generated notebook outputs were archived outside the repository under
`.local/archive/legacy-notebook-assets/`. The old `garden_adventure` prompt
example from `docs/ollama-prompts/` was moved here as `story-generation.md`.
