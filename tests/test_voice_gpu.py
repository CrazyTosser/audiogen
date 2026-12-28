import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import neural
from studio_app import gpu, runtime, settings, synthesis, voice_profiles


VOICE = "design_" + "1" * 32
OTHER = "design_" + "2" * 32


class ModelWorkers(unittest.TestCase):
    def setUp(self):
        self.devices = gpu.Devices()
        for card, kind in zip(self.devices.cards, ("custom", "base"), strict=True):
            card.kind = kind
            card.engine = "sdpa-b2"
            card.process = MagicMock()
            card.free = [gpu.Lane(card, MagicMock())]

    def test_select_loaded_model_and_wait_before_switching(self):
        first, second = self.devices.cards
        with (
            patch.object(neural, "check_weights") as check,
            patch.object(neural.multiprocessing, "get_context") as context,
            patch.object(self.devices.changed, "wait") as wait,
        ):
            context.return_value.Pipe.return_value = MagicMock(), MagicMock()
            base = self.devices.get("sdpa-b2", "base")
            self.assertIs(base.card, second)
            custom = self.devices.get("sdpa-b2")
            self.assertIs(custom.card, first)
            check.assert_not_called()

            def free_custom():
                wait.side_effect = AssertionError("Ожидание после освобождения карты")
                context.assert_not_called()
                self.devices.put(custom)

            wait.side_effect = free_custom
            design = self.devices.get("sdpa", "design")
            wait.assert_called_once()
            self.assertIs(design.card, first)
            self.assertEqual(first.kind, "design")
            check.assert_called_once_with("design")
            second.process.terminate.assert_not_called()
            self.assertEqual(second.used, 1)
            self.devices.put(design)
            self.devices.put(base)

    def test_missing_model_leaves_loaded_workers_usable(self):
        with (
            patch.object(neural, "check_weights", side_effect=FileNotFoundError),
            patch.object(neural.multiprocessing, "get_context") as context,
        ):
            with self.assertRaises(FileNotFoundError):
                self.devices.get("sdpa-b2", "design")
            context.assert_not_called()
            loaded = self.devices.get("sdpa-b2", "custom")
            self.assertEqual(loaded.card.kind, "custom")
            self.devices.put(loaded)

    def test_pipe_routes_operations_and_invalidates_disconnected_worker(self):
        lane = self.devices.cards[1].free[0]
        lane.pipe.recv.return_value = (True, {"gpu": 1})
        for fn, name in (
            (neural.synthesize, "single"),
            (neural.synthesize_pair, "pair"),
            (neural.synthesize_design, "design"),
            (neural.synthesize_clone, "clone"),
        ):
            result = lane.submit(fn, "тест").result()
            self.assertEqual(result["gpu"], 1)
            lane.pipe.send.assert_called_with((name, ("тест",)))
        lane.pipe.recv.side_effect = EOFError
        with self.assertRaises(RuntimeError):
            lane.submit(neural.synthesize_clone, "тест").result()
        self.assertIsNone(lane.card.kind)

    def test_worker_rejects_mismatched_operation_then_serves_clone(self):
        pipe = MagicMock()
        pipe.recv.side_effect = [("pair", ()), ("clone", ("тест",)), None]
        clone = MagicMock(return_value={"gpu": 0})
        with (
            patch.object(gpu, "generator") as generator,
            patch.dict(gpu.OPERATIONS, clone=("base", clone)),
            self.assertLogs("audiogen", level="ERROR"),
        ):
            gpu.serve(0, "sdpa", "base", pipe)
        first, second = pipe.send.call_args_list
        self.assertFalse(first.args[0][0])
        self.assertTrue(second.args[0][0])
        clone.assert_called_once_with("тест", generate=generator.return_value)


@patch.object(settings, "WINDOWS", False)
class VoiceRouting(unittest.TestCase):
    def test_only_builtin_singles_can_form_static_pairs(self):
        rows = [
            dict(text="Дверь открылась.", speaker=name)
            for name in ("", "Ryan", OTHER, "Vivian", VOICE, "")
        ]
        state = dict(voice=VOICE, rows=rows, _engine="sdpa-b2")
        groups = [[0], [1], [2], [3], [4, 5]]
        actual = synthesis.static_groups(state, groups)
        self.assertEqual([sorted(group) for group in actual], [[0], [1, 3], [2], [4, 5]])
        self.assertEqual([type(g) for g in actual], [list, tuple, list, list])
        self.assertEqual(synthesis.take_groups(state, range(6)), groups)

    def test_clone_uses_reference_and_preserves_take_options(self):
        pool = MagicMock()
        pool.submit.return_value.result.return_value = dict(gpu=1)
        ref = Path("reference.wav"), "В городе зажглись огни."
        target = Path("take.wav")
        with (
            patch.object(voice_profiles, "resolve", return_value=ref) as resolve,
            patch.object(runtime, "worker_stats", {}),
        ):
            synthesis.gpu_synthesis(pool, "Тихо.", target, VOICE, "stable", 0.3)
            resolve.assert_called_once_with(VOICE)
            pool.submit.assert_called_once_with(
                neural.synthesize_clone, "Тихо.", target, *ref, "stable", 0.3
            )
            self.assertIn(1, runtime.worker_stats)

    def test_failed_clone_releases_worker_and_keeps_old_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            row = dict(text="Тихо.", _token=1, _engine="faster")
            path = synthesis.recording(folder, 0, row)
            path.write_bytes(b"old")
            with (
                patch.object(runtime, "paused", False),
                patch.object(runtime, "batches", {folder.name: {"tokens": {0: 1}}}),
                patch.object(runtime, "progress", {folder.name: {0: "queued"}}),
                patch.object(runtime, "acquire") as acquire,
                patch.object(runtime, "release") as release,
                patch.object(synthesis, "notify_queue"),
                patch.object(synthesis, "gpu_synthesis", side_effect=RuntimeError),
            ):
                with self.assertRaises(RuntimeError):
                    synthesis.generate(folder, VOICE, 0, row)
                acquire.assert_called_once_with("sdpa", "base")
                release.assert_called_once_with(acquire.return_value)
                self.assertEqual(path.read_bytes(), b"old")
