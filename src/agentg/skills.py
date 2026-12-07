import shutil
import sys
from importlib import resources
from pathlib import Path

from agentg.config import editing_config, load_config
from agentg.errors import AgentgError

HOMEBREW_SKILL = Path("share", "agentg", "skill")


def install(skills_dir: Path) -> dict:
    target, formula_skill = _install_into(skills_dir.resolve() / "agentg")
    with editing_config() as config:
        config["skill_folders"] = sorted({*config.get("skill_folders", []), str(target)})
    return {"installed": str(target)} | ({"linked_to": str(formula_skill)} if formula_skill else {})


def update() -> dict:
    present = [
        folder for folder in installed_folders() if folder.is_symlink() or (folder / "SKILL.md").is_file()
    ]
    return {"updated": [str(_install_into(folder)[0]) for folder in present]}


def remove(skills_dir: Path) -> dict:
    target = skills_dir.resolve() / "agentg"
    installed = {target, target.resolve()} & set(installed_folders())
    if not installed:
        raise AgentgError("skill_not_installed", f"skill install did not put the skill into {target}")
    _delete(target)
    with editing_config() as config:
        config["skill_folders"] = sorted(
            {*config.get("skill_folders", [])} - {str(folder) for folder in installed}
        )
    return {"removed": str(target)}


def outdated() -> list[str]:
    files = _bundled().iterdir()
    bundled = {file.name: file.read_text() for file in files if file.is_file()}
    copies = [folder for folder in installed_folders() if (folder / "SKILL.md").is_file()]
    return [str(folder) for folder in copies if _differs(folder, bundled)]


def installed_folders() -> list[Path]:
    return [Path(folder) for folder in load_config().get("skill_folders", [])]


def _install_into(target: Path) -> tuple[Path, Path | None]:
    formula_skill = _homebrew_skill()
    if formula_skill:
        _link(target, formula_skill)
        return target, formula_skill
    return _copy(target), None


def _homebrew_skill() -> Path | None:
    keg = Path(sys.prefix).resolve().parent
    if keg.parent.name != "agentg" or keg.parent.parent.name != "Cellar":
        return None
    formula_skill = keg.parents[2] / "opt" / "agentg" / HOMEBREW_SKILL
    return formula_skill if formula_skill.resolve() == (keg / HOMEBREW_SKILL).resolve() else None


def _link(target: Path, formula_skill: Path) -> None:
    _delete(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(formula_skill, target_is_directory=True)


def _copy(target: Path) -> Path:
    if target.is_symlink() and (not target.exists() or target.resolve().match(f"*/{HOMEBREW_SKILL}")):
        target.unlink()
    target = target.resolve()
    with resources.as_file(_bundled()) as source:
        shutil.copytree(source, target, dirs_exist_ok=True)
    return target


def _delete(target: Path) -> None:
    if target.is_symlink():
        target.unlink()
    elif target.exists():
        shutil.rmtree(target)


def _bundled():
    return resources.files("agentg") / "skill"


def _differs(folder: Path, bundled: dict[str, str]) -> bool:
    return any(
        not (folder / name).is_file() or (folder / name).read_text() != text for name, text in bundled.items()
    )
