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

    def test_clean_import(self):
        self.export()
        clean = self.root / "clean"
        with patch.object(settings, "ROOT", clean), patch.object(settings, "OUT", clean / "studio"):
            ref = self.root / "other.wav"
            wav(ref, 65)
            other = voice_profiles.save("x", "y", "Голос", "Описание", "Другой", ref, "a", "b")
            original = lexicon.lexicon(None)
            with patch.object(library, "fresh_rows", side_effect=AssertionError):
                result = transfer.import_project(self.archive, self.book)
                self.assertEqual(result["name"], self.book)
                self.assertEqual(result["options"]["takes"], 3)
                for voice in settings.VOICES[:2]:
                    view = projects.open_chapter(dict(book=self.book, voice=voice, chapter=1))
                    row = view["rows"][0]
                    self.assertEqual(row["text"], "Правка")
                    self.assertEqual(row["gap"], 678)
                    self.assertIsNone(row["audio"])
                    self.assertNotEqual(row["speaker"], other["id"])
                    self.assertEqual(voice_profiles.resolve(row["speaker"])[1], "Пример")
                self.assertEqual(len(store.documents(settings.OUT, "*/state.json")), 2)
                self.assertEqual(lexicon.lexicon(None), original)
                rules = lexicon.lexicon(self.book)
                self.assertEqual(rules["stress"]["город"], "го́род")
                self.assertEqual(rules["pronunciation"]["небо"], "не́бо")
                self.assertTrue(transfer.import_project(self.archive, self.book)["conflict"])
                transfer.import_project(self.archive, "Другая.fb2")
                self.assertEqual(len(store.designed_catalog()), 2)

    def test_invalid_zip(self):
        from zipfile import ZipInfo

        self.export()
        with ZipFile(self.archive) as z:
            files = {name: z.read(name) for name in z.namelist()}
        target = self.root / "bad.zip"
        for name in ("../source.fb2", "x\\source.fb2", "/source.fb2", "SOURCE.FB2",
                     "C:/source.fb2", "voices/x/reference.wav", "symlink", "hash", "version"):
            with self.subTest(name=name):
                entries = files.copy()
                if name == "version":
                    entries["manifest.json"] = json.dumps(dict(json.loads(files["manifest.json"]),
                                                               version=7))
                elif name == "hash":
                    entries["source.fb2"] += b"!"
                elif name == "symlink":
                    del entries["source.fb2"]
                    link = ZipInfo("source.fb2")
                    link.external_attr = 0o120777 << 16
                    entries[link] = files["source.fb2"]
                else:
                    entries[name] = b"test"
                with ZipFile(target, "w") as z:
                    for entry, content in entries.items():
                        z.writestr(entry, content)
                with self.assertRaises(ValueError):
                    transfer.inspect_archive(target)
        with patch.object(transfer, "MAX_BYTES", 100), self.assertRaises(ValueError):
            transfer.inspect_archive(self.archive)
        with patch.object(transfer, "MAX_FILES", 2), self.assertRaises(ValueError):
            transfer.inspect_archive(self.archive)
        target.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            transfer.inspect_archive(target)

    def test_import_rollback(self):
        self.export()
        name = "Откат.fb2"
        before = store.documents(self.root, "*")
        def interrupted(*args):
            self.assertIn(name, library.books())
            raise OSError("interrupted")
        with patch.object(transfer, "_commit_import", interrupted), self.assertRaises(OSError):
            transfer.import_project(self.archive, name)
        transfer.recover()
        self.assertNotIn(name, library.books())
        self.assertEqual(store.documents(self.root, "*"), before)
