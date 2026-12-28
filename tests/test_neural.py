import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import neural
from tests.direct_speech_cases import CASES


class Pipeline(unittest.TestCase):
    def test_model_downloads_use_independent_revisions(self):
        hub = MagicMock()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(neural, "WEIGHTS", Path(tmp) / "qwen"),
            patch.dict("sys.modules", {"huggingface_hub": hub}),
        ):
            for kind, name in (
                ("custom", "qwen"),
                ("design", "qwen-design"),
                ("base", "qwen-base"),
            ):
                root = Path(tmp) / name
                (root / "speech_tokenizer").mkdir(parents=True)
                for file in (
                    "config.json",
                    "generation_config.json",
                    "speech_tokenizer/config.json",
                    "model.safetensors",
                    "speech_tokenizer/model.safetensors",
                ):
                    (root / file).write_bytes(b"test")
                hub.model_info.return_value.sha = kind
                neural.download_model(kind)
                hub.snapshot_download.assert_called_with(
                    neural.MODELS[kind], revision=kind, local_dir=root
                )
                neural.check_weights(kind)
                self.assertEqual(neural.model_revision(kind), kind)
            hub.snapshot_download.side_effect = OSError("Прервано")
            with self.assertRaises(OSError):
                neural.download_model("design")
            with self.assertRaisesRegex(FileNotFoundError, "--model design"):
                neural.check_weights("design")
            neural.check_weights("base")
            self.assertEqual(neural.model_revision("custom"), "custom")

    def test_design_and_clone_use_distinct_prompts(self):
        import numpy as np

        sf = MagicMock()
        sf.write.side_effect = lambda dest, *args, **kw: dest.write_bytes(b"audio")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict("sys.modules", {"torch": MagicMock(), "soundfile": sf}),
            patch.object(neural, "gpu_index", 0, create=True),
            patch.object(neural, "model", create=True) as model,
        ):
            reference = Path(tmp) / "reference.wav"
            target = Path(tmp) / "result.wav"
            text = "После дождя на тропинке остались следы."
            description = "Низкий, тёплый, спокойный голос."
            design = model.generate_voice_design
            clone = model.generate_voice_clone
            design.return_value = clone.return_value = ([np.ones(180)], 100)
            neural.synthesize_design(text, reference, description)
            params = design.call_args.kwargs
            self.assertEqual(params["language"], "Russian")
            self.assertEqual(params["instruct"], description)
            self.assertEqual(params["text"], text)
            self.assertNotIn("speaker", params)
            self.assertTrue(reference.is_file())
            for _ in range(2):
                neural.synthesize_clone(
                    "Вскоре мы увидели реку.", target, reference, text, "stable", 0.4
                )
            self.assertEqual(clone.call_count, 2)
            self.assertEqual(*clone.call_args_list)
            params = clone.call_args.kwargs
            self.assertEqual(params["ref_audio"], str(reference))
            self.assertEqual(params["ref_text"], text)
            self.assertEqual(params["temperature"], 0.4)
            self.assertIn("max_new_tokens", params)
            self.assertNotIn("speaker", params)
            self.assertNotIn("instruct", params)
            model.generate_custom_voice.assert_not_called()
            self.assertTrue(target.is_file())

    def test_local_weights(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(neural, "WEIGHTS", Path(tmp) / "qwen"),
        ):
            with self.assertRaisesRegex(FileNotFoundError, "AUDIOGEN_MODELS_DIR"):
                neural.check_weights()
            tokenizer = neural.WEIGHTS / "speech_tokenizer"
            tokenizer.mkdir(parents=True)
            for name in (
                "config.json",
                "generation_config.json",
                "speech_tokenizer/config.json",
                "model.safetensors",
            ):
                (neural.WEIGHTS / name).write_bytes(b"test")
            with self.assertRaisesRegex(FileNotFoundError, "speech_tokenizer"):
                neural.check_weights()
            (tokenizer / "model.safetensors").write_bytes(b"test")
            neural.check_weights()

    def test_guard_retries_before_writing(self):
        import numpy as np

        sf = MagicMock()
        text = "Город ещё спал."
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict("sys.modules", {"torch": MagicMock(), "soundfile": sf}),
            patch.object(neural, "gpu_index", 0, create=True),
            patch.object(neural, "model", create=True) as model,
        ):
            path = Path(folder) / "take.wav"
            path.write_bytes(b"old")
            generate = model.generate_custom_voice
            long = ([np.ones(65000)], 100)
            generate.return_value = long
            with self.assertRaisesRegex(ValueError, "3 попыток"):
                neural.synthesize(text, path, "Ryan")
            self.assertEqual(generate.call_count, 3)
            sf.write.assert_not_called()
            self.assertEqual(path.read_bytes(), b"old")
            generate.reset_mock()
            generate.side_effect = [long, ([np.ones(180)], 100)]
            sf.write.side_effect = lambda dest, *args, **kw: dest.write_bytes(b"valid")
            neural.synthesize(text, path, "Ryan")
            self.assertEqual(generate.call_count, 2)
            self.assertEqual(path.read_bytes(), b"valid")
            self.assertEqual(generate.call_args_list[0], generate.call_args_list[1])
            self.assertLess(
                generate.call_args.kwargs["max_new_tokens"],
                neural.speech_limits(text * 10, 50)[1],
            )

    def test_guard_rejects_stretched_short_takes(self):
        import numpy as np

        with patch.object(neural, "model", create=True) as model:
            model.generate_custom_voice.return_value = ([np.ones(300)], 100)
            with self.assertRaises(ValueError):
                neural.render_qwen("Утро", "Ryan", guard=True)
            self.assertEqual(model.generate_custom_voice.call_count, 3)

    def test_book_rules_import_and_preview(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            db = root / "studio"
            source = root / "book.json"
            source.write_text('{"слово": "замена"}', encoding="utf-8-sig")
            rules = {"слово": "замена"}
            self.assertEqual(neural.dictionary(source, root=db, readonly=True), rules)
            self.assertFalse(db.exists())
            self.assertEqual(neural.dictionary(source, root=db), rules)
            self.assertTrue(source.is_file())
            source.write_text('{"слово": ""}', encoding="utf8")
            with self.assertRaises(ValueError):
                neural.dictionary(source, root=db)
            source.unlink()
            self.assertEqual(neural.dictionary(source, root=db, readonly=True), rules)
            self.assertEqual(neural.dictionary(source, root=db), rules)

    def test_resume_and_order(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "revision.txt").write_text("test")
            book = root / "test.fb2"
            book.write_text(
                "<FictionBook><body><p>" + "abcd. " * 60 + "</p></body></FictionBook>"
            )
            with (
                patch.object(neural, "WEIGHTS", root),
                patch.object(neural, "ProcessPoolExecutor", side_effect=RuntimeError),
            ):
                with self.assertRaises(RuntimeError):
                    neural.run(book, "Ryan", root)
                cache = next(root.glob("*/parts"))
                for i in [1, 0]:
                    with wave.open(str(cache / f"1-{i}.wav"), "wb") as w:
                        w.setparams((1, 2, 24000, 0, "NONE", ""))
                        w.writeframes(bytes([i, 0]))
                neural.run(book, "Ryan", root)
                neural.run(book, "Ryan", root)
                with wave.open(str(cache.parent / "0001.wav")) as w:
                    self.assertEqual(w.getnframes(), 5282)
                    self.assertEqual(
                        w.readframes(5282), bytes(5281 * 2) + bytes([1, 0])
                    )
                neural.run(book, "Ryan", root, pauses={"sentence": 0})
                with wave.open(str(cache.parent / "0001.wav")) as w:
                    self.assertEqual(w.getnframes(), 2)
                    self.assertEqual(w.readframes(2), bytes([0, 0, 1, 0]))

                read = Path.read_bytes

                def changed(path):
                    return read(path) + (
                        b"# changed" if path.name == "neural.py" else b""
                    )

                with (
                    patch.object(Path, "read_bytes", changed),
                    self.assertRaises(RuntimeError),
                ):
                    neural.run(book, "Ryan", root)
                self.assertEqual(len(list(root.glob("*/parts"))), 2)

    def test_resume_after_empty_first_chapter(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "revision.txt").write_text("test")
            book = root / "test.fb2"
            book.touch()
            with (
                patch.object(neural, "WEIGHTS", root),
                patch.object(neural, "chapters", return_value=[[], ["Hello"]]),
                patch.object(
                    neural, "fragments", lambda lines, *_: [(x, 0) for x in lines]
                ),
                patch.object(neural, "ProcessPoolExecutor", side_effect=RuntimeError),
            ):
                with self.assertRaises(RuntimeError):
                    neural.run(book, "Ryan", root)
                cache = next(root.glob("*/parts"))
                with wave.open(str(cache / "2-0.wav"), "wb") as w:
                    w.setparams((1, 2, 24000, 0, "NONE", ""))
                    w.writeframes(bytes(2))
                neural.run(book, "Ryan", root)
                marker = cache / "2.json"
                self.assertFalse(marker.exists())
                self.assertEqual(
                    neural.store.get(marker, root=root / "studio"), [["Hello", 0]]
                )
                with patch.object(neural, "join") as join:
                    neural.run(book, "Ryan", root)
                    join.assert_not_called()
                self.assertTrue((cache.parent / "0002.wav").exists())

    def test_normalize(self):
        from preparation import normalize

        self.assertEqual(
            normalize("№ 42, т. е. 21 км и 12%..."),
            "номер сорок два, то есть двадцать один километр и двенадцать процентов…",
        )
        self.assertEqual(
            normalize("01.02.2020 10:30 3,14 5-й"),
            "первого февраля две тысячи двадцатого года десять часов тридцать минут три целых четырнадцать сотых пятый",
        )
        self.assertEqual(normalize("2002 кг"), "две тысячи два килограмма")

    def test_retry(self):
        from concurrent.futures import ThreadPoolExecutor
        import sqlite3

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE fragments(name, status, attempts, error)")
        db.execute("INSERT INTO fragments VALUES ('a.wav','pending',0,NULL)")
        with (
            ThreadPoolExecutor(1) as pool,
            patch.object(neural, "synthesize", side_effect=[ValueError(), None]),
        ):
            neural.dispatch([("тест", Path("a.wav"), "Ryan")], [pool], db)
        self.assertEqual(
            db.execute("SELECT status, attempts, error FROM fragments").fetchone(),
            ("done", 2, None),
        )

    def test_book(self):
        from preparation import normalize, split

        for source, expected in [
            ("Глава XIV", "Глава четырнадцатая"),
            ("до 5 км", "до пяти километров"),
            ("2 книги", "две книги"),
            ("елка и все", "ёлка и все"),
            ("1,5 км", "одна целая пять десятых километра"),
            ("12 кг", "двенадцать килограммов"),
            ("31.02.2024", "31.02.2024"),
        ]:
            self.assertEqual(normalize(source), expected)
        self.assertEqual(
            list(split(["— Где он?", "— В замке."], {"замке": "за́мке"})),
            ["— Где он?", "— В за́мке."],
        )
        source = (
            "А. С. Пушкин писал, что " + "день был ясный, " * 25 + "и вышло солнце."
        )
        parts = list(split([source]))
        self.assertEqual(" ".join(parts), source)
        self.assertTrue(all(len(part) <= 240 for part in parts))
        self.assertTrue(parts[0].endswith(","))

    def test_more_forms(self):
        from preparation import normalize

        for source, expected in [
            ("5 мая 1945 года", "пятого мая тысяча девятьсот сорок пятого года"),
            ("5–7 км", "от пяти до семи километров"),
            ("В XIX веке", "В девятнадцатом веке"),
            ("10 м²", "десять квадратных метров"),
            ("2 руб.", "два рубля."),
        ]:
            self.assertEqual(normalize(source), expected)

    def test_plain(self):
        from prosody import fragments

        self.assertEqual(
            list(fragments(["У́тро. Ёлка."], {"Утро": "У́тро"})), [("У́тро. Ёлка.", 0)]
        )

    def test_pauses(self):
        from audiogen import Title
        from prosody import fragments

        lines = [Title("Утро"), "Светало.", "Снег.", "— Кто там?", "— Я."]
        self.assertEqual(
            [ms for _, ms in fragments(lines, {})], [850, 450, 280, 280, 0]
        )
        self.assertEqual(list(fragments(["лес шумел, " * 30], {}))[0][1], 100)

    def test_short_heading(self):
        import numpy as np

        rate = 24000

        def take(seconds):
            speech = np.sin(np.arange(int(rate * seconds)) * 0.05)
            return [np.pad(speech, rate)], rate

        with patch.object(neural, "model", create=True) as model:
            synth = model.generate_custom_voice
            synth.side_effect = [take(2.4), take(0.62)]
            samples, sr = neural.render_qwen("Утро", "Ryan")
            self.assertEqual(synth.call_count, 2)
            self.assertEqual(synth.call_args.kwargs["text"], "Утро.")
            self.assertTrue(0.62 <= len(samples) / sr < 0.85)
            synth.reset_mock()
            synth.side_effect = [take(1.7)]
            samples, sr = neural.render_qwen("Город ещё спал.", "Ryan")
            self.assertEqual(synth.call_count, 1)
            self.assertEqual(synth.call_args.kwargs["instruct"], neural.STYLE)
            self.assertEqual(len(samples), int(3.7 * rate))
            synth.side_effect = [take(1.8), take(1.2), take(2.1)]
            samples, sr = neural.render_qwen("Утро!", "Ryan")
            self.assertEqual(synth.call_args.kwargs["text"], "Утро!")
            self.assertTrue(1.2 <= len(samples) / sr < 1.4)

    def test_pronunciation_hints(self):
        spoken, style = neural.narration_prompt(
            "Из Кембриджа в Кэмбридж. За́мок и замо́к."
        )
        self.assertEqual(spoken, "Из Кембриджа в Кэмбридж. Замок и замок.")
        self.assertIn("Кембриджа: stress syllable 1", style)
        self.assertIn("Кэмбридж: stress syllable 1", style)
        self.assertIn("Замок: stress syllable 1", style)
        self.assertIn("замок: stress syllable 2", style)
        self.assertEqual(style.lower().count("замок"), 2)
        self.assertNotIn("кЭмбридж", style)
        self.assertEqual(neural.narration_prompt("До́м."), ("Дом.", neural.STYLE))
        spoken, style = neural.narration_prompt("Со́нце взошло.")
        self.assertEqual(spoken, "Сонце взошло.")
        self.assertEqual(style.lower().count("сонце"), 1)
        self.assertNotIn("\u0301", style)
        self.assertIn("syllable 2", neural.narration_prompt("Кэмбри́дж")[1])

    def test_consistent_style(self):
        import numpy as np

        with patch.object(neural, "model", create=True) as model:
            model.generate_custom_voice.side_effect = [
                ([np.ones(48000)], 24000),
                ([np.ones(15000)], 24000),
                ([np.ones(48000)], 24000),
            ]
            neural.render_qwen("Утро", "Ryan")
            neural.render_qwen("Начинался новый день.", "Ryan")
            calls = model.generate_custom_voice.call_args_list
            self.assertEqual(len(calls), 3)
            for call in calls:
                self.assertEqual(call.kwargs["instruct"], neural.STYLE)
                self.assertEqual(call.kwargs["temperature"], 0.65)
                self.assertTrue(call.kwargs["non_streaming_mode"])


class SceneSeparators(unittest.TestCase):
    def test_signs_and_exceptions(self):
        from preparation import content, split

        for sign in "*∗⁎＊★☆•·◆◇-–—_=─═":
            ornament = "\t\u00a0\u202f\u200b\ufeff\u00ad".join(sign * 3)
            self.assertEqual(list(split([ornament])), [])
            self.assertEqual(content(sign * 2, {}), sign * 2)
        self.assertEqual(list(split(["⁂", "⁂ ⁂", "*" * 500, "*́**"])), [])
        for text in (
            "…",
            "...",
            "—",
            "—?!",
            "*",
            "**",
            "+ + +",
            "1",
            "IV",
            "А***",
            "* Сноска",
            "2 * 3",
            "Глава ***",
            "Он ушёл. * * * Она осталась.",
            "— * —",
        ):
            self.assertEqual(content(text, {}), text)
            self.assertTrue(list(split([text])), text)
        self.assertEqual(
            list(split(["* * *"], {"* * *": "Прошло три дня.", "три": "пять"})),
            ["Прошло три дня."],
        )

    def test_boundaries(self):
        from audiogen import Title
        from prosody import fragments, rows

        calls = []
        titles = []
        lines = ["До.", "* * *", "После."]
        expected = [
            {"text": "До.", "gap": 850, "scene_after": True},
            {"text": "После.", "gap": 0},
        ]
        self.assertEqual(
            list(
                rows(lines, {}, on_line=lambda: calls.append(1), on_title=titles.append)
            ),
            expected,
        )
        self.assertEqual(len(calls), 3)
        self.assertEqual(titles, ["До."])
        self.assertEqual(
            list(rows(["⁂", "До.", Title("***"), "───", "После.", "⁂"], {})), expected
        )
        self.assertEqual(
            list(fragments(["До.", "\ufeff", "После."], {})),
            [("До.", 450), ("После.", 0)],
        )
        self.assertEqual(next(fragments(lines, {}, {"scene": 987}))[1], 987)
        self.assertEqual(
            next(fragments([Title("До."), "***", "После."], {}, {"title": 1200}))[1],
            1200,
        )
        dialogue = next(rows(["— Да.", "***", "Нет."], {}, {"scene": 0}))
        self.assertEqual(dialogue, {"text": "— Да.", "gap": 280, "scene_after": True})

    def test_chunk_boundary(self):
        from prosody import rows

        long = "А" * 239
        result = list(rows([f"{long} *** {long}"], {}))
        self.assertEqual(
            result,
            [{"text": long, "gap": 850, "scene_after": True}, {"text": long, "gap": 0}],
        )

    def test_windows_and_preview(self):
        import subprocess
        import sys
        import audiogen

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / "book.fb2"
            book.write_text(
                "<FictionBook><body><section><subtitle>⁂</subtitle></section>"
                "<section><p>До.</p><v>*<emphasis>*</emphasis>*</v><p>После.</p>"
                "</section></body></FictionBook>",
                encoding="utf8",
            )
            with (
                patch.object(audiogen, "render") as render,
                patch.object(sys, "argv", ["audiogen", str(book)]),
            ):
                audiogen.main()
                render.assert_called_once()
                self.assertEqual(render.call_args.args[0], ["До.", "После."])
                self.assertEqual(render.call_args.args[1].name, "0002.wav")
            output = subprocess.check_output(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    neural.__file__,
                    "preview",
                    str(book),
                    "--pause-scene",
                    "999",
                ],
                encoding="utf8",
            )
            self.assertEqual(
                output.splitlines(), ["[2-0] До.  [999 мс]", "[2-1] После.  [0 мс]"]
            )

    def test_read_scene_numbers(self):
        from tests.test_queue_resume import wav

        def dispatch(tasks, pools, db):
            self.assertEqual(
                [(text, path.name) for text, path, _ in tasks],
                [("До.", "2-0.wav"), ("После.", "2-1.wav"), ("Конец.", "4-0.wav")],
            )
            for _, path, _ in tasks:
                wav(path)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "revision.txt").write_text("test")
            book = root / "scenes.fb2"
            book.write_text(
                "<FictionBook><body><section><p>⁂</p></section>"
                "<section><p>До.</p><p>***</p><p>После.</p></section>"
                "<section><p>───</p></section><section><p>Конец.</p></section>"
                "</body></FictionBook>",
                encoding="utf8",
            )
            with (
                patch.object(neural, "WEIGHTS", root),
                patch.object(neural, "ProcessPoolExecutor"),
                patch.object(neural, "dispatch", dispatch),
            ):
                neural.run(book, "Ryan", root)
            self.assertEqual(sorted(p.name for p in root.glob("*/*.wav")), ["0002.wav", "0004.wav"])


class DirectSpeech(unittest.TestCase):
    def test_examples(self):
        from preparation import split

        for line, expected in CASES:
            with self.subTest(line=line):
                self.assertEqual(list(split([line])), expected)
                self.assertEqual(list(split([line], limit=1000)), expected)

    def test_transitions(self):
        from preparation import split

        for line, expected in [
            (
                "— Да, — сказал он, — да, — повторил он.",
                ["— Да,", "сказал он,", "— да,", "повторил он."],
            ),
            ("— Я... – ёжился он. - Ёлки!", ["— Я…", "ёжился он.", "- Ёлки!"]),
            ("— Дом — мой, — сказал он.", ["— Дом — мой,", "сказал он."]),
            (
                "— Кто-то прошёл 2–3 км, — сказал он.",
                ["— Кто-то прошёл от двух до трёх километров,", "сказал он."],
            ),
        ]:
            with self.subTest(line=line):
                self.assertEqual(list(split([line])), expected)

    def test_title_and_new_paragraph(self):
        from audiogen import Title
        from preparation import split

        line = "— Да, — сказал он."
        self.assertEqual(
            list(split([Title(line), line, line])),
            [line, "— Да,", "сказал он.", "— Да,", "сказал он."],
        )

    def test_dictionary_once(self):
        from preparation import split

        rules = {"Тихо": "Ти́хо", "ответил": "сказал", "сказал": "добавил"}
        self.assertEqual(
            list(split(["— Тихо, — ответил он."], rules)),
            ["— Ти́хо,", "сказал он."],
        )

    def test_short_limit(self):
        from preparation import split

        parts = [
            "— Я долго ждал тебя на берегу у старого моста,",
            "сказал он и медленно повернулся к окну,",
            "— а ты так и не пришла.",
        ]
        expected = [chunk for part in parts for chunk in split([part], limit=24)]
        actual = list(split([f"{parts[0]} — {parts[1]} {parts[2]}"], limit=24))
        self.assertEqual(actual, expected)
        self.assertEqual(" ".join(actual), " ".join(parts))
        self.assertTrue(all(0 < len(chunk) <= 24 for chunk in actual))

    def test_dash_with_first_word(self):
        from preparation import split

        self.assertEqual(
            list(split(["— Да, — сказал он."], limit=6)), ["— Да,", "сказал", "он."]
        )
        self.assertEqual(list(split(["— Да,"], limit=5)), ["— Да,"])
        self.assertEqual(list(split(["— Дом тут."], limit=5)), ["— Дом", "тут."])
        with self.assertRaisesRegex(ValueError, "4.*— Да,|— Да,.*4"):
            next(split(["— Да,"], limit=4))
        with self.assertRaises(ValueError):
            list(split(["— Да? — Правда?"], limit=8))

    def test_callbacks(self):
        from preparation import first_content
        from prosody import rows

        line, expected = CASES[0]
        progress, title = MagicMock(), MagicMock()
        result = list(rows([line], {}, on_line=progress, on_title=title))
        self.assertEqual([row["text"] for row in result], expected)
        progress.assert_called_once_with()
        title.assert_called_once_with(line)
        self.assertEqual(first_content([line], {}), line)

    def test_pauses(self):
        from prosody import rows

        line = CASES[0][0]
        for extra, pauses, gaps, scenes in [
            ([], {}, [100, 220, 0], []),
            ([], {"clause": 75, "sentence": 310}, [75, 310, 0], []),
            (["Рассвело."], {}, [100, 220, 280, 0], []),
            (["***", "Рассвело."], {}, [100, 220, 850, 0], [2]),
        ]:
            with self.subTest(extra=extra, pauses=pauses):
                result = list(rows([line, *extra], {}, pauses))
                self.assertEqual([row["gap"] for row in result], gaps)
                self.assertEqual(
                    [i for i, row in enumerate(result) if row.get("scene_after")],
                    scenes,
                )

    def test_preview(self):
        import subprocess
        import sys

        gaps = [
            [100, 220, 0], [220, 0], [100, 100, 0], [220, 100, 0],
            [100, 220, 220, 0], [0], [0], [0],
        ]
        expected = []
        sections = []
        for n, ((line, texts), pauses) in enumerate(zip(CASES, gaps, strict=True), 1):
            sections.append(f"<section><p>{line}</p></section>")
            for i, (text, ms) in enumerate(zip(texts, pauses, strict=True)):
                expected.append(f"[{n}-{i}] {text}  [{ms} мс]")
        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / "dialogue.fb2"
            book.write_text(
                "<FictionBook><body>" + "".join(sections) + "</body></FictionBook>",
                encoding="utf8",
            )
            output = subprocess.check_output(
                [sys.executable, "-X", "utf8", neural.__file__, "preview", str(book)],
                encoding="utf8",
            )
        self.assertEqual(output.splitlines(), expected)
