import json
import shutil
import sys

from agentg import skills
from tests.test_cli import invoke


def test_skill_install_copies_the_bundled_skill(tmp_path):
    exit_code, stdout, _ = invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))

    installed = tmp_path / "skills" / "agentg" / "SKILL.md"
    assert exit_code == 0
    assert json.loads(stdout) == {"installed": str(installed.parent)}
    assert installed.read_text().startswith("---\nname: agentg\n")


def install_homebrew_formula(prefix, monkeypatch):
    keg = prefix / "Cellar" / "agentg" / "0.3.0"
    (keg / "libexec").mkdir(parents=True)
    (keg / "share" / "agentg" / "skill").mkdir(parents=True)
    (prefix / "opt").mkdir()
    (prefix / "opt" / "agentg").symlink_to(keg)
    monkeypatch.setattr(sys, "prefix", str(keg / "libexec"))
    return prefix / "opt" / "agentg" / "share" / "agentg" / "skill"


def test_skill_install_under_homebrew_replaces_a_copy_with_a_link_to_the_formula(tmp_path, monkeypatch):
    target = tmp_path / "skills" / "agentg"
    invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))
    formula_skill = install_homebrew_formula(tmp_path / "homebrew", monkeypatch)

    exit_code, stdout, _ = invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))

    assert exit_code == 0
    assert json.loads(stdout) == {"installed": str(target), "linked_to": str(formula_skill)}
    assert target.readlink() == formula_skill


def test_skill_install_without_homebrew_replaces_a_link_to_the_formula_with_a_copy(tmp_path):
    target = tmp_path / "skills" / "agentg"
    formula_skill = tmp_path / "homebrew" / "opt" / "agentg" / "share" / "agentg" / "skill"
    formula_skill.mkdir(parents=True)
    target.parent.mkdir()
    target.symlink_to(formula_skill)

    exit_code, stdout, _ = invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))

    assert exit_code == 0
    assert json.loads(stdout) == {"installed": str(target)}
    assert not target.is_symlink()
    assert (target / "SKILL.md").is_file()
    assert list(formula_skill.iterdir()) == []


def test_skill_install_without_homebrew_copies_into_a_folder_the_user_linked(tmp_path):
    linked = tmp_path / "dotfiles" / "agentg"
    linked.mkdir(parents=True)
    (tmp_path / "skills").mkdir()
    (tmp_path / "skills" / "agentg").symlink_to(linked)

    exit_code, stdout, _ = invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))

    assert exit_code == 0
    assert json.loads(stdout) == {"installed": str(linked)}
    assert (linked / "SKILL.md").is_file()


def test_skill_remove_deletes_the_copy_and_forgets_the_folder(tmp_path):
    target = tmp_path / "skills" / "agentg"
    invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))

    exit_code, stdout, _ = invoke("skill", "remove", "--skills-dir", str(tmp_path / "skills"))

    assert exit_code == 0
    assert json.loads(stdout) == {"removed": str(target)}
    assert not target.exists()
    assert skills.installed_folders() == []


def test_skill_remove_under_homebrew_deletes_the_link_and_keeps_the_formula(tmp_path, monkeypatch):
    target = tmp_path / "skills" / "agentg"
    formula_skill = install_homebrew_formula(tmp_path / "homebrew", monkeypatch)
    invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))

    exit_code, stdout, _ = invoke("skill", "remove", "--skills-dir", str(tmp_path / "skills"))

    assert exit_code == 0
    assert json.loads(stdout) == {"removed": str(target)}
    assert not target.is_symlink()
    assert formula_skill.is_dir()


def test_skill_remove_leaves_a_folder_that_skill_install_did_not_write_to(tmp_path):
    foreign = tmp_path / "projects" / "agentg"
    foreign.mkdir(parents=True)

    exit_code, _, stderr = invoke("skill", "remove", "--skills-dir", str(tmp_path / "projects"))

    assert exit_code == 1
    assert json.loads(stderr)["error"] == "skill_not_installed"
    assert foreign.is_dir()


def test_skill_update_installs_the_skill_again_into_every_folder_skill_install_wrote_to(tmp_path):
    claude, other = tmp_path / "claude", tmp_path / "other"
    for skills_dir in (claude, other):
        invoke("skill", "install", "--skills-dir", str(skills_dir))
    (other / "agentg" / "SKILL.md").write_text("an older skill")

    exit_code, stdout, _ = invoke("skill", "update")

    assert exit_code == 0
    assert sorted(json.loads(stdout)["updated"]) == [str(claude / "agentg"), str(other / "agentg")]
    assert (other / "agentg" / "SKILL.md").read_text() == (claude / "agentg" / "SKILL.md").read_text()
    assert "skill_outdated" not in json.loads(invoke("account", "list")[1])


def test_skill_update_installs_nothing_when_skill_install_was_never_run():
    exit_code, stdout, _ = invoke("skill", "update")

    assert exit_code == 0
    assert json.loads(stdout) == {"updated": []}


def test_skill_update_skips_a_folder_whose_skill_was_deleted_by_hand(tmp_path):
    kept, deleted = tmp_path / "kept", tmp_path / "deleted"
    for skills_dir in (kept, deleted):
        invoke("skill", "install", "--skills-dir", str(skills_dir))
    shutil.rmtree(deleted / "agentg")

    exit_code, stdout, _ = invoke("skill", "update")

    assert exit_code == 0
    assert json.loads(stdout) == {"updated": [str(kept / "agentg")]}
    assert not (deleted / "agentg").exists()


def test_skill_update_under_homebrew_replaces_a_copy_with_a_link_to_the_formula(tmp_path, monkeypatch):
    target = tmp_path / "skills" / "agentg"
    invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))
    formula_skill = install_homebrew_formula(tmp_path / "homebrew", monkeypatch)

    exit_code, stdout, _ = invoke("skill", "update")

    assert exit_code == 0
    assert json.loads(stdout) == {"updated": [str(target)]}
    assert target.readlink() == formula_skill


def test_account_list_names_an_installed_skill_that_fell_behind(tmp_path):
    folders = ("kept", "changed", "old_reference", "removed")
    kept, changed, old_reference, removed = (tmp_path / name for name in folders)
    for skills_dir in (kept, changed, old_reference, removed):
        invoke("skill", "install", "--skills-dir", str(skills_dir))
    up_to_date = json.loads(invoke("account", "list")[1])

    (changed / "agentg" / "SKILL.md").write_text("an older skill")
    (old_reference / "agentg" / "reference.md").write_text("the commands of an older version")
    (removed / "agentg" / "SKILL.md").unlink()
    behind = json.loads(invoke("account", "list")[1])

    assert "skill_outdated" not in up_to_date
    assert sorted(behind["skill_outdated"]) == [str(changed / "agentg"), str(old_reference / "agentg")]
