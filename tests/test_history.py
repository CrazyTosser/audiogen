import sqlite3
from contextlib import closing
from unittest.mock import patch

from studio_app import history, projects, store, structure
from tests.test_queue_resume import QueueCase, wav


class HistoryTests(QueueCase):
    def setUp(self):
        super().setUp()
        self.before = projects.load(self.folder)
        self.path = projects.recording(self.folder, 0, self.before["rows"][0])

    def delete(self, state, *, allow_loss=False):
        after = structure.edit_state(state, dict(kind="delete", indices=[0]))
        return history.commit(self.folder, state, after, allow_loss=allow_loss)

    def test_restart_roundtrip(self):
        wav(self.path)
        take = self.folder / "0-0123456789abcdef0123.wav"
        wav(take, 123)
        manifest = {take.name: {"style": "спокойно"}}
        store.put(self.path.with_suffix(".takes.json"), manifest)
        expected = [file.read_bytes() for file in (self.path, take)]
        changed = self.delete(self.before)
        self.assertIn(0, history.reserved_slots(self.folder))
        history.recover()
        restored = history.move(self.folder, "undo", changed["version"])
        self.assertEqual([file.read_bytes() for file in (self.path, take)], expected)
        self.assertEqual(projects.alternatives(self.path), manifest)
        history.move(self.folder, "redo", restored["version"])
        self.assertEqual(projects.load(self.folder)["rows"], changed["rows"])
        self.assertFalse(projects.alternatives(self.path))

    def test_limits(self):
        self.assertEqual(history.MAX_BYTES, 2 * 1024**3)
        state = self.before
        for i in range(51):
            after = structure.edit_state(state, dict(kind="duplicate", indices=[0]))
            after["rows"][1]["slot"] = i + 2
            state = history.commit(self.folder, state, after)
        self.assertEqual(history.summary(self.folder)["undoDepth"], 50)
        self.assertTrue(history.summary(self.folder)["historyNotice"])
        wav(self.path)
        with patch.object(history, "MAX_BYTES", 1):
            with self.assertRaises(history.ConfirmationRequired):
                self.delete(state)
            self.assertEqual(projects.load(self.folder), state)
            self.assertTrue(self.path.exists())
            self.delete(state, allow_loss=True)
            self.assertEqual(history.summary(self.folder)["undoDepth"], 0)

    def test_crash(self):
        wav(self.path)
        original = self.path.read_bytes()
        with closing(sqlite3.connect(self.root / "data.backup.sqlite")) as db, db:
            db.execute("""CREATE TRIGGER stop_write BEFORE INSERT ON documents
                          BEGIN SELECT RAISE(ABORT, 'mirror failed'); END""")
        with self.assertRaisesRegex(OSError, "mirror failed"):
            self.delete(self.before)
        self.assertEqual(projects.load(self.folder), self.before)
        self.assertEqual(self.path.read_bytes(), original)
        with closing(sqlite3.connect(self.root / "data.backup.sqlite")) as db, db:
            db.execute("DROP TRIGGER stop_write")
        changed = self.delete(self.before)
        with patch.object(history, "_publish", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                history.move(self.folder, "undo", changed["version"])
        version = projects.load(self.folder)["version"]
        redone = history.move(self.folder, "redo", version)
        history.move(self.folder, "undo", redone["version"])
        history.recover()
        history.recover()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(history.summary(self.folder)["redoDepth"], 1)

    def test_checkpoint_does_not_consume_history_quota(self):
        wav(self.path)
        self.before["checkpoint"] = self.before["rows"]
        projects.save(self.folder, self.before)
        with patch.object(history, "MAX_BYTES", 1):
            self.delete(self.before)
        self.assertTrue(self.path.exists())
        self.assertEqual(history.summary(self.folder)["undoDepth"], 1)

    def test_shared_quota(self):
        wav(self.path)
        other = projects.open_chapter(dict(self.state, chapter=2))
        folder = self.root / other["id"]
        before = projects.load(folder)
        other_path = projects.recording(folder, 0, before["rows"][0])
        wav(other_path, 1200)
        with patch.object(history, "MAX_BYTES", self.path.stat().st_size):
            self.delete(self.before)
            after = structure.edit_state(before, dict(kind="delete", indices=[0]))
            history.commit(folder, before, after)
        self.assertEqual(history.summary(self.folder)["undoDepth"], 0)
        self.assertEqual(history.summary(folder)["undoDepth"], 1)
        self.assertTrue(history.summary(self.folder)["historyNotice"])
