"""Création de Sets Live 11 (.als : XML compressé en gzip) à partir de fichiers audio."""

from __future__ import annotations

import copy
import gzip
import os
import subprocess
import unicodedata
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Sequence

from .clip import SampleAnalysis, WarpMap, WarpMarker
from .codec import AsdFormatError
from .document import AsdFile

TEMPLATES = Path(__file__).with_name("templates")
XML_HEADER = b'<?xml version="1.0" encoding="UTF-8"?>\n'
VERSION_KEYS = ("MajorVersion", "MinorVersion", "SchemaChangeCount")
FINGERPRINT_SIZE = 16384
RELATIVE_TO_SET, RELATIVE_TO_PROJECT = 1, 3
PROJECT_MARKER = "Ableton Project Info"  # dossier vide : sa présence suffit à définir un projet

RENAMED_SETTINGS = {
    "LoopStart": "Loop/LoopStart",
    "LoopEnd": "Loop/LoopEnd",
    "SampleOffset": "Loop/StartRelative",
    "OutMarker": "Loop/OutMarker",
    "HiddenLoopStart": "Loop/HiddenLoopStart",
    "HiddenLoopEnd": "Loop/HiddenLoopEnd",
    "LoopOn": "Loop/LoopOn",
    "ColorIndex": "Color",
}
SHARED_SETTINGS = (
    "Sync HiQ Fade IsWarped MarkersGenerated SampleVolume VelocityAmount PitchCoarse PitchFine WarpMode "
    "TransientResolution TransientLoopMode TransientEnvelope GranularityTones GranularityTexture "
    "FluctuationTexture ComplexProFormants ComplexProEnvelope LaunchMode LaunchQuantisation"
).split()


class LiveSetError(ValueError):
    """Le Set ne peut pas être lu ou complété sans risque."""


@dataclass(frozen=True)
class AudioSource:
    """Ce qu'un Set doit savoir d'un fichier audio ; ``settings`` vient du .asd s'il existe."""

    path: Path
    frames: int
    sample_rate: int
    settings: dict[str, Any] | None = None

    @classmethod
    def read(cls, path: Path) -> AudioSource:
        audio = Path(path).resolve(strict=True)
        sample_rate, frames = probe_audio(audio)
        analysis_path = audio.with_name(f"{audio.name}.asd")
        if not analysis_path.exists():
            return cls(audio, frames, sample_rate)
        try:
            document = AsdFile.load(analysis_path)
        except AsdFormatError as error:
            raise LiveSetError(f"{analysis_path.name} : {error}") from error
        settings = document.root if document.header.has_clip_settings else None
        return cls(audio, SampleAnalysis(document).frames, sample_rate, settings)


def probe_audio(path: Path) -> tuple[int, int]:
    """Fréquence et nombre d'échantillons, lus avec ``afinfo`` (fourni avec macOS)."""
    result = subprocess.run(["afinfo", "-x", str(path)], capture_output=True)
    if result.returncode != 0:
        raise LiveSetError(f"fichier audio illisible : {path}")
    # afinfo altère les noms non ASCII : on neutralise les octets invalides, le nom ne sert pas ici
    info = ET.fromstring(result.stdout.decode("utf-8", errors="replace"))
    sample_rate = info.find(".//{*}sample_rate")
    duration = info.find(".//{*}duration")
    if sample_rate is None or duration is None:
        raise LiveSetError(f"durée ou fréquence introuvable : {path}")
    rate = float(sample_rate.text)
    return round(rate), round(float(duration.text) * rate)


def fingerprint(path: Path) -> int:
    """CRC-16 (polynôme 0x8005) des 16 premiers Ko, identique à celui que Live enregistre."""
    with path.open("rb") as stream:
        data = stream.read(FINGERPRINT_SIZE)
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x8005 if crc & 0x8000 else crc << 1) & 0xFFFF
    return crc


def build_clip(source: AudioSource, set_directory: Path) -> ET.Element:
    """Clip Session prêt à insérer, avec les réglages par défaut du sample s'il en a."""
    clip = ET.parse(TEMPLATES / "audio_clip.xml").getroot()
    _set(clip, "Name", unicodedata.normalize("NFC", source.path.stem))
    _write_sample_reference(clip.find("SampleRef"), source, set_directory)
    if source.settings is None:
        for name in ("LoopEnd", "OutMarker", "HiddenLoopEnd"):
            _set(clip, f"Loop/{name}", source.frames / source.sample_rate)
    else:
        _apply_settings(clip, source.settings)
    _set(clip, "CurrentEnd", _length_in_beats(clip))
    return clip


def _write_sample_reference(reference: ET.Element, source: AudioSource, set_directory: Path) -> None:
    stat = source.path.stat()
    in_project = (set_directory / PROJECT_MARKER).is_dir() and source.path.is_relative_to(set_directory)
    values = {
        "FileRef/RelativePathType": RELATIVE_TO_PROJECT if in_project else RELATIVE_TO_SET,
        "FileRef/RelativePath": os.path.relpath(source.path, set_directory),
        "FileRef/Path": str(source.path),
        "FileRef/OriginalFileSize": stat.st_size,
        "FileRef/OriginalCrc": fingerprint(source.path),
        "LastModDate": int(stat.st_mtime),
        "DefaultDuration": source.frames,
        "DefaultSampleRate": source.sample_rate,
    }
    for path, value in values.items():
        _set(reference, path, value)


def _apply_settings(clip: ET.Element, settings: dict[str, Any]) -> None:
    """Recopie les réglages du .asd, sauf les transitoires ajoutés à la main."""
    for name, path in [*RENAMED_SETTINGS.items(), *((name, name) for name in SHARED_SETTINGS)]:
        value = settings[name]["Value"]
        if name != "ColorIndex" or value >= 0:  # -1 : pas de couleur attribuée
            _set(clip, path, value)
    for part in ("Numerator", "Denominator"):
        path = f"TimeSignature/TimeSignatures/RemoteableTimeSignature/{part}"
        _set(clip, path, settings["TimeSignature"][part]["Value"])
    markers = clip.find("WarpMarkers")
    template = copy.deepcopy(markers[0])
    tails = markers[0].tail, markers[-1].tail
    for marker in list(markers):
        markers.remove(marker)
    for item in settings["WarpMarkers"].items:
        marker = copy.deepcopy(template)
        marker.set("Id", str(item.item_id))
        marker.set("SecTime", _format(item.value["SecTime"]))
        marker.set("BeatTime", _format(item.value["BeatTime"]))
        marker.tail = tails[0]
        markers.append(marker)
    markers[-1].tail = tails[1]


def _length_in_beats(clip: ET.Element) -> float:
    start, end = (float(clip.find(f"Loop/{name}").get("Value")) for name in ("LoopStart", "LoopEnd"))
    if clip.find("IsWarped").get("Value") == "true":
        return end - start
    markers = [WarpMarker(float(m.get("SecTime")), float(m.get("BeatTime"))) for m in clip.find("WarpMarkers")]
    warp = WarpMap(markers)
    return warp.to_beats(end) - warp.to_beats(start)


def _set(element: ET.Element, path: str, value: Any) -> None:
    node = element.find(path)
    if node is None:
        raise LiveSetError(f"champ « {path} » absent du gabarit")
    node.set("Value", _format(value))


def _format(value: Any) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    return f"{value:.17g}" if isinstance(value, float) else str(value)


class LiveSet:
    """Set Live. Ce qui n'est pas ajouté est réécrit sans changement."""

    def __init__(self, root: ET.Element) -> None:
        expected = ET.parse(TEMPLATES / "empty_set.xml").getroot()
        if any(root.get(key) != expected.get(key) for key in VERSION_KEYS):
            raise LiveSetError(
                f"Set enregistré par « {root.get('Creator')} » ; seul le format de "
                f"« {expected.get('Creator')} » est pris en charge"
            )
        self._root = root

    @classmethod
    def empty(cls) -> LiveSet:
        return cls(ET.parse(TEMPLATES / "empty_set.xml").getroot())

    @classmethod
    def load(cls, path: Path) -> LiveSet:
        content = Path(path).read_bytes()
        try:
            root = ET.fromstring(gzip.decompress(content))
        except (OSError, EOFError, zlib.error, ET.ParseError) as error:
            raise LiveSetError(f"Set illisible : {path} ({error})") from error
        return cls(root)

    def append_clips(self, clips: Sequence[ET.Element]) -> None:
        """Place les clips sur la première piste audio, à la suite de ceux déjà présents."""
        track = self._root.find("LiveSet/Tracks/AudioTrack")
        if track is None:
            raise LiveSetError("le Set ne contient aucune piste audio")
        slots = track.find("DeviceChain/MainSequencer/ClipSlotList")
        used = [index for index, slot in enumerate(slots) if len(slot.find("ClipSlot/Value"))]
        first_free = used[-1] + 1 if used else 0
        while len(slots) < first_free + len(clips):
            self._append_scene()
        for slot, clip in zip(slots[first_free:], clips):
            slot.find("ClipSlot/Value").append(clip)

    def save(self, path: Path) -> None:
        """Écrit un nouveau fichier ; un Set existant n'est jamais remplacé."""
        self._check_integrity()
        document = XML_HEADER + ET.tostring(self._root, encoding="unicode").encode() + b"\n"
        with Path(path).open("xb") as stream:
            stream.write(gzip.compress(document, mtime=0))

    def _slot_lists(self) -> Iterator[ET.Element]:
        """Listes d'emplacements des pistes ; elles sont vides sur les retours et les groupes."""
        for track in self._root.find("LiveSet/Tracks"):
            yield from (slots for slots in track.iter("ClipSlotList") if len(slots))

    def _append_scene(self) -> None:
        """Ajoute une scène, et l'emplacement correspondant sur chaque piste."""
        for items in (self._root.find("LiveSet/Scenes"), *self._slot_lists()):
            clone = copy.deepcopy(items[-1])
            clone.set("Id", str(1 + max(int(item.get("Id")) for item in items)))
            clone.find("LomId").set("Value", "0")
            for label in ("Name", "Annotation"):
                if clone.find(label) is not None:
                    clone.find(label).set("Value", "")
            content = clone.find("ClipSlot/Value")
            if content is not None:
                content[:] = []
                content.text = None
            items.append(clone)

    def _check_integrity(self) -> None:
        """Contrôle les règles que respectent tous les Sets fournis avec Live 11."""
        scenes = len(self._root.find("LiveSet/Scenes"))
        if any(len(slots) != scenes for slots in self._slot_lists()):
            raise LiveSetError("toutes les pistes doivent avoir un emplacement par scène")
        targets = [
            int(node.get("Id"))
            for node in self._root.iter()
            if node.get("Id") and (node.tag == "Pointee" or node.tag.endswith("Target") or "Targets." in node.tag)
        ]
        next_id = int(self._root.find("LiveSet/NextPointeeId").get("Value"))
        if len(set(targets)) != len(targets) or max(targets, default=0) >= next_id:
            raise LiveSetError("identifiants d'automation en conflit")
        for parent in self._root.iter():
            ids = [(child.tag, child.get("Id")) for child in parent if child.get("Id")]
            if len(set(ids)) != len(ids):
                raise LiveSetError(f"identifiants en double dans « {parent.tag} »")
