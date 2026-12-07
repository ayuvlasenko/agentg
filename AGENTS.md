# agentg

## Commands

- `uv sync`, `uv run pytest`, `uv run ruff check src tests`, `uv run ruff format src tests`
- `.github/workflows/checks.yml` runs ruff and pytest on every push to `main` and every pull request, on the lowest Python that `requires-python` allows and on the newest release. Update its matrix when either changes.
- `uv run python -m agentg.reference` rewrites `src/agentg/skill/reference.md` from the `--help` of every command. A test fails while the file is stale.
- An `agentg` on `PATH` installed with `uv tool install --editable` runs the checkout it was installed from. In a worktree, run the worktree's own code with `uv run agentg`.

## Architecture

- `docs/architecture.md` maps the modules, follows a command from the command line to its JSON and explains how a bot's reaction is collected. Read it before changing `watch.py`, `reaction.py`, `clicks.py`, `locks.py` or `session.py`, and update it in the same commit when a responsibility moves between modules.

## Contract

- The JSON output, the exit codes, the command flags and the scenario format are what agents depend on. A change to any of them is breaking.
- A behavior change updates the command's `--help` and regenerates `reference.md` in the same commit, and `src/agentg/skill/SKILL.md` and `README.md` wherever they describe that behavior.
- What a command takes, argument by argument and flag by flag, is stated once, in its `--help`; `reference.md` carries it to the agent. `SKILL.md` says what the commands are for, what comes back and where a bot or Telegram surprises. Do not restate a flag there.
- `README.md` is for people: what agentg is, the quick start, using it through an agent, and reference a person needs. Do not copy the command reference into it.

## Releases

- Only on request: `uv version --bump <part>`, put the new tag into the install command in `README.md`, commit, tag `vX.Y.Z` equal to `project.version`, push the tag.
- The pushed tag runs `.github/workflows/release.yml`, which creates the GitHub release that mise installs as `latest`.
- The pushed tag also runs `.github/workflows/homebrew.yml`, which points the formula in `ayuvlasenko/homebrew-tap` at the tag, regenerates its Python resources, installs and tests it, and pushes it. It needs the `HOMEBREW_TAP_TOKEN` secret with write access to that repository.
- While the version is 0.x, a breaking change bumps minor, any other change bumps patch.
