# agentg

## Commands

- `uv sync`, `uv run pytest`, `uv run ruff check src tests`, `uv run ruff format src tests`
- An `agentg` on `PATH` installed with `uv tool install --editable` runs the checkout it was installed from. In a worktree, run the worktree's own code with `uv run agentg`.

## Contract

- The JSON output, the exit codes, the command flags and the scenario format are what agents depend on. A change to any of them is breaking.
- A behavior change updates the command's `--help` and `src/agentg/skill/SKILL.md` in the same commit, and `README.md` wherever it describes that behavior.
- `README.md` is for people: what agentg is, the quick start, using it through an agent, and reference a person needs. The full command reference lives in `--help` and `SKILL.md`; do not copy it into the README.

## Releases

- Only on request: `uv version --bump <part>`, put the new tag into the install command in `README.md`, commit, tag `vX.Y.Z` equal to `project.version`, push the tag.
- While the version is 0.x, a breaking change bumps minor, any other change bumps patch.
