"""Tests de création de Sets, avec des fichiers audio générés à la volée."""

import gzip
import tempfile
import unittest
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

from asd import AsdFile, AudioSource, ClipSettings, LiveSet, LiveSetError, build_clip
from asd.__main__ import main
from asd.live_set import fingerprint

ANALYSIS = Path(__file__).with_name("fixtures") / "sample.asd"
SLOTS = "LiveSet/Tracks/AudioTrack/DeviceChain/MainSequencer/ClipSlotList/ClipSlot"


def read_set(path: Path) -> ET.Element:
    return ET.fromstring(gzip.decompress(path.read_bytes()))


def clip_names(root: ET.Element) -> dict[int, str]:
    clips = ((index, slot.find("ClipSlot/Value/AudioClip")) for index, slot in enumerate(root.findall(SLOTS)))
    return {index: clip.find("Name").get("Value") for index, clip in clips if clip is not None}


class LiveSetTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name).resolve()

    def audio(self, name: str, seconds: float = 2) -> Path:
        path = self.directory / f"{name}.wav"
        with wave.open(str(path), "wb") as stream:
            stream.setnchannels(2)
            stream.setsampwidth(2)
            stream.setframerate(48000)
            stream.writeframes(bytes(4 * round(seconds * 48000)))
        return path

    def build(self, name: str, audio: list[Path], *options: str) -> Path:
        output = self.directory / name
        self.assertEqual(main(["build", str(output), *map(str, audio), *options]), 0)
        return output

    def test_set_is_built_from_paths_only(self):
        output = self.build("set.als", [self.audio("un", 2), self.audio("紅蓮華", 3.5)])
        root = read_set(output)
        self.assertEqual(clip_names(root), {0: "un", 1: "紅蓮華"})
        clip = root.findall(f"{SLOTS}/ClipSlot/Value/AudioClip")[1]
        values = {p: clip.find(p).get("Value") for p in ("Loop/LoopEnd", "SampleRef/DefaultDuration", "IsWarped")}
        self.assertEqual(values, {"Loop/LoopEnd": "3.5", "SampleRef/DefaultDuration": "168000", "IsWarped": "false"})
        self.assertEqual(clip.find("SampleRef/FileRef/RelativePath").get("Value"), "紅蓮華.wav")

    def test_scenes_are_added_when_needed(self):
        audio = self.audio("boucle")
        root = read_set(self.build("set.als", [audio] * 25))
        self.assertEqual(len(clip_names(root)), 25)
        self.assertEqual(len(root.find("LiveSet/Scenes")), 25)
        self.assertEqual({len(slots) for slots in root.iter("ClipSlotList") if len(slots)}, {25})

    def test_existing_set_is_only_extended(self):
        base = self.build("base.als", [self.audio("ancien")])
        before = gzip.decompress(base.read_bytes())
        output = self.build("complet.als", [self.audio("nouveau")], "--base", str(base))
        root = read_set(output)
        self.assertEqual(clip_names(root), {0: "ancien", 1: "nouveau"})
        self.assertEqual(gzip.decompress(base.read_bytes()), before)
        value = root.findall(SLOTS)[1].find("ClipSlot/Value")
        value.remove(value.find("AudioClip"))
        self.assertEqual(ET.canonicalize(ET.tostring(root)), ET.canonicalize(before))

    def test_default_clip_settings_are_applied(self):
        audio = self.audio("réglé")
        document = AsdFile.load(ANALYSIS)
        settings = ClipSettings(document)
        settings.set_tempo(120)
        settings.set_region(1, 7)
        settings.set_loop(2, 4)
        settings.set_gain_db(-6)
        document.save(audio.with_name(f"{audio.name}.asd"))
        clip = build_clip(AudioSource.read(audio), self.directory)
        loop = {name: float(clip.find(f"Loop/{name}").get("Value")) for name in ("LoopStart", "LoopEnd", "StartRelative")}
        self.assertEqual(loop, {"LoopStart": 4, "LoopEnd": 8, "StartRelative": -2})
        self.assertAlmostEqual(float(clip.find("SampleVolume").get("Value")), 0.5012, places=4)
        self.assertEqual(clip.find("IsWarped").get("Value"), "true")

    def test_fingerprint_is_crc16_of_the_first_16_kib(self):
        path = self.directory / "données"
        path.write_bytes(b"123456789")
        self.assertEqual(fingerprint(path), 0xFEE8)  # valeur de contrôle publiée du CRC-16/UMTS
        path.write_bytes(bytes(range(256)) * 64)
        expected = fingerprint(path)
        path.write_bytes(bytes(range(256)) * 64 + b"suite ignoree")
        self.assertEqual(fingerprint(path), expected)

    def test_unsafe_requests_are_refused(self):
        audio, text = self.audio("un"), self.directory / "texte.wav"
        text.write_text("pas de l'audio")
        existing = self.build("existant.als", [audio])
        content = existing.read_bytes()
        broken = self.directory / "cassé.als"
        broken.write_bytes(content[:200])
        requests = {
            "Set existant": [existing, audio],
            "mauvaise extension": [self.directory / "set.xml", audio],
            "audio absent": [self.directory / "a.als", self.directory / "absent.wav"],
            "audio illisible": [self.directory / "b.als", text],
            "base illisible": [self.directory / "c.als", audio, "--base", broken],
        }
        for label, arguments in requests.items():
            with self.subTest(label):
                self.assertEqual(main(["build", *map(str, arguments)]), 1)
        self.assertEqual(existing.read_bytes(), content)
        self.assertEqual({p.name for p in self.directory.glob("*.als")}, {"existant.als", "cassé.als"})

    def test_other_versions_are_refused(self):
        root = read_set(self.build("set.als", [self.audio("un")]))
        root.set("MinorVersion", "12.0_12049")
        with self.assertRaises(LiveSetError):
            LiveSet(root)


if __name__ == "__main__":
    unittest.main()
