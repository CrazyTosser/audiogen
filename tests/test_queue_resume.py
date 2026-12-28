import tempfile
import json
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from studio_app import (
    api,
    projects,
    queue_manager,
    queue_store,
    runtime,
    settings,
    synthesis,
)


def wav(path, size=4800):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", "NONE"))
        stream.writeframes(bytes(size))


class QueueCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(runtime, "paused", False))
        self.enterContext(patch.object(settings, "OUT", self.root))
        self.enterContext(patch.object(settings, "WINDOWS", True))
        for name in ("batches", "pending_runs", "errors", "progress", "run", "busy"):
            self.enterContext(
                patch.object(runtime, name, set() if name == "busy" else {})
            )
        self.state = projects.open_chapter(
            dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
        )
        self.key = self.state["id"]
        self.folder = self.root / self.key

    def record_chapter(self):
        for i, row in enumerate(self.state["rows"]):
            wav(projects.recording(self.folder, i, row))


class Resume(QueueCase):
    def setUp(self):
        super().setUp()
        self.executor = self.enterContext(patch.object(runtime, "background", Mock()))
        self.assembly = self.enterContext(patch.object(runtime, "assembly", Mock()))

    def restart(self):
        for name in ("batches", "pending_runs", "errors", "progress", "run", "busy"):
            getattr(runtime, name).clear()
        self.executor.reset_mock()
        self.assembly.reset_mock()
        return queue_manager.restore_queue()

    def run_restored(self):
        for pool in (self.executor, self.assembly):
            for call in pool.submit.call_args_list:
                fn, *args = call.args
                fn(*args)

    def test_pause_resume_after_restart(self):
        api.dispatch("queue-pause", {"paused": True})
        current = api.dispatch("enqueue", self.state)
        runtime.paused = False
        self.assertEqual(self.restart(), 1)
        self.assertTrue(api.dispatch("runtime", {})["paused"])
        waiting = threading.Event()
        original = synthesis.wait_ready

        def observe(*args):
            waiting.set()
            return original(*args)

        with (
            patch.object(synthesis, "wait_ready", observe),
            patch.object(
                synthesis, "render", side_effect=lambda text, path, *args: wav(path)
            ) as render,
            ThreadPoolExecutor(1) as pool,
        ):
            future = pool.submit(self.run_restored)
            try:
                self.assertTrue(waiting.wait(3))
                self.assertEqual(runtime.progress[self.key], {0: "queued", 1: "queued"})
                api.dispatch("cancel", dict(current, index=1))
                render.assert_not_called()
            finally:
                api.dispatch("queue-pause", {"paused": False})
            future.result(timeout=3)
            render.assert_called_once()
        runtime.paused = True
        self.assertEqual(self.restart(), 0)
        self.assertFalse(runtime.paused)

    def test_pause_while_waiting_for_device(self):
        acquired = threading.Event()

        def acquire(engine):
            api.dispatch("queue-pause", {"paused": True})
            acquired.set()
            return None

        current = api.dispatch("enqueue", dict(self.state, index=0))
        with (
            patch.object(runtime, "acquire", acquire),
            patch.object(synthesis, "render") as render,
            ThreadPoolExecutor(1) as pool,
        ):
            future = pool.submit(self.run_restored)
            try:
                self.assertTrue(acquired.wait(3))
                api.dispatch("cancel", current)
                future.result(timeout=3)
                render.assert_not_called()
            finally:
                runtime.set_paused(False)

    def test_pause_clock(self):
        with patch.object(runtime.time, "monotonic", return_value=100) as clock:
            runtime.begin_run()
            runtime.busy.add("chapter")
            clock.return_value = 110
            runtime.set_paused(True)
            clock.return_value = 200
            self.assertEqual(runtime.active_time(), 110)
            runtime.set_paused(False)
            clock.return_value = 205
            self.assertEqual(runtime.active_time(), 115)

    def test_restore_designed_fragment_with_completed_builtin(self):
        from studio_app import voice_profiles

        with (
            patch.object(settings, "WINDOWS", False),
            patch.object(settings, "VOICE_LABELS"),
            patch.object(settings, "VOICE_KINDS"),
            patch.object(settings, "VOICES"),
            patch.object(runtime, "acquire") as acquire,
            patch.object(runtime, "release"),
            patch.object(runtime, "worker_stats", {}),
        ):
            settings.load_voices()
            ref = self.root / "sample.wav"
            wav(ref)
            voice = voice_profiles.save(
                "draft", "sample", "Маяк", "Тихий", "Текст.", ref, "v1", "v2"
            )["id"]
            state = projects.open_chapter(dict(book="demo.fb2", voice="Ryan", chapter=1))
            state["rows"][1]["speaker"] = voice
            state = api.dispatch("save", state)
            folder = self.root / state["id"]
            api.dispatch("queue-pause", {"paused": True})
            api.dispatch("enqueue", state)
            original = projects.recording(folder, 0, state["rows"][0])
            wav(original)
            before = original.read_bytes()
            settings.load_voices()
            self.assertEqual(self.restart(), 1)
            self.assertTrue(runtime.paused)
            self.assertEqual(runtime.progress[state["id"]], {1: "queued"})
            api.dispatch("queue-pause", {"paused": False})

            def clone(fn, text, target, source, transcript, *args):
                self.assertIs(fn, synthesis.neural.synthesize_clone)
                self.assertEqual((source, transcript), voice_profiles.resolve(voice))
                wav(target)
                return Mock(result=lambda: dict(gpu=0, audio=0.1))

            acquire.return_value.submit.side_effect = clone
            self.run_restored()
            acquire.assert_called_once_with("sdpa", "base")
            self.assertEqual(original.read_bytes(), before)
            self.assertTrue((folder / "chapter.wav").exists())
            self.assertEqual(self.restart(), 0)
            api.dispatch("clear-audio", projects.open_chapter(
                dict(book="demo.fb2", voice="Ryan", chapter=1)
            ))
            self.assertEqual(voice_profiles.resolve(voice)[0].read_bytes(), ref.read_bytes())

    def test_partial_chapter(self):
        api.dispatch("enqueue", self.state)
        self.assertIn(self.folder, queue_store.folders(self.root))
        # Power loss after the first atomic WAV rename, before checkpointing.
        first = projects.recording(self.folder, 0, self.state["rows"][0])
        wav(first)
        self.assertEqual(self.restart(), 1)
        self.assertEqual(runtime.progress[self.key], {1: "queued"})
        self.assertEqual(queue_manager.restore_queue(), 0)
        with patch.object(
            synthesis, "render", side_effect=lambda text, path, *args: wav(path)
        ) as render:
            self.run_restored()
        self.assertEqual(render.call_count, 1)
        self.assertTrue((self.folder / "chapter.wav").exists())
        self.assertNotIn(self.folder, queue_store.folders(self.root))
        self.assertEqual(self.restart(), 0)

    def test_rerecord_and_mixed_takes(self):
        first = projects.recording(self.folder, 0, self.state["rows"][0])
        wav(first)
        current = api.dispatch(
            "enqueue", dict(self.state, index=0, engine="faster", profile="stable")
        )
        current = api.dispatch("enqueue", dict(current, index=1, takes=4, mixed=True))
        current = api.dispatch("checkpoint", current)
        self.assertEqual(self.restart(), 2)
        a, b = [call.args[2] for call in self.executor.submit.call_args_list]
        self.assertEqual((a["_engine"], a["_profile"]), ("faster", "stable"))
        self.assertEqual((b["_takes"], b["_mixed"]), (4, True))
        self.assertEqual(runtime.batches[self.key]["version"], current["version"])
        api.dispatch("cancel", dict(current, index=1))
        self.assertEqual(self.restart(), 1)
        self.assertEqual(runtime.progress[self.key], {0: "queued"})
        api.dispatch("cancel", current)
        self.assertEqual(self.restart(), 0)
        self.assertNotIn(self.folder, queue_store.folders(self.root))

    def test_scene_groups_after_restart(self):
        state = projects.load(self.folder)
        state["rows"][0].update(scene_after=True, gap=0)
        projects.save(self.folder, state)
        api.dispatch("enqueue", dict(self.state, continuous=True))
        with patch.object(projects, "normalized_rows") as prepare:
            self.assertEqual(self.restart(), 1)
            prepare.assert_not_called()
        self.assertEqual(self.executor.submit.call_args.args[3], [[0], [1]])
        self.assertEqual(projects.load(self.folder)["rows"], state["rows"])

    def test_group_and_assembly(self):
        state = projects.load(self.folder)
        state["rows"][0]["scene_after"] = True
        projects.save(self.folder, state)
        api.dispatch("enqueue", dict(self.state, group=[0, 1]))
        wav(projects.recording(self.folder, 0, self.state["rows"][0]))
        self.assertEqual(self.restart(), 1)
        self.assertEqual(self.executor.submit.call_args.args[3:], ([[0, 1]], True))
        wav(projects.recording(self.folder, 1, self.state["rows"][1]))
        self.assertEqual(self.restart(), 1)
        self.executor.submit.assert_not_called()
        self.assembly.submit.assert_called_once()
        self.assertEqual(runtime.snapshot()[self.key]["assembly"], "queued")
        self.run_restored()
        self.assertTrue((self.folder / "chapter.wav").exists())

    def test_restart_before_assembly(self):
        self.record_chapter()
        api.dispatch("enqueue", self.state)
        self.assertEqual(queue_store.load(self.folder), dict(skip=False, jobs=[]))
        self.assertEqual(self.restart(), 1)
        self.executor.submit.assert_not_called()
        self.assembly.submit.assert_called_once()
        self.assertEqual(queue_manager.restore_queue(), 0)
        self.run_restored()
        self.assertTrue((self.folder / "chapter.wav").exists())
        self.assertEqual(self.restart(), 0)

    def test_cancelled_assembly_stays_cancelled_after_restart(self):
        self.record_chapter()
        current = api.dispatch("enqueue", self.state)
        api.dispatch("cancel", current)
        self.assertEqual(self.restart(), 0)
        self.executor.submit.assert_not_called()
        self.assembly.submit.assert_not_called()
        self.assertNotIn(self.folder, queue_store.folders(self.root))

    def test_restart_rechecks_inputs_before_assembly(self):
        self.record_chapter()
        current = api.dispatch("enqueue", self.state)
        projects.recording(self.folder, 0, self.state["rows"][0]).unlink()
        self.assertEqual(self.restart(), 0)
        self.assembly.submit.assert_not_called()
        self.assertNotIn(self.folder, queue_store.folders(self.root))
        api.dispatch("enqueue", current)
        self.assertEqual(runtime.progress[self.key], {0: "queued"})

    def test_legacy_import(self):
        current = api.dispatch("enqueue", dict(self.state, index=1, engine="faster"))
        old = queue_store.load(self.folder)
        db = self.root / "queue.sqlite"
        db.unlink()
        manifest = self.folder / "queue.json"
        manifest.write_text(json.dumps(old))
        marker = self.root / "queue.paused"
        marker.touch()
        self.assertEqual(self.restart(), 1)
        self.assertTrue(runtime.paused)
        self.assertEqual(queue_store.load(self.folder), old)
        self.assertFalse(manifest.exists())
        self.assertFalse(marker.exists())
        api.dispatch("cancel", current)
        runtime.set_paused(False)
        self.assertEqual(self.restart(), 0)
        self.assertFalse(runtime.paused)

    def test_checkpoint_rollback(self):
        api.dispatch("enqueue", dict(self.state, index=1))
        previous = queue_store.load(self.folder)
        with self.assertRaises(OSError):
            queue_store.save(self.folder, dict(skip=True, jobs=previous["jobs"] * 2))
        self.assertEqual(queue_store.load(self.folder), previous)

    def test_write_failure(self):
        with patch.object(
            queue_manager.journal, "write", side_effect=OSError("disk full")
        ):
            with self.assertRaises(OSError):
                api.dispatch("enqueue", self.state)
        self.assertFalse(runtime.busy)
        self.executor.submit.assert_not_called()
