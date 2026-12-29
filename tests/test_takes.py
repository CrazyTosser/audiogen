import tempfile
import unittest
from pathlib import Path
import wave
from unittest.mock import patch

import numpy as np

import neural
from studio_app import api, projects, settings, synthesis
from studio_app import runtime
from tests.test_queue_resume import QueueCase


class SceneEditing(QueueCase):
    def setUp(self):
        super().setUp()
        state = projects.load(self.folder)
        state["rows"] = [
            dict(text="До.", gap=850),
            dict(text="Ещё.", gap=0, scene_after=True),
            dict(text="После.", gap=0),
        ]
        projects.save(self.folder, state)
        self.state = projects.view(self.folder, state)

    def test_merge_and_restore(self):
        self.assertEqual(synthesis.take_groups(self.state, range(3)), [[0, 1], [2]])
        current = api.dispatch("checkpoint", self.state)
        current["rows"][0]["scene_after"] = True
        del current["rows"][1]["scene_after"]
        saved = api.dispatch("save", current)
        self.assertNotIn("scene_after", saved["rows"][0])
        self.assertTrue(saved["rows"][1]["scene_after"])
        before = api.dispatch("save", dict(saved, merge=[0, 1]))
        self.assertTrue(before["rows"][0]["scene_after"])
        with self.assertRaisesRegex(ValueError, "история"):
            api.dispatch("restore", before)
        restored = api.dispatch("restore", dict(before, allowLoss=True))
        self.assertTrue(restored["rows"][1]["scene_after"])
        across = api.dispatch("save", dict(restored, merge=[1, 2]))
        self.assertNotIn("scene_after", across["rows"][1])

    def test_switch_and_reopen(self):
        target = dict(self.state, voice=settings.VOICES[1])
        other = projects.open_chapter(target)
        source = dict(sourceVoice=self.state["voice"], sourceVersion=self.state["version"])
        kept = api.dispatch("switch", dict(other, mode="keep", **source))
        with patch.object(api, "normalized_rows", return_value=[]):
            with self.assertRaisesRegex(ValueError, "В главе нет текста для озвучки"):
                api.dispatch("switch", dict(kept, mode="reset", **source))
        with patch.object(projects, "normalized_rows") as prepare:
            api.dispatch("clear-audio", kept)
            reopened = projects.open_chapter(target)
            prepare.assert_not_called()
        self.assertTrue(reopened["rows"][1]["scene_after"])
        self.assertEqual(reopened["rows"][1]["gap"], 0)
        reset = api.dispatch("switch", dict(reopened, mode="reset", **source))
        self.assertEqual(reset["rows"], other["rows"])


class Takes(unittest.TestCase):
    def test_static_pairs(self):
        rows = [dict(text="слово " * n) for n in (30, 2, 29, 3, 10)]
        groups = [[i] for i in range(len(rows))]
        state = dict(rows=rows, _engine="sdpa-b2")
        with patch.object(settings, "WINDOWS", False):
            paired = synthesis.static_groups(state, groups)
            self.assertEqual([sorted(g) for g in paired], [[0, 2], [1, 3], [4]])
            self.assertIsInstance(paired[0], tuple)
            self.assertEqual(synthesis.static_groups(state, [[0, 1]]), [[0, 1]])
            self.assertEqual(
                synthesis.static_groups(dict(state, _engine="faster"), groups), groups
            )

    def test_static_chapter(self):
        def submit(fn, jobs, profile):
            self.assertIs(fn, neural.synthesize_pair)
            for _, path, _ in jobs:
                with wave.open(str(path), "wb") as w:
                    w.setparams((1, 2, 100, 0, "NONE", "NONE"))
                    w.writeframes(bytes(200))
            from concurrent.futures import Future

            future = Future()
            future.set_result(dict(errors=[None, None], audio=2, gpu=0))
            return future

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
            patch.object(settings, "WINDOWS", False),
            patch.object(runtime, "acquire") as acquire,
            patch.object(runtime, "release"),
            patch.object(runtime, "worker_stats", {}),
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            current = projects.open_chapter(args)
            current["rows"][0]["text"] = current["rows"][1]["text"]
            current = api.dispatch("save", current)
            acquire.return_value.submit.side_effect = submit
            result = api.dispatch("generate", current)
            self.assertTrue(result["compiled"])
            self.assertEqual(acquire.return_value.submit.call_count, 1)
            self.assertEqual(runtime.run["audio"], 2)

    def test_pair_retries(self):
        from unittest.mock import MagicMock

        torch = MagicMock()
        torch.cuda.OutOfMemoryError = MemoryError
        sf = MagicMock()
        sf.write.side_effect = lambda dest, *args, **kw: dest.write_bytes(b"wav")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict("sys.modules", {"torch": torch, "soundfile": sf}),
            patch.object(neural, "gpu_index", 0, create=True),
        ):
            jobs = [
                ("Сегодня было тихо.", Path(tmp) / "0.wav", "Ryan"),
                ("На улице темнело.", Path(tmp) / "1.wav", "Vivian"),
            ]
            call = MagicMock()
            good = np.ones(100)
            call.side_effect = [([good, np.ones(65000)], 100), ([good], 100)]
            stats = neural.synthesize_pair(jobs, "stable", generate=call)
            self.assertEqual(
                call.call_args_list[0].kwargs["speaker"], ["Ryan", "Vivian"]
            )
            self.assertEqual(call.call_args_list[1].kwargs["text"], jobs[1][0])
            self.assertEqual(stats["audio"], 2)
            call.side_effect = [MemoryError(), ([good], 100), ([good], 100)]
            stats = neural.synthesize_pair(jobs, "stable", generate=call)
            self.assertEqual(stats["errors"], [None, None])
            torch.cuda.empty_cache.assert_called_once()

    def test_wall_rtf(self):
        batch = dict(book="book", units={0: 10, 1: 20, 2: 40})
        with (
            patch.object(runtime, "run", {}),
            patch.object(runtime, "batches", {"k": batch}),
            patch.object(
                runtime, "progress", {"k": {0: "done", 1: "queued", 2: "cancelled"}}
            ),
            patch.object(runtime.time, "monotonic", side_effect=[100, 110, 112]),
            tempfile.TemporaryDirectory() as tmp,
        ):
            path = Path(tmp) / "take.wav"
            with wave.open(str(path), "wb") as w:
                w.setparams((1, 2, 100, 0, "NONE", "NONE"))
                w.writeframes(bytes(1000))
            runtime.begin_run()
            runtime.completed("k", 0, [path, path])
            stats = runtime.metrics()
            self.assertEqual(stats["totalRtf"], 1)
            self.assertEqual(stats["forecasts"], [dict(book="book", seconds=18)])

    def test_profiles(self):
        self.assertEqual(api.options({})["engine"], "sdpa-b2")
        with self.assertRaises(ValueError):
            api.options({"profile": "wrong"})
        with patch.object(neural, "model", create=True) as model:
            generate = model.generate_custom_voice
            generate.return_value = ([np.ones(100)], 100)
            for name in neural.PROFILES:
                neural.render_qwen("Город ещё спал.", "Ryan", profile=name)
            self.assertEqual(
                len({c.kwargs["temperature"] for c in generate.call_args_list}), 3
            )
            self.assertEqual(
                len({c.kwargs["instruct"] for c in generate.call_args_list}), 3
            )

    def test_mixed_takes(self):
        for profile in neural.PROFILES:
            plan = synthesis.take_plan(profile, 5, True)
            self.assertEqual(plan[0]["profile"], profile)
            self.assertEqual(len({p["profile"] for p in plan[:3]}), 3)
            self.assertEqual(len({p["temperature"] for p in plan}), 5)
            self.assertEqual(synthesis.take_plan(profile, 3, False), [plan[0]] * 3)
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
            patch.object(settings, "WINDOWS", False),
            patch.object(synthesis.runtime, "acquire"),
            patch.object(synthesis.runtime, "release"),
            patch.object(synthesis, "gpu_synthesis") as gpu,
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            current = projects.open_chapter(args)
            gpu.side_effect = lambda pool, text, target, voice, **params: (
                target.write_bytes(b"wav")
            )
            api.dispatch(
                "generate",
                dict(current, index=0, takes=5, mixed=True, profile="stable"),
            )
            row = projects.open_chapter(args)["rows"][0]
            plan = synthesis.take_plan("stable", 5, True)
            self.assertEqual([call.kwargs for call in gpu.call_args_list], plan)
            self.assertEqual([row["takeInfo"][name] for name in row["takes"]], plan)

    def test_choose_after_reopen(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
            patch.object(settings, "WINDOWS", True),
            patch.object(synthesis, "render") as render,
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            current = projects.open_chapter(args)
            folder = Path(root) / current["id"]
            original = projects.recording(folder, 0, current["rows"][0])
            original.write_bytes(b"old")
            render.side_effect = lambda text, path, *args: path.write_bytes(
                bytes([render.call_count])
            )
            api.dispatch("generate", dict(current, index=0, takes=3))
            state = projects.open_chapter(args)
            names = state["rows"][0]["takes"]
            self.assertEqual(len(names), 3)
            self.assertEqual(original.read_bytes(), b"old")
            with self.assertRaises(ValueError):
                api.dispatch("choose-take", dict(state, index=0, take="../state.json"))
            updated = api.dispatch("choose-take", dict(state, index=0, take=names[1]))
            self.assertEqual(original.read_bytes(), bytes([2]))
            self.assertFalse(updated["rows"][0]["takes"])
            self.assertFalse(any((folder / name).exists() for name in names))
            with self.assertRaises(ValueError):
                api.dispatch("choose-take", dict(state, index=0, take=names[0]))
