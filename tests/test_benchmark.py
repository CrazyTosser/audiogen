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
        config = dict(
            texts=["Утро", "Текст <теста> с ударе́нием."],
            seed=42,
            repeat=2,
            speaker="Ryan",
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                "sys.modules",
                {"torch": torch, "soundfile": sf, "faster_qwen3_tts": faster},
            ),
            patch.object(neural, "initialize"),
            patch.object(neural, "model", baseline, create=True),
            patch.dict("os.environ"),
            patch.object(benchmark, "version", return_value="test"),
        ):
            folder = Path(tmp)
            benchmark.save(folder / "input.json", config)
            engines = ["sdpa", "faster"]
            for engine in engines:
                benchmark.worker(folder, engine)
                rows = json.loads(
                    (folder / f"{engine}.json").read_text(encoding="utf8")
                )["rows"]
                self.assertEqual([r["seed"] for r in rows], [43, 44, 45, 46])
            self.assertEqual(sf.write.call_count, 8)
            self.assertEqual(fast.generate_custom_voice.call_count, 5)
            for original, candidate in zip(
                baseline.generate_custom_voice.call_args_list,
                fast.generate_custom_voice.call_args_list,
            ):
                self.assertEqual(
                    candidate.kwargs,
                    {
                        k: v
                        for k, v in original.kwargs.items()
                        if not k.startswith("subtalker_")
                    },
                )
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
            for name, size in {**benchmark.MODES, **benchmark.FLASH}.items():
                benchmark.worker(folder, name)
                data = json.loads((folder / f"{name}.json").read_text(encoding="utf8"))
                self.assertEqual(len(data["rows"]), 17)
                self.assertEqual(data["batches"][0]["count"], size)
                self.assertEqual(data["batches"][-1]["count"], 1)
                self.assertAlmostEqual(
                    data["synthesis_s"], sum(b["seconds"] for b in data["batches"])
                )
            benchmark.leaderboard(folder, config, benchmark.MODES, {"sdpa-b16": "OOM"})
            self.assertIn("OOM", (folder / "index.html").read_text(encoding="utf8"))
            self.assertEqual(len(list(folder.glob("ab-*.html"))), 5)

    def test_book(self):
        texts, chapters = benchmark.book_input(Path("demo.fb2"), 2)
        self.assertEqual(len(texts), sum(c["count"] for c in chapters))
        self.assertEqual(chapters[1]["first"], chapters[0]["count"] + 1)
        with self.assertRaises(ValueError):
            benchmark.book_input(Path("demo.fb2"), 3)

    def test_parallel(self):
        import copy

        base = dict(engine="faster-2gpu-x2", gpu="3060", peak_mib=4000, batches=[])
        parts = [
            dict(
                base,
                started=10,
                finished=12 + i,
                rows=[dict(index=j, audio=1) for j in range(i + 1, 18, 4)],
            )
            for i in range(4)
        ]
        report = benchmark.combine(copy.deepcopy(parts), 17)
        self.assertEqual(report["seconds"], 5)
        self.assertEqual(report["rtf"], 5 / 17)
        self.assertEqual([r["index"] for r in report["rows"]], list(range(1, 18)))
        with self.assertRaises(ValueError):
            benchmark.combine(parts, 18)

    def test_resources(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            benchmark.save(folder / "test.json", dict(started=1, finished=3))
            samples = [
                dict(time=i, cpu_pct=i, ram_mib=100, gpu={"0": {"watts": i}, "1": {}})
                for i in range(5)
            ]
            (folder / "test-resources.jsonl").write_text(
                "\n".join(map(json.dumps, samples))
            )
            benchmark.resources(folder, "test")
            stats = json.loads((folder / "test.json").read_text())["resources"]
            self.assertEqual(stats["samples"], 3)
            self.assertEqual(stats["gpu"]["0"]["watts"], {"avg": 2, "peak": 3})
