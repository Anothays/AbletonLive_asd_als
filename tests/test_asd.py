"""Tests du format .asd : schéma écrit par Live 11.1.5, données synthétiques (8 s à 120 BPM)."""

import contextlib
import io
import math
import shutil
import tempfile
import unittest
from pathlib import Path

from asd import AsdFile, AsdFormatError, ClipSettings, MissingClipSettings, SampleAnalysis, WarpMarker
from asd.__main__ import main

SOURCE = Path(__file__).with_name("fixtures") / "sample.asd"


class FormatTest(unittest.TestCase):
    def test_file_is_rewritten_identically(self):
        self.assertEqual(AsdFile.load(SOURCE).to_bytes(), SOURCE.read_bytes())

    def test_damaged_files_are_rejected(self):
        data = SOURCE.read_bytes()
        damaged = {"tronqué": data[:-1], "octet en trop": data + b"\0", "autre format": b"RIFF" + data, "vide": b""}
        for label, content in damaged.items():
            with self.subTest(label), self.assertRaises(AsdFormatError):
                AsdFile.from_bytes(content)

    def test_analysis_is_exposed(self):
        analysis = SampleAnalysis(AsdFile.load(SOURCE))
        self.assertEqual(analysis.frames, 8 * 44100)
        self.assertEqual(analysis.estimated_bpm, 120)
        self.assertEqual([position for position, _ in analysis.onsets][:3], [0, 22050, 44100])
        self.assertEqual(analysis.channels, 2)
        self.assertEqual(len(analysis.waveform()), math.ceil(analysis.frames / 128))


class ClipSettingsTest(unittest.TestCase):
    def setUp(self):
        self.document = AsdFile.load(SOURCE)
        self.clip = ClipSettings(self.document)
        self.duration = self.clip.end

    def reload(self) -> ClipSettings:
        return ClipSettings(AsdFile.from_bytes(self.document.to_bytes()))

    def test_moving_the_start_only_changes_one_double(self):
        self.clip.set_region(start=1.5)
        before, after = SOURCE.read_bytes(), self.document.to_bytes()
        changed = [i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b]
        self.assertLess(changed[-1] - changed[0], 8)
        self.assertEqual(self.reload().start, 1.5)

    def test_tempo_keeps_audio_positions(self):
        self.clip.set_region(3, 7)
        self.clip.set_tempo(124.938)
        clip = self.reload()
        self.assertTrue(clip.is_warped)
        self.assertAlmostEqual(clip.tempo, 124.938)
        self.assertAlmostEqual(clip.start, 3)
        self.assertAlmostEqual(clip.end, 7)
        self.assertAlmostEqual(self.document.root["LoopStart"]["Value"], 3 * 124.938 / 60)

    def test_loop_keeps_clip_region_then_can_be_disabled(self):
        self.clip.set_tempo(100)
        self.clip.set_region(1, 7)
        self.clip.set_loop(2, 4)
        clip = self.reload()
        for actual, expected in zip((clip.start, clip.end, *clip.loop), (1, 7, 2, 4), strict=True):
            self.assertAlmostEqual(actual, expected)
        clip.disable_loop()
        self.assertIsNone(clip.loop)
        self.assertAlmostEqual(clip.start, 1)
        self.assertAlmostEqual(clip.end, 7)

    def test_variable_tempo_markers(self):
        self.clip.set_region(1.5, 4.5)
        self.clip.set_warp_markers([WarpMarker(0, 0), WarpMarker(3, 5), WarpMarker(6, 12)])
        clip = self.reload()
        self.assertAlmostEqual(clip.start, 1.5)
        self.assertAlmostEqual(self.document.root["OutMarker"]["Value"], 8.5)
        clip.disable_warp()
        self.assertAlmostEqual(clip.end, 4.5)

    def test_gain_and_transpose(self):
        self.clip.set_gain_db(-6)
        self.clip.set_transpose(-1.5)
        clip = self.reload()
        self.assertAlmostEqual(clip.gain_db, -6, places=5)
        self.assertAlmostEqual(clip.transpose, -1.5)

    def test_invalid_values_are_rejected(self):
        nan = math.nan
        calls = [
            lambda: self.clip.set_region(start=self.duration + 1),
            lambda: self.clip.set_region(start=-1),
            lambda: self.clip.set_region(end=nan),
            lambda: self.clip.set_region(end=math.inf),
            lambda: self.clip.set_loop(2, 2),
            lambda: self.clip.set_tempo(0),
            lambda: self.clip.set_gain_db(nan),
            lambda: self.clip.set_transpose(60),
            lambda: self.clip.set_warp_markers([WarpMarker(0, 0)]),
            lambda: self.clip.set_warp_markers([WarpMarker(0, 0), WarpMarker(1, 0)]),
        ]
        for index, call in enumerate(calls):
            with self.subTest(index), self.assertRaises(ValueError):
                call()
        self.assertEqual(self.document.to_bytes(), SOURCE.read_bytes())

    def test_analysis_only_file_is_reported(self):
        self.document.header.has_clip_settings = False
        with self.assertRaises(MissingClipSettings):
            ClipSettings(self.document)


class CommandLineTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / SOURCE.name
        shutil.copy2(SOURCE, self.file)

    def run_cli(self, *args: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = main(list(args))
        return code, output.getvalue()

    def test_in_place_edit_keeps_the_first_original(self):
        backup = self.file.with_name(f"{self.file.name}.bak")
        for start in ("1", "2"):
            self.assertEqual(self.run_cli("set", str(self.file), "--start", start)[0], 0)
        self.assertEqual(ClipSettings(AsdFile.load(self.file)).start, 2)
        self.assertEqual(backup.read_bytes(), SOURCE.read_bytes())
        self.assertEqual({p.name for p in self.file.parent.iterdir()}, {self.file.name, backup.name})

    def test_failed_edit_leaves_the_file_untouched(self):
        code, output = self.run_cli("set", str(self.file), "--start", "9999")
        self.assertEqual(code, 1)
        self.assertIn("intervalle invalide", output)
        self.assertEqual(self.file.read_bytes(), SOURCE.read_bytes())
        self.assertEqual([p.name for p in self.file.parent.iterdir()], [self.file.name])

    def test_check_accepts_a_file_or_a_directory(self):
        for path in (self.file, self.file.parent):
            with self.subTest(path.name):
                self.assertEqual(self.run_cli("check", str(path)), (0, "1/1 fichiers lus et réécrits à l'identique\n"))

    def test_check_without_any_file_is_an_error(self):
        empty = self.file.parent / "vide"
        empty.mkdir()
        for path in (empty, self.file.parent / "absent"):
            with self.subTest(path.name):
                code, output = self.run_cli("check", str(path))
                self.assertEqual(code, 1)
                self.assertIn("aucun .asd trouvé", output)


if __name__ == "__main__":
    unittest.main()
