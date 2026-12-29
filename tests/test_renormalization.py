from contextlib import closing
import time
from unittest.mock import patch

from studio_app import api, projects, runtime, store, library
from tests.test_queue_resume import QueueCase


class BaseTests(QueueCase):
    def test_new_base(self):
        old = projects.load(self.folder)["rows"]
        self.state["rows"][0]["text"] = "Исправлено."
        api.dispatch("save", self.state)
        base = projects.load(self.folder)["normalization"]
        self.assertEqual(base["rows"], old)
        self.assertEqual(len(base["ranges"]), len(old))

    def test_legacy_checkpoint(self):
        state = projects.load(self.folder)
        state.pop("normalization", None)
        state["checkpoint"] = state["rows"]
        projects.save(self.folder, state)
        projects.open_chapter(state)
        self.assertNotIn("normalization", projects.load(self.folder))


class PreviewTests(QueueCase):
    def preview(self, expected="ready"):
        token = api.dispatch("renorm-start", self.state)
        for _ in range(500):
            data = api.dispatch("renorm-status", token)
            if data["status"] != "running":
                self.assertEqual(data["status"], expected, data)
                return token, data
            time.sleep(.01)
        self.fail("Просмотр не завершён")

    def changed(self):
        original = library.fresh_rows

        def fresh(*args, **kwargs):
            rows, ranges = original(*args, **kwargs)
            rows[0]["text"] = "Другая строка."
            return rows, ranges

        with patch.object(library, "fresh_rows", fresh):
            token, report = self.preview()
        change = report["chapters"][0]["changes"][0]
        return dict(token, choices={"1": {change["id"]: {"mode": "replace"}}})

    def test_cancel_no_writes(self):
        with patch.object(store, "put_many") as write:
            token, report = self.preview()
            self.assertFalse(report["chapters"][0]["changes"])
            api.dispatch("renorm-cancel", token)
            write.assert_not_called()

    def test_preparation_only(self):
        token, report = self.preview()
        self.assertTrue(report["chapters"][1]["prepare"])
        api.dispatch("renorm-apply", dict(token, prepareChapters=[2]))
        self.assertFalse(self.preview()[1]["chapters"][1]["prepare"])
        self.assertEqual(len(store.documents(self.root, "*/state.json")), 1)

    def test_apply_and_replay(self):
        data = self.changed()
        self.assertEqual(api.dispatch("renorm-estimate", data)["chapters"], 1)
        api.dispatch("renorm-apply", data)
        state = projects.load(self.folder)
        self.assertEqual(state["rows"][0]["text"], "Другая строка.")
        with self.assertRaises(ValueError):
            api.dispatch("renorm-apply", data)

    def test_busy_and_changed_recording(self):
        data = self.changed()
        before = projects.load(self.folder)
        runtime.busy.add(self.key)
        with self.assertRaises(ValueError):
            api.dispatch("renorm-apply", data)
        runtime.busy.clear()
        self.record_chapter()
        with self.assertRaises(ValueError):
            api.dispatch("renorm-apply", data)
        self.assertEqual(projects.load(self.folder), before)

    def test_legacy_chapter_mismatch(self):
        state = projects.load(self.folder)
        state.pop("normalization")
        state["rows"] = [dict(text="Совсем другой раздел.", gap=0)]
        projects.save(self.folder, state)
        token, report = self.preview()
        self.assertEqual(report["issues"][0]["reason"], "no_anchor")
        for action in ("renorm-estimate", "renorm-apply"):
            with self.assertRaisesRegex(ValueError, "Границы глав"):
                api.dispatch(action, dict(token, prepareChapters=[2]))

    def test_legacy_recovery_requires_unique_complete_match(self):
        second = projects.open_chapter(dict(self.state, chapter=2))
        folder = self.root / second["id"]
        first = projects.load(self.folder)
        last = projects.load(folder)
        first.pop("normalization")
        last.pop("normalization")
        first["rows"] = [dict(text="Другой раздел.", gap=0)]
        projects.save(self.folder, first)
        projects.save(folder, last)
        _, report = self.preview()
        self.assertEqual([c["blocked"] for c in report["chapters"]], [True, False])

        # Одно совпадение при расхождении остального текста не закрывает диапазон.
        projects.save(folder, dict(last, rows=last["rows"][:1]))
        self.assertTrue(self.preview()[1]["chapters"][1]["blocked"])

        # Одинаковые сохранённые главы не дают уникального соответствия.
        projects.save(folder, last)
        projects.save(self.folder, dict(first, rows=last["rows"]))
        self.assertTrue(self.preview()[1]["chapters"][1]["blocked"])

        # Дубликат последовательности в текущем разбиении тоже неоднозначен.
        projects.save(self.folder, first)
        with patch.object(library, "fresh_rows", return_value=(last["rows"], [0, 1])):
            self.assertTrue(self.preview()[1]["chapters"][1]["blocked"])

    def test_legacy_recovery_requires_two_distinct_unique_edges(self):
        second = projects.open_chapter(dict(self.state, chapter=2))
        folder = self.root / second["id"]
        first = projects.load(self.folder)
        last = projects.load(folder)
        first.pop("normalization")
        last.pop("normalization")

        def rows(text):
            return [dict(text=word, gap=0) for word in text.split()]

        def blocked(old, new, *, other_saved="иная", other_fresh="первая"):
            projects.save(self.folder, dict(first, rows=rows(other_saved)))
            projects.save(folder, dict(last, rows=rows(old)))
            versions = [(rows(s), list(range(len(s.split())))) for s in (other_fresh, new)]
            with patch.object(library, "fresh_rows", side_effect=versions):
                _, report = self.preview()
            self.assertTrue(report["chapters"][0]["blocked"])
            return report["chapters"][1]["blocked"]

        old, new = "а б старая в г", "а б новая часть в г"
        self.assertFalse(blocked(old, new))
        self.assertTrue(blocked(old, "а б новая в д"))
        self.assertTrue(blocked(old, "д б новая в г"))
        self.assertTrue(blocked("а б в", "а б новая б в"))
        self.assertTrue(blocked("а б старая б в", "а б в"))
        for duplicate in ("а б", "в г"):
            self.assertTrue(blocked(old, new, other_saved="иначе " + duplicate))
            self.assertTrue(blocked(old, new, other_fresh="иначе " + duplicate))
        self.assertTrue(blocked(old, "а б новая а б в г"))
        self.assertTrue(blocked("а б в г старая в г", new))

    def test_boundary_report(self):
        from studio_app import renormalization

        projects.open_chapter(dict(self.state, chapter=2))
        state = projects.load(self.folder)
        state["normalization"]["source"] = "old"
        projects.save(self.folder, state)
        real = renormalization.chapters
        with patch.object(renormalization, "chapters", lambda stream: [next(real(stream))]):
            issues = self.preview()[1]["issues"]
        self.assertEqual([(i["chapter"], i["title"], i["reason"]) for i in issues],
                         [(1, "Утро", "source_changed"), (2, "", "extra_chapter")])
        self.assertTrue(all(i["detail"] for i in issues))

    def test_repeated_anchor(self):
        state = projects.load(self.folder)
        state.pop("normalization")
        state["rows"] = [dict(text="Повтор.", gap=0)]
        projects.save(self.folder, state)
        self.record_chapter()

        def snapshot():
            return (store.documents(self.root, "*"),
                    {p.name: p.read_bytes() for p in self.folder.glob("*.wav")})

        before = snapshot()
        self.assertTrue(before[1])
        real = library.fresh_rows

        def repeated(*args, **kwargs):
            rows, blocks = real(*args, **kwargs)
            rows[0]["text"] = "Повтор."
            return rows, blocks

        with patch.object(library, "fresh_rows", repeated):
            issues = self.preview()[1]["issues"]
        self.assertEqual([(i["chapter"], i["reason"]) for i in issues], [(1, "no_anchor")])
        self.assertEqual(snapshot(), before)

    def test_changed_dictionary(self):
        from studio_app.lexicon import accent_file

        data = self.changed()
        store.put(accent_file(self.state["book"]), {"stress": {"город": "го́род"}})
        with self.assertRaises(ValueError):
            api.dispatch("renorm-apply", data)

    def test_mirror_failure(self):
        import sqlite3

        before = projects.load(self.folder)
        data = self.changed()
        data["prepareChapters"] = [2]
        with closing(sqlite3.connect(self.root / "data.backup.sqlite")) as db, db:
            db.execute("""CREATE TRIGGER stop_write BEFORE INSERT ON documents
                       BEGIN SELECT RAISE(ABORT, 'mirror failed'); END""")
        with self.assertRaisesRegex(OSError, "mirror failed"):
            api.dispatch("renorm-apply", data)
        self.assertEqual(projects.load(self.folder), before)
        self.assertTrue(self.preview()[1]["chapters"][1]["prepare"])

    def test_changed_take(self):
        data = self.changed()
        path = projects.recording(self.folder, 0, self.state["rows"][0])
        store.put(path.with_suffix(".takes.json"), ["new.wav"])
        with self.assertRaises(ValueError):
            api.dispatch("renorm-apply", data)

    def test_other_voice_and_checkpoint(self):
        from studio_app import settings

        other = projects.open_chapter(dict(self.state, voice=settings.VOICES[1]))
        folder = self.root / other["id"]
        before = projects.load(folder)
        api.dispatch("checkpoint", self.state)
        checkpoint = projects.load(self.folder)["checkpoint"]
        api.dispatch("renorm-apply", self.changed())
        self.assertEqual(projects.load(folder), before)
        self.assertEqual(projects.load(self.folder)["checkpoint"], checkpoint)
