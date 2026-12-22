"""Outils partagés par les tests."""

import gzip
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

SLOTS = "LiveSet/Tracks/AudioTrack/DeviceChain/MainSequencer/ClipSlotList/ClipSlot"


def write_silence(path: Path, seconds: float = 2) -> Path:
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(48000)
        stream.writeframes(bytes(4 * round(seconds * 48000)))
    return path


def read_set(path: Path) -> ET.Element:
    return ET.fromstring(gzip.decompress(path.read_bytes()))


def clip_names(root: ET.Element) -> dict[int, str]:
    clips = ((index, slot.find("ClipSlot/Value/AudioClip")) for index, slot in enumerate(root.findall(SLOTS)))
    return {index: clip.find("Name").get("Value") for index, clip in clips if clip is not None}
