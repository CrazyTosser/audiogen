from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch

from studio_app import projects, queue_manager, runtime, server, settings, store
from tests.test_queue_resume import QueueCase, wav


class AudioImpact(QueueCase):
    def setUp(self):
        super().setUp()
        self.old = projects.load(self.folder)

    def test_shifted_replicas(self):
        rows = [
            dict(text="Да.", gap=100),
            dict(text="Раз. Два.", gap=200, speaker=settings.VOICES[1]),
            dict(text="Да.", gap=0),
        ]
        self.old["rows"] = rows
        for i, row in enumerate(rows):
            wav(projects.recording(self.folder, i, row))
        old_path = projects.recording(self.folder, 2, rows[2])
        store.put(old_path.with_suffix(".takes.json"), ["дубль.wav"])
        proposed = dict(self.old, _replaced_slots=[1], rows=[
            dict(rows[0], slot=0),
            dict(text="Раз.", gap=100),
            dict(text="Два.", gap=200),
            dict(rows[2], slot=2),
        ])
        result = projects.audio_impact(self.folder, self.old, proposed)
        self.assertEqual((result["rerecord"], result["missing"]), (1, 2))
        self.assertTrue(result["warnings"])
        state = result["state"]
        self.assertNotIn("_replaced_slots", state)
        moved = state["rows"][3]
        self.assertEqual(projects.recording(self.folder, 3, moved), old_path)
        public = projects.view(self.folder, state)["rows"]
        self.assertEqual(public[3]["takes"], ["дубль.wav"])
        self.assertFalse(public[0]["takes"])
        for row in public[1:3]:
            self.assertFalse(row.get("speaker"))
            self.assertIsNone(row["audio"])

    def test_gap_only(self):
        self.record_chapter()
        wav(self.folder / "chapter.wav")
        rows = [dict(r, slot=i) for i, r in enumerate(self.old["rows"])]
        rows[0]["gap"] = 317
        result = projects.audio_impact(self.folder, self.old, dict(self.old, rows=rows))
        self.assertEqual((result["rerecord"], result["missing"], result["rebuild"]), (0, 0, 1))
        self.assertFalse(projects.view(self.folder, result["state"])["compiled"])
        self.assertTrue((self.folder / "chapter.wav").is_file())

    def test_change_and_return_does_not_reuse_recordings(self):
        original = dict(text="Солнце.", gap=0, speaker=settings.VOICES[1], spoken="Со́нце.")
        self.old.update(rows=[original], checkpoint=[dict(original, slot=1)])
        old_path = projects.recording(self.folder, 0, original)
        wav(old_path)
        wav(self.folder / ("2-" + "0" * 20 + ".wav"))
        store.put(self.folder / ("3-" + "0" * 20 + ".takes.json"), ["дубль.wav"])
        new = dict(self.old, rows=[dict(text="Луна.", gap=0, slot=0, spoken="Со́нце.")])
        first = projects.audio_impact(self.folder, self.old, new)
        self.assertEqual(first["rerecord"], 1)
        changed = first["state"]["rows"][0]
        self.assertEqual(changed["speaker"], original["speaker"])
        self.assertNotIn("spoken", changed)
        self.assertGreater(changed["slot"], 3)
        back = dict(first["state"], rows=[dict(changed, text="Солнце.")])
        second = projects.audio_impact(self.folder, first["state"], back)
        self.assertEqual(second["state"]["rows"][0]["spoken"], "Со́нце.")
        self.assertIsNone(projects.view(self.folder, second["state"])["rows"][0]["audio"])
        self.assertTrue(old_path.is_file())

    def test_deletion(self):
        self.record_chapter()
        proposed = dict(self.old, rows=[dict(self.old["rows"][1], slot=1)])
        impact = projects.audio_impact(self.folder, self.old, proposed)
        self.assertEqual((impact["rerecord"], impact["missing"]), (0, 0))

    def test_private_data(self):
        self.old.update(normalization={"rows": []}, _private=True)
        self.old["rows"][0]["_origin"] = 3
        public = projects.view(self.folder, self.old)
        self.assertNotIn("normalization", public)
        self.assertNotIn("_private", public)
        self.assertNotIn("_origin", public["rows"][0])

    def test_stale_restart(self):
        self.record_chapter()
        wav(self.folder / "chapter.wav")
        projects.save(self.folder, dict(self.old, assembly_stale=True))

        def download():
            with ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as http:
                thread = Thread(target=http.handle_request, daemon=True)
                thread.start()
                client = HTTPConnection(*http.server_address, timeout=15)
                try:
                    client.request("GET", f"/{self.key}/chapter.mp3")
                    response = client.getresponse()
                    response.read()
                    return response.status
                finally:
                    client.close()
                    thread.join(5)

        self.assertEqual(download(), 404)
        self.assertFalse(projects.view(self.folder, projects.load(self.folder))["compiled"])
        with ThreadPoolExecutor(1) as pool, patch.object(runtime, "assembly", pool):
            with runtime.lock:
                future = queue_manager.queue_assembly(self.folder)
            future.result(timeout=10)
        self.assertTrue(projects.view(self.folder, projects.load(self.folder))["compiled"])
        self.assertEqual(download(), 200)


class PartialApply(QueueCase):
    def preview(self):
        from studio_app import library, renormalization

        original = library.fresh_rows

        def fresh(*args, **kwargs):
            rows, ranges = original(*args, **kwargs)
            rows[0]["text"] += "!"
            return rows, ranges

        with patch.object(library, "fresh_rows", fresh), patch.object(
            runtime.background, "submit", side_effect=lambda fn, *args: fn(*args)
        ):
            token = renormalization.dispatch("renorm-start", self.state)
            report = renormalization.dispatch("renorm-status", token)
        self.addCleanup(renormalization._sessions.pop, token["token"], None)
        self.assertEqual(report["status"], "ready", report)
        return token, report["chapters"]

    def test_partial_apply(self):
        from studio_app import renormalization as renorm

        second = projects.open_chapter(dict(self.state, chapter=2))
        folder = self.root / second["id"]
        blocked = projects.load(self.folder)
        blocked["normalization"]["source"] = "changed"
        projects.save(self.folder, blocked)
        self.record_chapter()
        before = {p: p.read_bytes() for p in self.folder.glob("*.wav")}
        token, chapters = self.preview()
        first, last = chapters
        self.assertTrue(first["blocked"])
        self.assertFalse(last["blocked"])
        choice = {last["changes"][0]["id"]: {"mode": "replace"}}
        for payload in [dict(choices={"1": choice, "2": choice}), dict(prepareChapters=[1])]:
            with self.assertRaises(ValueError):
                renorm.dispatch("renorm-apply", dict(token, **payload))
        payload = dict(token, choices={"2": choice})
        renorm.dispatch("renorm-apply", payload)
        self.assertTrue(projects.load(folder)["rows"][0]["text"].endswith("!"))
        self.assertEqual(projects.load(self.folder), blocked)
        self.assertEqual(before, {p: p.read_bytes() for p in self.folder.glob("*.wav")})

    def test_history_confirmation_and_version(self):
        from studio_app import history, renormalization as renorm, structure

        old = projects.load(self.folder)
        after = structure.edit_state(old, dict(kind="delete", indices=[1]))
        state = history.commit(self.folder, old, after)
        token, chapters = self.preview()
        choice = {chapters[0]["changes"][0]["id"]: {"mode": "replace"}}
        payload = dict(token, choices={"1": choice})
        self.assertEqual(renorm.dispatch("renorm-estimate", payload)["historyLoss"], 1)
        with self.assertRaisesRegex(ValueError, "истори"):
            renorm.dispatch("renorm-apply", payload)
        self.assertEqual(history.summary(self.folder)["undoDepth"], 1)
        projects.save(self.folder, dict(state, version=state["version"] + 1))
        with self.assertRaisesRegex(ValueError, "изменились"):
            renorm.dispatch("renorm-apply", dict(payload, confirmHistory=True))
        token, _ = self.preview()
        renorm.dispatch("renorm-apply", dict(payload, **token, confirmHistory=True))
        self.assertEqual(history.summary(self.folder)["undoDepth"], 0)
        self.assertEqual(len(projects.load(self.folder)["rows"]), 1)
