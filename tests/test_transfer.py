import json
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from studio_app import lexicon, library, projects, settings, store, transfer, voice_profiles
from tests.test_queue_resume import QueueCase, wav


class TransferTests(QueueCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(settings, "ROOT", self.root))
        for field in ("VOICES", "VOICE_LABELS", "VOICE_KINDS"):
            self.enterContext(patch.object(settings, field, getattr(settings, field).copy()))
        self.book = "Книга.fb2"
        library.import_book(self.book, Path("demo.fb2").read_bytes(), lambda _: None)
        self.archive = self.root / "project.zip"
        ref = self.root / "sample.wav"
        wav(ref)
        self.voice = voice_profiles.save("one", "two", "Голос", "Описание", "Пример",
                                         ref, "one", "two")["id"]
        for voice in settings.VOICES[:2]:
            view = projects.open_chapter(dict(book=self.book, voice=voice, chapter=1))
            self.project = self.root / view["id"]
            state = projects.load(self.project)
            state["rows"][0].update(text="Правка", origin=[0], speaker=self.voice, gap=678)
            state["checkpoint"] = state["rows"]
            projects.save(self.project, state)
            wav(projects.recording(self.project, 0, state["rows"][0]))
        store.put(lexicon.accent_file(self.book), dict(stress={"город": "го́род"}, pronunciation={}))
        store.put(lexicon.accent_file(None), dict(stress={}, pronunciation={"небо": "не́бо"}))

    def export(self):
        return transfer.export_project(transfer.snapshot(self.book, {"takes": 3}), self.archive)

    def test_export(self):
        revision = self.export()
        with ZipFile(self.archive) as z:
            self.assertEqual(set(z.namelist()), {"manifest.json", "source.fb2", "project.json",
                                                f"voices/{self.voice}/reference.wav"})
            manifest = json.loads(z.read("manifest.json"))
            self.assertEqual(manifest["version"], 1)
            self.assertEqual(manifest["revision"], revision)
            data = json.loads(z.read("project.json"))
            self.assertEqual(len(data["chapters"]), 2)
            for chapter in data["chapters"]:
                self.assertNotIn("checkpoint", chapter)
                row = chapter["rows"][0]
                self.assertEqual((row["origin"], row["gap"], row["speaker"]), ([0], 678, self.voice))
            self.assertEqual(data["profiles"][self.voice]["ref_text"], "Пример")
            self.assertEqual(data["options"]["takes"], 3)
            self.assertIn("город", data["lexicons"]["book"]["stress"])
            self.assertIn("небо", data["lexicons"]["global"]["pronunciation"])

    def test_missing_reference(self):
        voice_profiles.resolve(self.voice)[0].unlink()
        with self.assertRaisesRegex(ValueError, "Эталон"):
            self.export()
        self.assertFalse(self.archive.exists())
