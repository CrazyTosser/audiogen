import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

import neural
from studio_app import api, projects, settings, synthesis
from studio_app.gpu import FrameBatch


class Takes(unittest.TestCase):
    def test_refill(self):
        sizes = []

        def predict(inputs_embeds):
            sizes.append(len(inputs_embeds))
            return SimpleNamespace(sequences=inputs_embeds + 1)

        frames = FrameBatch(predict, lambda rows, dim: np.concatenate(rows, axis=dim), wait=2)
        frames.active = 2

        def stream(values):
            return [frames(inputs_embeds=np.array([[n]])).sequences.item() for n in values]

        with ThreadPoolExecutor(2) as pool:
            long = pool.submit(stream, [10, 11, 12])
            self.assertEqual(pool.submit(stream, [1]).result(), [2])
            self.assertEqual(pool.submit(stream, [5, 6]).result(), [6, 7])
            self.assertEqual(long.result(), [11, 12, 13])
        self.assertEqual(sizes, [2, 2, 2])

    def test_profiles(self):
        self.assertEqual(api.options({})["engine"], "sdpa-b2")
        with self.assertRaises(ValueError):
            api.options({"profile": "wrong"})
        with patch.object(neural, "model", create=True) as model:
            generate = model.generate_custom_voice
            generate.return_value = ([np.ones(100)], 100)
            for name in neural.PROFILES:
                neural.render_qwen("Город ещё спал.", "Ryan", profile=name)
            self.assertEqual(len({c.kwargs["temperature"] for c in generate.call_args_list}), 3)
            self.assertEqual(len({c.kwargs["instruct"] for c in generate.call_args_list}), 3)

    def test_mixed_takes(self):
        for profile in neural.PROFILES:
            plan = synthesis.take_plan(profile, 5, True)
            self.assertEqual(plan[0]["profile"], profile)
            self.assertEqual(len({p["profile"] for p in plan[:3]}), 3)
            self.assertEqual(len({p["temperature"] for p in plan}), 5)
            self.assertEqual(synthesis.take_plan(profile, 3, False), [plan[0]] * 3)
        with tempfile.TemporaryDirectory() as root, patch.object(settings, "OUT", Path(root)), \
                patch.object(settings, "WINDOWS", False), patch.object(synthesis.runtime, "acquire"), \
                patch.object(synthesis.runtime, "release"), patch.object(synthesis, "gpu_synthesis") as gpu:
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            current = projects.open_chapter(args)
            gpu.side_effect = lambda pool, text, target, voice, **params: target.write_bytes(b"wav")
            api.dispatch("generate", dict(current, index=0, takes=5, mixed=True, profile="stable"))
            row = projects.open_chapter(args)["rows"][0]
            plan = synthesis.take_plan("stable", 5, True)
            self.assertEqual([call.kwargs for call in gpu.call_args_list], plan)
            self.assertEqual([row["takeInfo"][name] for name in row["takes"]], plan)

    def test_choose_after_reopen(self):
        with tempfile.TemporaryDirectory() as root, patch.object(settings, "OUT", Path(root)), \
                patch.object(settings, "WINDOWS", True), patch.object(synthesis, "render") as render:
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            current = projects.open_chapter(args)
            folder = Path(root) / current["id"]
            original = projects.recording(folder, 0, current["rows"][0])
            original.write_bytes(b"old")
            render.side_effect = lambda text, path, *args: path.write_bytes(bytes([render.call_count]))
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
