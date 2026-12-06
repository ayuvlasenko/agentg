from pathlib import Path

from agentg.reference import bundled_reference, command_reference


def test_bundled_reference_is_what_help_prints_now():
    stale = "the reference is stale, rewrite it with: uv run python -m agentg.reference"

    assert bundled_reference().read_text() == command_reference(), stale


def test_reference_reads_the_same_on_every_machine(monkeypatch, tmp_path):
    here = command_reference()
    monkeypatch.setenv("HOME", str(tmp_path))

    assert str(Path.home()) not in here
    assert "[default: (~/.claude/skills)]" in here


def test_reference_has_a_section_for_every_command_and_subcommand():
    reference = command_reference()

    for command in ("agentg send", "agentg chat delete", "agentg account list", "agentg skill install"):
        assert f"\n## {command}\n" in reference
