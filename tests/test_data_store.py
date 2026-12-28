import io
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr
from pathlib import Path
from unittest.mock import patch

import neural
from studio_app import api, projects, settings, store, voice_profiles
from tests.test_queue_resume import QueueCase, wav


class DataStore(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "studio"
        self.root.mkdir()
        self.enterContext(patch.object(settings, "OUT", self.root))
        self.primary = self.root / "data.sqlite"
        self.backup = self.root / "data.backup.sqlite"

    def test_import_and_restore_after_deletion(self):
        folder = self.root / ("a" * 24)
        files = {
            self.root.parent / "book_Ryan_f01234567890/parts/1.json": [["Глава", 0]],
            folder / "state.json": {"version": 1, "rows": [{"text": "Ручная правка"}]},
            folder / "0-a.takes.json": ["a.wav", "b.wav"],
            self.root / "accents/global.json": {"stress": {"река": "река́"}},
            self.root / "prepared/book/1.json": [{"text": "Глава"}],
        }
        for path, data in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf8")
        voices = store.catalog("qwen")
        self.assertFalse(list(self.root.rglob("*.json")))
        state = projects.load(folder)
        state.update(version=2, voice="Sohee", checkpoint=state["rows"])
        projects.save(folder, state)
        files[folder / "state.json"] = state
        store.delete(self.root / "prepared/book/1.json")
        del files[self.root / "prepared/book/1.json"]
        self.primary.unlink()
        self.assertEqual(store.catalog("qwen", readonly=True), voices)
        self.assertFalse(self.primary.exists())
        with self.assertLogs("audiogen", "WARNING"):
            self.assertEqual(store.catalog("qwen"), voices)
        self.assertTrue(self.primary.exists())
        self.assertIsNone(store.get(self.root / "prepared/book/1.json"))
        for path, data in files.items():
            self.assertEqual(store.get(path), data)
        self.backup.unlink()
        self.assertEqual(projects.load(folder), state)
        self.assertTrue(self.backup.exists())
        for path in (self.primary, self.backup):
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(
                    db.execute("PRAGMA integrity_check").fetchone(), ("ok",)
                )

    def test_missing_both_stops_instead_of_reset(self):
        store.catalog("qwen")
        self.primary.unlink()
        self.backup.unlink()
        with self.assertRaisesRegex(OSError, "Восстановите"):
            store.catalog("qwen")

        with self.assertRaisesRegex(OSError, "Восстановите"):
            store.catalog("qwen", readonly=True)

    def test_v1_readonly_and_migration(self):
        state = self.root / "project" / "state.json"
        store.put(state, {"version": 7})
        for path in (self.primary, self.backup):
            with closing(sqlite3.connect(path)) as db:
                db.executescript("DROP TABLE designed_voices; PRAGMA user_version=1;")
        self.assertEqual(store.designed_catalog(readonly=True), {})
        self.assertIn("Ryan", store.catalog("qwen", readonly=True))
        with closing(sqlite3.connect(self.primary)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (1,))
        self.assertEqual(store.designed_catalog(), {})
        for path in (self.primary, self.backup):
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (2,))
                self.assertEqual(db.execute("SELECT * FROM designed_voices").fetchall(), [])
        self.assertEqual(store.get(state), {"version": 7})
        with closing(sqlite3.connect(self.primary)) as db:
            db.execute("PRAGMA user_version=99")
        for readonly in (True, False):
            with self.assertRaisesRegex(OSError, "Неизвестная версия"):
                store.designed_catalog(readonly=readonly)

    def test_migrate_single_v1_copy(self):
        store.catalog("qwen")
        self.primary.unlink()
        with closing(sqlite3.connect(self.backup)) as db:
            db.executescript("DROP TABLE designed_voices; PRAGMA user_version=1;")
        self.assertEqual(store.designed_catalog(readonly=True), {})
        self.assertFalse(self.primary.exists())
        with self.assertLogs("audiogen", "WARNING"):
            self.assertEqual(store.designed_catalog(), {})
        self.assertIn("Ryan", store.catalog("qwen"))

    def test_invalid_legacy_rolls_back(self):
        folder = self.root / "project"
        folder.mkdir()
        path = folder / "state.json"
        path.write_text("{", encoding="utf8")
        with self.assertRaises(ValueError):
            store.catalog("qwen")
        self.assertTrue(path.exists())
        path.write_text('{"version":3}', encoding="utf8")
        self.assertEqual(projects.load(folder), {"version": 3})

    def test_catalog_and_cli(self):
        names = "Ryan Vivian Aiden Serena Uncle_Fu Dylan Eric Ono_Anna Sohee".split()
        labels = {
            name: f"{name} ({mark})"
            for name, mark in zip(names, "МЖМЖМММЖЖ", strict=True)
        }
        self.assertEqual(store.catalog("qwen"), labels)
        self.assertEqual(
            store.catalog("windows"), {"Irina": "Irina (Ж)", "Pavel": "Pavel (М)"}
        )
        parser = neural.build_parser()
        self.assertEqual(parser.parse_args(["read"]).speaker, "Ryan")
        for name in names:
            self.assertEqual(
                parser.parse_args(["read", "--speaker", name]).speaker, name
            )
        for bad in ("Ryan (М)", "Unknown"):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parser.parse_args(["read", "--speaker", bad])
        with (
            patch.object(settings, "VOICES", names),
            patch.object(settings, "VOICE_LABELS", labels),
        ):
            result = api.dispatch("library", {})
            self.assertEqual(result["voices"], names)
            self.assertEqual(result["voiceLabels"], labels)


class VoiceProfiles(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(settings, "OUT", self.root / "studio"))
        self.enterContext(patch.object(settings, "ROOT", self.root))
        self.enterContext(patch.object(settings, "WINDOWS", False))
        for key in ("VOICE_LABELS", "VOICES", "VOICE_KINDS"):
            self.enterContext(patch.object(settings, key, getattr(settings, key)))
        settings.load_voices()
        self.source = self.root / "sample.wav"
        wav(self.source)
        self.text = "К вечеру ветер стих. Вдалеке зажглись первые огни."

    def save(self, variant="one", name="Смотритель"):
        return voice_profiles.save(
            "draft", variant, name, "Тёплый голос", self.text, self.source, "d1", "b1"
        )

    def test_restore_and_resolve_exact_reference(self):
        result = self.save()
        voice = result["id"]
        self.assertEqual(settings.VOICES[-1], voice)
        self.assertEqual(settings.VOICE_KINDS[voice], "designed")
        expected = self.source.read_bytes()
        self.source.unlink()
        self.assertEqual(self.save(), result)
        self.assertIsNone(voice_profiles.saved("other", "one"))
        for name in ("data.sqlite", "data.backup.sqlite"):
            (settings.OUT / name).unlink()
            settings.load_voices()
            self.assertEqual(settings.VOICE_LABELS[voice], "Смотритель")
            path, text = voice_profiles.resolve(voice)
            self.assertEqual(text, self.text)
            self.assertEqual(path.read_bytes(), expected)
            self.assertEqual(store.profile(voice)["base_revision"], "b1")
        self.assertNotIn(voice, store.catalog("qwen"))
        with patch.object(settings, "WINDOWS", True):
            settings.load_voices()
            self.assertEqual(settings.VOICES, ["Irina", "Pavel"])

    def test_concurrent_save_and_name_collisions(self):
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(self.save, ["one", "one"]))
        self.assertEqual(results[0], results[1])
        for name in ("  СМОТРИТЕЛЬ ", "  rYan ", "", "x" * 61):
            with self.assertRaises(ValueError):
                self.save("two", name)
        self.save("two", "Май")
        with self.assertRaises(ValueError):
            self.save("three", "Маи\u0306")
        self.assertEqual(len(store.designed_catalog()), 2)
        self.assertEqual(len(list(settings.OUT.rglob("reference.wav"))), 2)

    def test_invalid_audio_and_publish_failure(self):
        self.source.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            self.save()
        wav(self.source)
        with patch.object(Path, "replace", side_effect=OSError("сбой")):
            with self.assertRaises(OSError):
                self.save()
        self.assertEqual(store.designed_catalog(), {})
        self.assertFalse(list(settings.OUT.rglob(".reference.tmp")))
        self.assertTrue(self.source.exists())
        self.save()

    def test_interrupted_save_preserves_unregistered_wav(self):
        def fail_after_publish(profile, publish):
            publish()
            raise OSError("сбой фиксации")

        with patch.object(store, "register_profile", side_effect=fail_after_publish):
            with self.assertRaises(OSError):
                self.save()
        self.assertIsNone(voice_profiles.saved("draft", "one"))
        orphan = next(settings.OUT.rglob("reference.wav"))
        staged = orphan.with_name(".reference.tmp")
        staged.write_bytes(b"partial")
        with self.assertLogs("audiogen", "WARNING"):
            voice_profiles.cleanup()
        self.assertTrue(orphan.exists())
        self.assertFalse(staged.exists())
        self.assertEqual(store.designed_catalog(), {})

    def test_profile_and_recording_survive_chapter_cleanup(self):
        books = self.root / "books"
        books.mkdir()
        voice = self.save()["id"]
        for name in ("a.fb2", "b.fb2"):
            (books / name).write_text(
                "<FictionBook><body><section><p>Один.</p></section></body></FictionBook>",
                encoding="utf8",
            )
            args = dict(book=name, chapter=1, voice=voice)
            chapter = projects.open_chapter(args)
            folder = settings.OUT / chapter["id"]
            original = projects.recording(folder, 0, chapter["rows"][0])
            chapter["rows"][0]["speaker"] = "Ryan"
            api.dispatch("save", chapter)
            reopened = projects.open_chapter(args)
            self.assertEqual(reopened["rows"][0]["speaker"], "Ryan")
            self.assertNotEqual(original, projects.recording(folder, 0, reopened["rows"][0]))
            projects.clear_audio(folder)
            path, _ = voice_profiles.resolve(voice)
        path.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "Смотритель"):
            voice_profiles.resolve(voice)
        path.unlink()
        self.assertEqual(projects.open_chapter(args)["id"], chapter["id"])
        with self.assertRaisesRegex(ValueError, "Смотритель"):
            voice_profiles.resolve(voice)


class Recovery(QueueCase):
    def test_queue_and_wav_survive_data_file_deletion(self):
        from studio_app import queue_manager, runtime

        self.record_chapter()
        state = projects.load(self.folder)
        wav = projects.recording(self.folder, 0, state["rows"][0])
        audio = wav.read_bytes()
        api.dispatch("queue-pause", {"paused": True})
        with patch.object(runtime, "background") as pool:
            api.dispatch("enqueue", dict(self.state, index=0))
            state = projects.load(self.folder)
            for name in (
                "batches",
                "pending_runs",
                "errors",
                "progress",
                "run",
                "busy",
            ):
                getattr(runtime, name).clear()
            pool.reset_mock()
            (self.root / "data.sqlite").unlink()
            self.assertEqual(queue_manager.restore_queue(), 1)
            pool.submit.assert_called_once()
            self.assertTrue(runtime.paused)
            self.assertEqual(projects.load(self.folder), state)
            self.assertEqual(wav.read_bytes(), audio)
