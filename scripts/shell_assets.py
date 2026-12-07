"""Stage the host's Oh My Zsh setup for VM bootstrap."""

from __future__ import annotations

import shutil
from pathlib import Path

BUILTIN_PLUGINS = ("git", "z")
CUSTOM_PLUGINS = ("zsh-autosuggestions", "zsh-syntax-highlighting")
THEME = "robbyrussell"


def shell_source() -> Path:
    source = Path.home() / ".oh-my-zsh"
    required = [source / "oh-my-zsh.sh", source / "themes" / f"{THEME}.zsh-theme"]
    required.extend(
        source / "plugins" / name / f"{name}.plugin.zsh" for name in BUILTIN_PLUGINS
    )
    required.extend(
        source / "custom" / "plugins" / name / f"{name}.plugin.zsh"
        for name in CUSTOM_PLUGINS
    )
    for path in required:
        if not path.is_file():
            raise ValueError(f"host Oh My Zsh is missing {path.relative_to(source)}")
    return source


def stage_shell(source: Path, iso: Path, env: dict[str, str] | None = None) -> None:
    target = iso / "oh-my-zsh"
    if target.exists():
        shutil.rmtree(target)

    def ignore(path: str, names: list[str]) -> set[str]:
        excluded = {".git"}
        if Path(path) == source:
            excluded.update(("cache", "custom", "log"))
        return excluded.intersection(names)

    shutil.copytree(source, target, ignore=ignore, symlinks=True)
    for name in CUSTOM_PLUGINS:
        shutil.copytree(
            source / "custom" / "plugins" / name,
            target / "custom" / "plugins" / name,
            ignore=shutil.ignore_patterns(".git"),
            symlinks=True,
        )

    plugins = " ".join((*BUILTIN_PLUGINS, *CUSTOM_PLUGINS))
    (iso / "zshrc").write_text(
        f'export ZSH="$HOME/.oh-my-zsh"\nZSH_THEME="{THEME}"\n'
        f'plugins=({plugins})\nsource "$ZSH/oh-my-zsh.sh"\n'
    )
    exports = "".join(f'export {key}="{value}"\n' for key, value in (env or {}).items())
    (iso / "zshenv").write_text(f'typeset -U path\npath=("$HOME/.local/bin" $path)\n{exports}')
