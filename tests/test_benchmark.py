import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from benchmarks import benchmark
import neural


class BenchmarkTest(unittest.TestCase):
    def test_weighted_rtf(self):
        result = benchmark.summary([dict(seconds=4, audio=1), dict(seconds=6, audio=4)])
        self.assertEqual(result["rtf"], 2)

    def test_paired_run(self):
        torch = MagicMock()
        torch.cuda.get_device_name.return_value = "3060"
        torch.cuda.max_memory_allocated.return_value = 1024
        sf = MagicMock()
        faster = MagicMock()
        baseline = MagicMock()
        fast = faster.FasterQwen3TTS.from_pretrained.return_value
        for model in (baseline, fast):
            model.generate_custom_voice.return_value = ([np.ones(1000)], 2000)
        config = dict(texts=["Утро", "Текст <теста> с ударе́нием."], seed=42, repeat=2, speaker="Ryan")
        with tempfile.TemporaryDirectory() as tmp, patch.dict("sys.modules", {
            "torch": torch, "soundfile": sf, "faster_qwen3_tts": faster
        }), patch.object(neural, "initialize"), patch.object(neural, "model", baseline, create=True), \
                patch.dict("os.environ"), patch.object(benchmark, "version", return_value="test"):
            folder = Path(tmp)
            benchmark.save(folder / "input.json", config)
            engines = ["sdpa", "faster"]
            for engine in engines:
                benchmark.worker(folder, engine)
                rows = json.loads((folder / f"{engine}.json").read_text(encoding="utf8"))["rows"]
                self.assertEqual([r["seed"] for r in rows], [43, 44, 45, 46])
            self.assertEqual(sf.write.call_count, 8)
            self.assertEqual(fast.generate_custom_voice.call_count, 5)
            for original, candidate in zip(baseline.generate_custom_voice.call_args_list,
                                           fast.generate_custom_voice.call_args_list):
                self.assertEqual(candidate.kwargs, {k: v for k, v in original.kwargs.items()
                                                    if not k.startswith("subtalker_")})
            benchmark.compare(folder, config, engines)
            page = (folder / "index.html").read_text(encoding="utf8")
            self.assertEqual(page.count("<audio"), 8)
            self.assertIn("&lt;теста&gt;", page)

            config.update(texts=benchmark.DEFAULT + ["Хвост пакета."], repeat=1)
            benchmark.save(folder / "input.json", config)
            def batch(**kwargs):
                texts = kwargs["text"]
                if isinstance(texts, list):
                    self.assertEqual(len(texts), len(kwargs["instruct"]))
                    return [np.ones(1000) for _ in texts], 2000
                return [np.ones(1000)], 2000

            baseline.generate_custom_voice.side_effect = batch
            for name, size in benchmark.MODES.items():
                benchmark.worker(folder, name)
                data = json.loads((folder / f"{name}.json").read_text(encoding="utf8"))
                self.assertEqual(len(data["rows"]), 17)
                self.assertEqual(data["batches"][0]["count"], size)
                self.assertEqual(data["batches"][-1]["count"], 1)
                self.assertAlmostEqual(data["seconds"], sum(b["seconds"] for b in data["batches"]))
            benchmark.leaderboard(folder, config, benchmark.MODES, {"sdpa-b16": "OOM"})
            self.assertIn("OOM", (folder / "index.html").read_text(encoding="utf8"))
            self.assertEqual(len(list(folder.glob("ab-*.html"))), 5)
