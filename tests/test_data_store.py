import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr
from pathlib import Path
from unittest.mock import patch

import neural
from studio_app import api, projects, settings, store
from tests.test_queue_resume import QueueCase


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
