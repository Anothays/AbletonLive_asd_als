"""Création d'un dossier de projet Ableton Live complet et autonome."""

from __future__ import annotations

import shutil
from itertools import chain, count
from pathlib import Path
from typing import Sequence

from .live_set import PROJECT_MARKER, AudioSource, LiveSet, build_clip

IMPORTED_SAMPLES = Path("Samples", "Imported")
FORBIDDEN_CHARACTERS = "/:\\"


def create_project(name: str, audio: Sequence[Path], parent: Path) -> Path:
    """Crée « <name> Project » avec son Set et une copie des samples. En cas d'échec, rien ne subsiste."""
    if name.strip(". ") == "" or any(character in name for character in FORBIDDEN_CHARACTERS):
        raise ValueError(f"nom de Set invalide : « {name} »")
    project = Path(parent).resolve(strict=True) / f"{name} Project"
    project.mkdir()  # échoue si le dossier existe déjà : rien n'est jamais remplacé
    try:
        (project / PROJECT_MARKER).mkdir()
        samples = import_samples(audio, project / IMPORTED_SAMPLES) if audio else []
        live_set = LiveSet.empty()
        live_set.append_clips([build_clip(AudioSource.read(sample), project) for sample in samples])
        live_set.save(project / f"{name}.als")
    except BaseException:
        shutil.rmtree(project)
        raise
    return project


def import_samples(audio: Sequence[Path], directory: Path) -> list[Path]:
    """Copie chaque fichier une seule fois, avec son .asd, et renvoie la copie associée à chaque entrée."""
    directory.mkdir(parents=True)
    copies: dict[Path, Path] = {}
    sources = [Path(path).resolve(strict=True) for path in audio]
    for source in sources:
        if source not in copies:
            copies[source] = _copy_sample(source, _available_path(directory, source))
    return [copies[source] for source in sources]


def _copy_sample(source: Path, target: Path) -> Path:
    shutil.copy2(source, target)
    analysis = source.with_name(f"{source.name}.asd")
    if analysis.exists():
        shutil.copy2(analysis, target.with_name(f"{target.name}.asd"))
    return target


def _available_path(directory: Path, source: Path) -> Path:
    """Nom d'origine, ou suffixe « -1 », « -2 »… si un homonyme est déjà importé."""
    names = chain([source.name], (f"{source.stem}-{number}{source.suffix}" for number in count(1)))
    return next(directory / name for name in names if not (directory / name).exists())
