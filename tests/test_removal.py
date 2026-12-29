from pathlib import Path
from unittest.mock import patch

from studio_app import library, projects, removal, runtime, settings, store, transfer, transfer_api
from tests.test_queue_resume import QueueCase, wav


class RemovalTests(QueueCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(settings, "ROOT", self.root))
        self.raw = Path("demo.fb2").read_bytes()
        self.book = "Книга.fb2"

    def add(self, name):
        library.import_book(name, self.raw, lambda _: None)
        return projects.open_chapter(dict(book=name, chapter=1, voice=settings.VOICES[0]))

    def test_flags(self):
        for delete in (True, False):
            for export in (True, False):
                name = f"Книга{delete}{export}.fb2"
                view = self.add(name)
                folder = self.root / view["id"]
                wav(folder / "chapter.wav")
                archive = self.root / "backup.zip"
                revision = removal.preview(name)["revision"]
                receipt = None
                if export:
                    with self.assertRaises(ValueError):
                        removal.remove(name, revision, delete_fb2=delete,
                                       export_receipt=None, skip_export=False)
                    self.assertTrue(folder.exists())
                    receipt = "test"
                    self.assertEqual(transfer.export_project(transfer.snapshot(name, {}), archive),
                                     revision)
                    transfer_api._receipts[receipt] = (name, revision)
                removal.remove(name, revision, delete_fb2=delete,
                               export_receipt=receipt, skip_export=not export)
                removal.recover()
                self.assertNotIn(name, library.books())
                self.assertFalse(folder.exists())
                self.assertFalse(store.exists(folder / "state.json"))
                self.assertEqual((self.root / "books" / name).exists(), not delete)
                if export:
                    self.assertEqual(transfer.import_project(archive, name)["name"], name)
                else:
                    self.assertEqual(self.add(name)["version"], 0)

    def test_demo(self):
        name = "demo.fb2"
        removal.remove(name, removal.preview(name)["revision"], delete_fb2=True,
                       export_receipt=None, skip_export=True)
        self.assertEqual(Path(name).read_bytes(), self.raw)
        self.assertFalse(library.books())
        library.import_book(name, self.raw, lambda _: None)
        self.assertIn(name, library.books())

    def test_ownership(self):
        first = self.add(self.book)
        second = self.add("Копия.fb2")
        folder = self.root / first["id"]
        other = self.root / second["id"]
        before = projects.load(other)
        cache = library.prepared(self.raw, {})
        cached = store.documents(cache, "*")
        def remove(revision):
            removal.remove(self.book, revision, delete_fb2=True, export_receipt=None,
                           skip_export=True)
        revision = removal.preview(self.book)["revision"]
        alternate = projects.open_chapter(dict(book=self.book, chapter=1, voice=settings.VOICES[1]))
        with self.assertRaises(ValueError):
            remove(revision)
        revision = removal.preview(self.book)["revision"]
        runtime.pending_runs[alternate["id"]] = [1]
        with self.assertRaises(ValueError):
            remove(revision)
        runtime.pending_runs.clear()
        with patch.object(removal, "_commit", side_effect=OSError), self.assertRaises(OSError):
            remove(revision)
        self.assertTrue(folder.exists())
        self.assertIn(self.book, library.books())
        remove(revision)
        self.assertEqual(projects.load(other), before)
        self.assertTrue(cached)
        self.assertEqual(store.documents(cache, "*"), cached)
