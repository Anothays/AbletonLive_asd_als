"""Vues métier d'un .asd : analyse du sample (lecture) et réglages de clip (édition)."""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Callable, Sequence

from .codec import ListItem, SparseList
from .document import AsdFile

WARP_MODES = {0: "Beats", 1: "Tones", 2: "Texture", 3: "Re-Pitch", 4: "Complex", 5: "REX", 6: "Complex Pro"}
TAIL_BEATS = 1 / 32  # écart que Live place avant le dernier repère
MAX_GAIN_DB = 24.0
MAX_TRANSPOSE = 48


class MissingClipSettings(ValueError):
    """Le .asd ne contient que l'analyse, sans réglages de clip par défaut."""


@dataclass(frozen=True)
class WarpMarker:
    seconds: float
    beats: float


class WarpMap:
    """Conversion secondes <-> beats, linéaire par morceaux entre les repères."""

    def __init__(self, markers: Sequence[WarpMarker]) -> None:
        if len(markers) < 2:
            raise ValueError("il faut au moins deux warp markers")
        if any(b.seconds <= a.seconds or b.beats <= a.beats for a, b in pairwise(markers)):
            raise ValueError("les warp markers doivent être strictement croissants")
        self._seconds = [marker.seconds for marker in markers]
        self._beats = [marker.beats for marker in markers]

    def to_beats(self, seconds: float) -> float:
        return self._interpolate(seconds, self._seconds, self._beats)

    def to_seconds(self, beats: float) -> float:
        return self._interpolate(beats, self._beats, self._seconds)

    @staticmethod
    def _interpolate(x: float, xs: list[float], ys: list[float]) -> float:
        i = min(max(bisect_right(xs, x) - 1, 0), len(xs) - 2)
        return ys[i] + (x - xs[i]) * (ys[i + 1] - ys[i]) / (xs[i + 1] - xs[i])


class SampleAnalysis:
    """Résultat de l'analyse audio faite par Live (lecture seule)."""

    def __init__(self, document: AsdFile) -> None:
        self._document = document
        self._onsets = document.root["OnSets"]
        self._overview = document.root["OverView"]

    @property
    def frames(self) -> int:
        return self._document.header.cut_points.values[-1]

    @property
    def channels(self) -> int:
        return self._overview["ChannelCount"]

    @property
    def estimated_bpm(self) -> float:
        return self._onsets["InitialBPM"]

    @property
    def onsets(self) -> list[tuple[int, float]]:
        """Transitoires détectés : (position en échantillons, énergie)."""
        return list(zip(self._onsets["Positions"].values, self._onsets["TransitionEnergies"].values))

    def waveform(self, level: int = 0) -> list[tuple[float, ...]]:
        """Forme d'onde : (min, max) de chaque canal, par bloc de 128^(level+1) échantillons."""
        for item in self._overview["OverViewLevels"].items:
            if item.item_id == level:
                values, width = item.value["InterleavedBinData"].values, 2 * self.channels
                return [values[i : i + width] for i in range(0, len(values), width)]
        raise ValueError(f"niveau de forme d'onde {level} absent")


class ClipSettings:
    """Réglages de clip par défaut. Toutes les positions exposées sont en secondes.

    En interne, Live les stocke en beats si le clip est warpé, en secondes sinon.
    """

    _ABSOLUTE_POSITIONS = ("LoopStart", "LoopEnd", "HiddenLoopStart", "HiddenLoopEnd", "OutMarker")

    def __init__(self, document: AsdFile) -> None:
        if not document.header.has_clip_settings:
            raise MissingClipSettings("aucun réglage de clip enregistré (bouton « Save Default Clip » dans Live)")
        self._root = document.root

    @property
    def is_warped(self) -> bool:
        return self._get("IsWarped")

    @property
    def is_looped(self) -> bool:
        return self._get("LoopOn")

    @property
    def start(self) -> float:
        return self._to_seconds(self._get("LoopStart") + self._get("SampleOffset"))

    @property
    def end(self) -> float:
        return self._to_seconds(self._get("OutMarker" if self.is_looped else "LoopEnd"))

    @property
    def loop(self) -> tuple[float, float] | None:
        if not self.is_looped:
            return None
        return self._to_seconds(self._get("LoopStart")), self._to_seconds(self._get("LoopEnd"))

    @property
    def warp_markers(self) -> list[WarpMarker]:
        items = self._root["WarpMarkers"].items
        return [WarpMarker(item.value["SecTime"], item.value["BeatTime"]) for item in items]

    @property
    def tempo(self) -> float | None:
        """Tempo moyen entre le premier et le dernier repère, si le clip est warpé."""
        if not self.is_warped:
            return None
        first, *_, last = self.warp_markers
        return 60 * (last.beats - first.beats) / (last.seconds - first.seconds)

    @property
    def warp_mode(self) -> str:
        index = self._get("WarpMode")
        return WARP_MODES.get(index, f"inconnu ({index})")

    @property
    def gain_db(self) -> float:
        volume = self._get("SampleVolume")
        return 20 * math.log10(volume) if volume > 0 else -math.inf

    @property
    def transpose(self) -> float:
        """Transposition en demi-tons, centièmes compris."""
        return self._get("PitchCoarse") + self._get("PitchFine") / 100

    def set_region(self, start: float | None = None, end: float | None = None) -> None:
        """Déplace les repères de début et de fin de lecture."""
        new_start = self.start if start is None else start
        new_end = self.end if end is None else end
        self._require_interval(new_start, new_end)
        if start is not None:
            self._write_start(start)
        if end is not None:
            self._write_end(end)

    def set_loop(self, start: float, end: float) -> None:
        """Active la boucle sans déplacer les repères de début et de fin."""
        self._require_interval(start, end)
        clip_start, clip_end = self.start, self.end
        self._set("LoopOn", True)
        for name, seconds in (("LoopStart", start), ("LoopEnd", end)):
            self._set(name, self._to_native(seconds))
            self._set(f"Hidden{name}", self._to_native(seconds))
        self._write_start(clip_start)
        self._write_end(clip_end)

    def disable_loop(self) -> None:
        clip_start, clip_end = self.start, self.end
        self._set("LoopOn", False)
        self._set("SampleOffset", 0.0)
        self._write_start(clip_start)
        self._write_end(clip_end)

    def set_tempo(self, bpm: float) -> None:
        """Warpe le clip à tempo constant, premier temps au début du sample."""
        if not 20 <= bpm <= 999:
            raise ValueError("le tempo doit être compris entre 20 et 999 BPM")
        self.set_warp_markers([WarpMarker(0.0, 0.0), WarpMarker(TAIL_BEATS * 60 / bpm, TAIL_BEATS)])

    def set_warp_markers(self, markers: Sequence[WarpMarker]) -> None:
        """Warpe le clip ; début, fin et boucle restent au même endroit dans l'audio."""
        WarpMap(markers)
        self._keeping_positions(lambda: self._write_warp_markers(markers))

    def disable_warp(self) -> None:
        self._keeping_positions(lambda: self._set("IsWarped", False))

    def set_gain_db(self, gain_db: float) -> None:
        if not gain_db <= MAX_GAIN_DB:  # rejette aussi NaN
            raise ValueError(f"le gain ne peut pas dépasser {MAX_GAIN_DB:g} dB")
        self._set("SampleVolume", 10 ** (gain_db / 20))

    def set_transpose(self, semitones: float) -> None:
        if not abs(semitones) <= MAX_TRANSPOSE:
            raise ValueError(f"la transposition est limitée à ±{MAX_TRANSPOSE} demi-tons")
        coarse = math.trunc(semitones)
        self._set("PitchCoarse", float(coarse))
        self._set("PitchFine", (semitones - coarse) * 100)

    def _get(self, name: str) -> Any:
        return self._root[name]["Value"]

    def _set(self, name: str, value: Any) -> None:
        self._root[name]["Value"] = value

    def _to_seconds(self, native: float) -> float:
        return WarpMap(self.warp_markers).to_seconds(native) if self.is_warped else native

    def _to_native(self, seconds: float) -> float:
        return WarpMap(self.warp_markers).to_beats(seconds) if self.is_warped else seconds

    def _write_start(self, seconds: float) -> None:
        native = self._to_native(seconds)
        if self.is_looped:
            self._set("SampleOffset", native - self._get("LoopStart"))
        else:
            self._set("LoopStart", native)

    def _write_end(self, seconds: float) -> None:
        native = self._to_native(seconds)
        self._set("OutMarker", native)
        if not self.is_looped:
            self._set("LoopEnd", native)

    def _write_warp_markers(self, markers: Sequence[WarpMarker]) -> None:
        items = tuple(
            ListItem(index, "WarpMarker", {"SecTime": marker.seconds, "BeatTime": marker.beats})
            for index, marker in enumerate(markers)
        )
        self._root["WarpMarkers"] = SparseList(len(items), items)
        self._set("IsWarped", True)
        self._set("MarkersGenerated", True)

    def _keeping_positions(self, change: Callable[[], None]) -> None:
        """Applique un changement d'unité sans déplacer les repères dans l'audio."""
        positions = {name: self._to_seconds(self._get(name)) for name in self._ABSOLUTE_POSITIONS}
        clip_start = self.start
        change()
        for name, seconds in positions.items():
            self._set(name, self._to_native(seconds))
        self._write_start(clip_start)

    @staticmethod
    def _require_interval(start: float, end: float) -> None:
        if not 0 <= start < end < math.inf:
            raise ValueError(f"intervalle invalide : {start:.3f} s -> {end:.3f} s")
