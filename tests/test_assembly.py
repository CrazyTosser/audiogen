from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from unittest.mock import patch

import neural
from studio_app import api, projects, queue_store, runtime, synthesis
from tests.test_queue_resume import QueueCase, wav


class Assembly(QueueCase):
    def setUp(self):
        super().setUp()
        self.record_chapter()
        self.output = self.folder / "chapter.wav"
        self.inputs = set(self.folder.glob("*.wav"))
        for name in ("background", "assembly"):
            pool = self.enterContext(ThreadPoolExecutor(1))
            self.enterContext(patch.object(runtime, name, pool))

    def view(self):
        return projects.view(self.folder, projects.load(self.folder))

    def wait_idle(self):
        with runtime.queue_changed:
            self.assertTrue(
                runtime.queue_changed.wait_for(lambda: self.key not in runtime.busy, 5)
            )
        self.assertNotIn(self.key, runtime.snapshot())
        self.assertNotIn(self.folder, queue_store.folders(self.root))
        self.assertIsNone(self.view()["assembly"])

    @contextmanager
    def hold_assembly(self):
        # Stop just before publication, after the temporary WAV has been written.
        started, release = Event(), Event()
        join = neural.join

        def delayed(*args, **kwargs):
            join(*args, **kwargs)
            started.set()
            self.assertTrue(release.wait(10))

        with patch.object(neural, "join", side_effect=delayed) as combine:
            current = api.dispatch("enqueue", self.state)
            try:
                self.assertTrue(started.wait(5))
                self.assertFalse(self.output.exists())
                self.assertEqual(runtime.snapshot()[self.key]["assembly"], "running")
                self.assertEqual(self.view()["assembly"], "running")
                self.assertTrue(self.view()["active"])
                yield current
            finally:
                release.set()
                self.wait_idle()
            combine.assert_called_once()

    def retry(self):
        self.assertEqual(set(self.folder.glob("*.wav")), self.inputs)
        with patch.object(runtime.background, "submit") as submit:
            result = api.dispatch("generate", self.view())
            submit.assert_not_called()
        self.assertTrue(result["compiled"])
        self.assertFalse(result["active"])
        self.assertFalse(result["error"])

    def test_manual_scene_pause(self):
        state = projects.load(self.folder)
        state["rows"][0]["scene_after"] = True
        projects.save(self.folder, state)
        self.state["rows"][0]["gap"] = 0
        saved = api.dispatch("save", self.state)
        self.assertTrue(saved["rows"][0]["scene_after"])
        with patch.object(neural, "join", wraps=neural.join) as join:
            self.retry()
            self.assertEqual(join.call_args.args[2], [0, 0])

    def test_ready_chapter_bypasses_occupied_synthesis_pool(self):
        release, occupied = Event(), Event()

        def block(lines, path, voice, rate):
            occupied.set()
            self.assertTrue(release.wait(15))
            wav(path)

        other = projects.open_chapter(dict(self.state, chapter=2))
        self.enterContext(patch.object(synthesis, "render", side_effect=block))
        api.dispatch("enqueue", other)
        try:
            self.assertTrue(occupied.wait(5))
            # Both rows of the other chapter can start in parallel. Observe
            # acquisition only after those workers have entered render().
            with runtime.queue_changed:
                self.assertTrue(runtime.queue_changed.wait_for(
                    lambda: all(status == "running" for status in
                                runtime.progress[other["id"]].values()), 5
                ))
            with (
                patch.object(
                    runtime.background, "submit", wraps=runtime.background.submit
                ) as submit,
                patch.object(runtime, "acquire") as acquire,
                self.hold_assembly() as current,
            ):
                self.assertEqual(runtime.snapshot()[self.key]["jobs"], {})
                self.assertIn(
                    "running", runtime.snapshot()[other["id"]]["jobs"].values()
                )
                self.assertEqual(
                    queue_store.load(self.folder), dict(skip=False, jobs=[])
                )
                with self.assertRaises(ValueError):
                    api.dispatch("enqueue", current)
                submit.assert_not_called()
                acquire.assert_not_called()
            self.assertTrue(self.output.exists())
        finally:
            release.set()
            with runtime.queue_changed:
                self.assertTrue(
                    runtime.queue_changed.wait_for(
                        lambda: other["id"] not in runtime.busy, 5
                    )
                )
        self.assertTrue((self.root / other["id"] / "chapter.wav").exists())

    def test_assembly_after_last_fragment(self):
        min(self.inputs).unlink()
        with patch.object(
            synthesis, "render", side_effect=lambda text, path, *args: wav(path)
        ) as render:
            with self.hold_assembly():
                render.assert_called_once()
                jobs = runtime.snapshot()[self.key]["jobs"]
                self.assertFalse(set(jobs.values()) & {"queued", "running"})
        self.assertTrue(self.output.exists())

    def test_cancel_before_start_and_resubmit(self):
        release = Event()
        runtime.assembly.submit(release.wait, 10)
        with patch.object(neural, "join", wraps=neural.join) as join:
            try:
                current = api.dispatch("enqueue", self.state)
                self.assertEqual(current["assembly"], "queued")
                api.dispatch("cancel", current)
                self.assertNotIn(self.key, runtime.snapshot())
                api.dispatch("enqueue", self.view())
            finally:
                release.set()
            self.wait_idle()
            join.assert_called_once()
            self.assertTrue(self.output.exists())

    def test_cancel_during_join(self):
        with self.hold_assembly() as current:
            api.dispatch("cancel", current)
            self.assertTrue(queue_store.load(self.folder)["skip"])
        self.retry()

    def test_changed_version(self):
        with self.hold_assembly():
            state = projects.load(self.folder)
            state["version"] += 1
            projects.save(self.folder, state)
        self.assertTrue(self.view()["error"])
        self.retry()

    def test_changed_input(self):
        with self.hold_assembly():
            wav(min(self.inputs), size=9600)
        self.assertTrue(self.view()["error"])
        self.retry()

    def test_failed_join(self):
        def fail(paths, target, gaps):
            target.write_bytes(b"partial")
            raise OSError("disk full")

        with patch.object(neural, "join", side_effect=fail):
            api.dispatch("enqueue", self.state)
            self.wait_idle()
        self.assertIn("disk full", self.view()["error"])
        self.retry()

    def test_failed_submit(self):
        with (
            patch.object(
                runtime.assembly, "submit", side_effect=RuntimeError("closed")
            ),
            self.assertRaises(RuntimeError),
        ):
            api.dispatch("enqueue", self.state)
        self.wait_idle()
        self.assertTrue(self.view()["error"])
        self.retry()
