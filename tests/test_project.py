"""Tests de création de dossiers de projet."""

import shutil
import tempfile
import unittest
from pathlib import Path

from asd import LiveSetError, create_project
from asd.__main__ import main

from .support import clip_names, read_set, write_silence

ANALYSIS = Path(__file__).with_name("fixtures") / "sample.asd"


def tree(directory: Path) -> set[str]:
    return {str(path.relative_to(directory)) for path in directory.rglob("*")}


class ProjectTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.sources = Path(directory.name).resolve() / "sources"
        self.parent = self.sources.with_name("projets")
        for path in (self.sources, self.parent):
            path.mkdir()

    def test_project_is_complete_and_self_contained(self):
        first, second = write_silence(self.sources / "un.wav"), write_silence(self.sources / "紅蓮華 é.wav")
        shutil.copy2(ANALYSIS, self.sources / "un.wav.asd")
        project = create_project("Démo", [first, second], self.parent)
        self.assertEqual(project, self.parent / "Démo Project")
        imported = {f"Samples/Imported/{name}" for name in ("un.wav", "un.wav.asd", "紅蓮華 é.wav")}
        self.assertEqual(tree(project), {"Ableton Project Info", "Samples", "Samples/Imported", "Démo.als"} | imported)
        shutil.rmtree(self.sources)
        for reference in read_set(project / "Démo.als").iter("FileRef"):
            relative = reference.find("RelativePath").get("Value")
            self.assertEqual(reference.find("RelativePathType").get("Value"), "3")
            self.assertEqual(reference.find("Path").get("Value"), str(project / relative))
            self.assertTrue((project / relative).is_file())

    def test_same_file_is_copied_once_and_namesakes_are_kept_apart(self):
        first = write_silence(self.sources / "kick.wav", 1)
        (self.sources / "autre").mkdir()
        namesake = write_silence(self.sources / "autre" / "kick.wav", 2)
        project = create_project("Démo", [first, namesake, first], self.parent)
        self.assertEqual(clip_names(read_set(project / "Démo.als")), {0: "kick", 1: "kick-1", 2: "kick"})
        copies = project / "Samples" / "Imported"
        self.assertEqual((copies / "kick.wav").read_bytes(), first.read_bytes())
        self.assertEqual((copies / "kick-1.wav").read_bytes(), namesake.read_bytes())
        self.assertEqual(len(tree(copies)), 2)

    def test_empty_project(self):
        project = create_project("Vide", [], self.parent)
        self.assertEqual(tree(project), {"Ableton Project Info", "Vide.als"})

    def test_failure_leaves_nothing_behind(self):
        text = self.sources / "texte.wav"
        text.write_text("pas de l'audio")
        with self.assertRaises(LiveSetError):
            create_project("Démo", [write_silence(self.sources / "un.wav"), text], self.parent)
        with self.assertRaises(FileNotFoundError):
            create_project("Démo", [self.sources / "absent.wav"], self.parent)
        self.assertEqual(tree(self.parent), set())

    def test_existing_project_is_never_touched(self):
        project = create_project("Démo", [write_silence(self.sources / "un.wav")], self.parent)
        before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
        code = main(["project", "Démo", str(self.sources / "un.wav"), "--into", str(self.parent)])
        self.assertEqual(code, 1)
        self.assertEqual({path: path.read_bytes() for path in project.rglob("*") if path.is_file()}, before)

    def test_invalid_names_are_refused(self):
        for name in ("", " ", ".", "..", "a/b", "../a", "a:b"):
            with self.subTest(name), self.assertRaises(ValueError):
                create_project(name, [], self.parent)
        self.assertEqual(tree(self.parent), set())


if __name__ == "__main__":
    unittest.main()
