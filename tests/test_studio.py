import tempfile
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import neural
from studio_app import (
    api,
    journal,
    lexicon,
    library,
    projects,
    runtime,
    settings,
    store,
    synthesis,
)
from studio_app.server import Handler
from tests.direct_speech_cases import CASES
from tests.test_queue_resume import QueueCase, wav


@contextmanager
def chapter_pools(workers):
    # Drain synthesis before shutting down the pool it submits assemblies to.
    with (
        ThreadPoolExecutor(1) as assembly,
        patch.object(runtime, "assembly", assembly),
        ThreadPoolExecutor(workers) as background,
        patch.object(runtime, "background", background),
    ):
        yield


class ChapterBuild(QueueCase):
    def setUp(self):
        super().setUp()
        self.render = self.enterContext(
            patch.object(
                synthesis, "render", side_effect=lambda text, path, *args: wav(path)
            )
        )
        self.join = self.enterContext(patch.object(neural, "join", wraps=neural.join))

    def test_only_missing_fragments(self):
        state = projects.load(self.folder)
        texts = ["Один.", "Два.", "Три.", "Четыре.", "Пять."]
        gaps = [100, 200, 300, 400, 0]
        rows = [dict(text=t, gap=g) for t, g in zip(texts, gaps)]
        projects.save(self.folder, dict(state, rows=rows))
        paths = [projects.recording(self.folder, i, row) for i, row in enumerate(rows)]
        for i in (0, 2, 4):
            wav(paths[i], size=2400)
        for continuous in (False, True):
            with self.subTest(continuous=continuous):
                current = projects.view(self.folder, projects.load(self.folder))
                for i in (1, 3):
                    paths[i].unlink(missing_ok=True)
                self.render.reset_mock()
                self.join.reset_mock()
                result = api.dispatch("generate", dict(current, continuous=continuous))
                self.assertTrue(result["compiled"])
                self.assertCountEqual(
                    [call.args[0] for call in self.render.call_args_list],
                    [["Два."], ["Четыре."]],
                )
                self.join.assert_called_once_with(
                    paths, self.folder / "assembly.wav", gaps
                )
                for i in (0, 2, 4):
                    with wave.open(str(paths[i])) as audio:
                        self.assertEqual(audio.getnframes(), 1200)

    def test_gap_then_text_edit(self):
        self.record_chapter()
        self.state["rows"][0]["gap"] = 317
        current = api.dispatch("generate", api.dispatch("save", self.state))
        self.render.assert_not_called()
        self.assertEqual(self.join.call_args.args[2], [317, 0])
        current["rows"][1]["text"] = "Новый текст."
        result = api.dispatch("generate", api.dispatch("save", current))
        self.assertTrue(result["compiled"])
        self.render.assert_called_once()
        self.assertEqual(self.render.call_args.args[0], ["Новый текст."])

    def test_unselected_takes_with_missing_fragment(self):
        current = api.dispatch("generate", dict(self.state, index=0, takes=2))
        takes = current["rows"][0]["takes"]
        self.assertEqual(len(takes), 2)
        self.render.reset_mock()
        current = api.dispatch("generate", current)
        self.render.assert_called_once()
        current = api.dispatch("generate", current)
        self.render.assert_called_once()
        self.join.assert_not_called()
        self.assertFalse(current["active"])
        self.assertEqual(current["rows"][0]["takes"], takes)
        with chapter_pools(1):
            selected = api.dispatch(
                "choose-take", dict(current, index=0, take=takes[0])
            )
            self.assertEqual(selected["assembly"], "queued")
        self.join.assert_called_once()
        self.assertTrue((self.folder / "chapter.wav").exists())

    def test_restart_after_takes_commit_before_queue_checkpoint(self):
        state = dict(projects.load(self.folder), _takes=2)
        manifest = journal.target(self.folder, state, 0, 2)
        store.put(manifest, ["old-1.wav", "old-2.wav"])
        journal.append(self.folder, state, [[0]], False, None)
        self.assertEqual(len(journal.read(self.folder, state)["jobs"]), 1)
        store.put(manifest, ["new-1.wav", "new-2.wav"])
        self.assertEqual(journal.read(self.folder, state)["jobs"], [])

    def test_compare_inputs_for_both_manifest_formats_and_choose(self):
        self.record_chapter()
        state = projects.load(self.folder)
        path = projects.recording(self.folder, 0, state["rows"][0])
        manifest = path.with_suffix(".takes.json")
        takes = [f"0-{i:020x}.wav" for i in (1, 2)]
        for i, name in enumerate(takes):
            wav(self.folder / name, size=2400 + 100 * i)
        info = {name: dict(profile="stable", temperature=0.3) for name in takes}
        for data in (takes, info):
            store.put(manifest, data)
            files = [path, *(self.folder / t for t in takes)]
            before = [sha256(f.read_bytes()).digest() for f in files]
            queue = runtime.snapshot()
            current = projects.view(self.folder, projects.load(self.folder))
            self.assertEqual(before, [sha256(f.read_bytes()).digest() for f in files])
            self.assertEqual(queue, runtime.snapshot())
            self.assertEqual(store.get(manifest), data)
            self.assertEqual(projects.load(self.folder), state)
            self.assertFalse(manifest.exists())
            self.assertFalse((self.folder / "state.json").exists())
            row = current["rows"][0]
            self.assertEqual(row["audio"], path.name)
            self.assertEqual(row["takes"], takes)
            self.assertEqual(row["takeInfo"], info if data is info else {})
            self.assertEqual(current["version"], state["version"])
        chosen = (self.folder / takes[1]).read_bytes()
        with chapter_pools(1):
            api.dispatch("choose-take", dict(current, index=0, take=takes[1]))
        self.assertEqual(path.read_bytes(), chosen)
        self.assertFalse(store.exists(manifest))
        self.assertFalse(any((self.folder / name).exists() for name in takes))
        self.join.assert_called_once()
        self.render.assert_not_called()


class VoiceProjects(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(settings, "OUT", root / "studio"))
        self.enterContext(patch.object(settings, "ROOT", root))
        self.enterContext(patch.object(settings, "WINDOWS", False))
        self.enterContext(patch.object(settings, "VOICES", []))
        self.enterContext(patch.object(settings, "VOICE_LABELS", {}))
        self.enterContext(patch.object(runtime, "paused", False))
        self.book = root / "books" / "voices.fb2"
        self.book.parent.mkdir()
        self.book.write_text(
            "<FictionBook><body><section><p>Один.</p><p>Два.</p><p>Три.</p>"
            "</section></body></FictionBook>",
            encoding="utf8",
        )
        self.args = dict(book=self.book.name, chapter=1, voice="Ryan")

    def test_api_voice_ids(self):
        settings.load_voices()
        voices = "Ryan Vivian Aiden Serena Uncle_Fu Dylan Eric Ono_Anna Sohee".split()
        self.assertEqual(api.dispatch("library", {})["voices"], voices)
        for i, voice in enumerate(voices):
            with self.subTest(voice=voice):
                args = dict(self.args, voice=voice)
                state = api.dispatch("open", args)
                self.assertEqual(state["voice"], voice)
                override = voices[i - 1]
                state["rows"][0]["speaker"] = override
                api.dispatch("save", state)
                restored = api.dispatch("open", args)
                self.assertEqual(restored["rows"][0]["speaker"], override)
        state = api.dispatch("open", self.args)
        for bad in ("Ryan (М)", "Unknown", "Irina"):
            with self.subTest(bad=bad):
                for action in ("open", "chapters", "enqueue-book"):
                    with self.assertRaisesRegex(ValueError, "голос"):
                        api.dispatch(action, dict(self.args, voice=bad, chapters=[1]))
                state["rows"][0]["speaker"] = bad
                with self.assertRaisesRegex(ValueError, "голос"):
                    api.dispatch("save", state)
        self.assertEqual(api.dispatch("open", self.args)["rows"][0]["speaker"], "Sohee")
        with patch.object(settings, "WINDOWS", True):
            settings.load_voices()
            library = api.dispatch("library", {})
            self.assertEqual(library["voices"], ["Irina", "Pavel"])
            self.assertEqual(
                library["voiceLabels"], {"Irina": "Irina (Ж)", "Pavel": "Pavel (М)"}
            )
            with self.assertRaisesRegex(ValueError, "голос"):
                api.dispatch("open", self.args)

    def test_queue_and_synthesis_use_voice_ids_after_reset(self):
        settings.load_voices()
        state = api.dispatch("open", self.args)
        folder = settings.OUT / state["id"]
        state["rows"][1]["speaker"] = "Ono_Anna"
        state = api.dispatch("save", state)
        queued = []

        def render(pool, text, target, voice, **options):
            queued.append(runtime.snapshot()[folder.name])
            wav(target)

        with (
            patch.object(runtime, "acquire"),
            patch.object(runtime, "release"),
            patch.object(synthesis, "gpu_synthesis", side_effect=render) as synth,
        ):
            state = api.dispatch("generate", dict(state, engine="faster"))
            self.assertTrue(state["compiled"])
            self.assertCountEqual(
                [(c.args[1], c.args[3]) for c in synth.call_args_list],
                [("Один.", "Ryan"), ("Два.", "Ono_Anna"), ("Три.", "Ryan")],
            )
            for job in queued:
                self.assertEqual(job["voice"], "Ryan")
                self.assertEqual(job["speakers"], {0: "Ryan", 1: "Ono_Anna", 2: "Ryan"})
            saved = projects.load(folder)
            self.assertEqual(saved["voice"], "Ryan")
            self.assertEqual(saved["rows"][1]["speaker"], "Ono_Anna")
            state["rows"][1]["speaker"] = ""
            state = api.dispatch("save", state)
            synth.reset_mock()
            result = api.dispatch("generate", dict(state, engine="faster"))
            self.assertTrue(result["compiled"])
            synth.assert_called_once()
            self.assertEqual(synth.call_args.args[3], "Ryan")
            self.assertEqual(queued[-1]["speakers"], {1: "Ryan"})
            self.assertEqual(projects.load(folder)["rows"][1]["speaker"], "")

    def test_migrated_project_reuses_edited_audio(self):
        import json

        digest = sha256(self.book.read_bytes())
        digest.update(repr(("Ryan", 1, {})).encode())
        digest.update(b"\0" + self.book.name.encode())
        folder = settings.OUT / digest.hexdigest()[:24]
        folder.mkdir(parents=True)
        rows = [dict(text="Ручная правка.", gap=0)]
        state = dict(self.args, rows=rows, checkpoint=rows, version=7)
        (folder / "state.json").write_text(json.dumps(state), encoding="utf8")
        path = projects.recording(folder, 0, rows[0])
        wav(path)
        original = path.stat().st_mtime_ns, path.read_bytes()
        settings.load_voices()
        with (
            patch.object(projects, "normalized_rows", side_effect=AssertionError),
            patch.object(runtime, "acquire", side_effect=AssertionError),
        ):
            current = api.dispatch("open", self.args)
            self.assertEqual(current["id"], folder.name)
            self.assertEqual(projects.load(folder), state)
            self.assertEqual(current["rows"][0]["audio"], path.name)
            self.assertTrue(api.dispatch("generate", current)["compiled"])
        self.assertTrue((folder / "chapter.wav").is_file())
        self.assertEqual((path.stat().st_mtime_ns, path.read_bytes()), original)


class Editor(unittest.TestCase):
    def test_ui_assets(self):
        import threading
        from http.client import HTTPConnection

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:

                def get(path, status=200):
                    client = HTTPConnection(*server.server_address, timeout=5)
                    try:
                        client.request("GET", path)
                        with client.getresponse() as response:
                            self.assertEqual(response.status, status, path)
                            return (
                                response.headers.get_content_type(),
                                response.read().decode(),
                            )
                    finally:
                        client.close()

                mime, page = get("/")
                self.assertEqual(mime, "text/html")
                self.assertIn('type="module" src="/static/main.js"', page)
                self.assertIn('href="/static/studio.css"', page)
                self.assertEqual(get("/static/studio.css")[0], "text/css")
                for module in (
                    "main",
                    "core",
                    "library",
                    "editor",
                    "playback",
                    "comparison",
                    "intonation",
                    "intonation-worker",
                    "queue",
                    "vue",
                ):
                    mime, source = get(f"/static/{module}.js")
                    self.assertEqual(mime, "text/javascript")
                    self.assertTrue(source.strip())
                self.assertNotIn("<template", page)
                for component in (
                    "App",
                    "LibraryPanel",
                    "BatchDialog",
                    "RenormalizationDialog",
                    "VoiceDialog",
                    "VoiceDesignDialog",
                    "QueuePanel",
                    "LexiconPanel",
                    "ChapterEditor",
                    "FragmentRow",
                    "EditorControls",
                ):
                    mime, source = get(f"/static/components/{component}.js")
                    self.assertEqual(mime, "text/javascript")
                    self.assertIn("template:", source)
                    self.assertNotIn("template: '#", source)
                    stylesheet = f"/static/components/{component}.css"
                    self.assertIn(f'href="{stylesheet}"', page)
                    mime, styles = get(stylesheet)
                    self.assertEqual(mime, "text/css")
                    self.assertTrue(styles.strip())
                import base64
                import hashlib

                mime, fallback = get("/static/vue-3.5.13.global.prod.js")
                self.assertEqual(mime, "text/javascript")
                digest = base64.b64encode(
                    hashlib.sha384(fallback.encode()).digest()
                ).decode()
                _, loader = get("/static/vue.js")
                self.assertIn("sha384-" + digest, loader)
                self.assertIn(
                    "https://cdn.jsdelivr.net/npm/vue@3.5.13/dist/vue.global.prod.js",
                    loader,
                )
                for path in ("/static/../studio.py", "/static/missing.js", "/static/"):
                    get(path, 404)
            finally:
                server.shutdown()
                thread.join()

    def test_identical_books_and_legacy_project(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
        ):
            digest = sha256(b"same")
            args = (settings.VOICES[0], 1, {})
            legacy = sha256(b"same" + repr(args).encode()).hexdigest()[:24]
            folder = Path(root) / legacy
            folder.mkdir()
            projects.save(
                folder,
                dict(
                    book="a.fb2",
                    chapter=1,
                    voice=args[0],
                    version=3,
                    rows=[dict(text="Edited", gap=0)],
                ),
            )

            def project(name):
                return projects.chapter_state(
                    Path(name), *args, digest, lambda: [dict(text="New", gap=0)]
                )

            self.assertEqual(project("a.fb2")["id"], legacy)
            second = project("b.fb2")
            self.assertEqual(second["book"], "b.fb2")
            self.assertNotEqual(second["id"], legacy)
            self.assertNotEqual(second["id"], project("c.fb2")["id"])

    def test_edit(self):
        def fake(folder, voice, i, row):
            with wave.open(str(projects.recording(folder, i, row)), "wb") as out:
                out.setparams((1, 2, 24000, 0, "NONE", ""))
                out.writeframes(bytes([1, 0]))

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
            patch.object(synthesis, "generate", side_effect=fake) as gen,
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            data = projects.open_chapter(args)
            data = api.dispatch("generate", data)
            self.assertEqual(gen.call_count, 2)
            sibling = data["rows"][1]["audio"]
            data["rows"][0].update(text="Ра́ннее утро", gap=500)
            data = api.dispatch("save", data)
            self.assertEqual(data["rows"][0]["text"], "Ра́ннее утро")
            self.assertIsNone(data["rows"][0]["audio"])
            self.assertFalse(data["compiled"])
            self.assertEqual(data["rows"][1]["audio"], sibling)
            data = api.dispatch("generate", dict(data, index=0))
            self.assertEqual(gen.call_count, 3)
            self.assertEqual(projects.open_chapter(args), data)
            data["rows"][0]["gap"] = 250
            data = api.dispatch("generate", api.dispatch("save", data))
            self.assertEqual(gen.call_count, 3)
            with wave.open(str(Path(root) / data["id"] / "chapter.wav")) as wav:
                self.assertEqual(wav.getnframes(), 6002)

    def test_queue(self):
        from threading import Barrier, Event

        active = Barrier(3, timeout=5)
        release = Event()

        def render(lines, path, voice, rate):
            if lines[0] != "Третий":
                active.wait()
                release.wait(5)
            with wave.open(str(path), "wb") as out:
                out.setparams((1, 2, 24000, 0, "NONE", ""))
                out.writeframes(bytes([1, 0]))

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
            patch.object(settings, "WINDOWS", True),
            patch.object(synthesis, "render", render),
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            data = projects.open_chapter(args)
            folder = Path(root) / data["id"]
            old = projects.load(folder)
            old["auto"] = True
            old["rows"][0]["text"] = "У́тро"
            old["rows"].append(dict(text="Третий", gap=0))
            projects.save(folder, old)
            (folder / "chapter.wav").touch()
            data = projects.open_chapter(args)
            self.assertEqual(data["rows"][0]["text"], "Утро")
            self.assertFalse(data["compiled"])
            with ThreadPoolExecutor(1) as pool:
                job = pool.submit(api.dispatch, "generate", data)
                try:
                    active.wait()
                    self.assertEqual(
                        runtime.snapshot()[data["id"]]["jobs"],
                        {0: "running", 1: "running", 2: "queued"},
                    )
                finally:
                    release.set()
                self.assertTrue(job.result()["compiled"])
            self.assertNotIn(data["id"], runtime.snapshot())

    def test_import(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "ROOT", Path(root)),
            patch.object(settings, "OUT", Path(root) / "output"),
        ):
            events = []
            raw = Path("demo.fb2").read_bytes()
            result = library.import_book("Книга.FB2", raw, events.append)
            self.assertEqual(result["titles"], ["Утро", "Письмо"])
            self.assertEqual(events[-1]["done"], 4)
            self.assertEqual(events[-1]["total"], 4)
            self.assertEqual(events[-1]["chapter"], 2)
            with patch.object(library, "speech_rows", side_effect=AssertionError):
                data = projects.open_chapter(
                    dict(book="Книга.fb2", chapter=2, voice=settings.VOICES[0])
                )
                self.assertEqual(data["rows"][0]["text"], "Письмо")
            for name, body in [
                ("../bad.fb2", raw),
                ("bad.fb2", b"<bad>"),
                ("Книга.fb2", raw + b" "),
            ]:
                with self.assertRaises(ValueError):
                    library.import_book(name, body, events.append)
            self.assertEqual(library.books()["Книга.fb2"].read_bytes(), raw)
            self.assertNotIn("bad.fb2", library.books())

    def test_http_upload(self):
        import json
        import threading
        from urllib.parse import quote
        from http.client import HTTPConnection

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "ROOT", Path(root)),
            patch.object(settings, "OUT", Path(root) / "output"),
        ):
            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                thread = threading.Thread(target=server.handle_request, daemon=True)
                thread.start()
                client = HTTPConnection(*server.server_address, timeout=10)
                try:
                    client.request(
                        "POST",
                        "/upload",
                        Path("demo.fb2").read_bytes(),
                        {
                            "Content-Type": "application/octet-stream",
                            "X-Book-Name": quote("Пример.fb2"),
                        },
                    )
                    response = client.getresponse()
                    self.assertEqual(response.status, 200)
                    events = [json.loads(line) for line in response]
                    self.assertEqual(events[0]["stage"], "Проверка FB2")
                    self.assertEqual(events[-2]["done"], events[-2]["total"])
                    self.assertEqual(events[-1]["result"]["name"], "Пример.fb2")
                finally:
                    client.close()
                    thread.join(2)

    def test_edit_other_chapter_while_running(self):
        from threading import Event

        started, release = Event(), Event()

        def fake(folder, voice, i, row):
            started.set()
            if not release.wait(5):
                raise TimeoutError("Generation blocked")
            with wave.open(str(projects.recording(folder, i, row)), "wb") as out:
                out.setparams((1, 2, 24000, 0, "NONE", ""))
                out.writeframes(bytes([1, 0]))

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
            patch.object(synthesis, "generate", side_effect=fake),
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            with chapter_pools(2):
                first = projects.open_chapter(args)
                try:
                    pending = api.dispatch("enqueue", first)
                    self.assertTrue(started.wait(2))
                    self.assertTrue(pending["active"])
                    with self.assertRaises(ValueError):
                        api.dispatch("save", pending)
                    second = projects.open_chapter(dict(args, chapter=2))
                    second["rows"][0]["text"] = "Новое письмо"
                    edited = api.dispatch("save", second)
                    self.assertTrue(api.dispatch("enqueue", edited)["active"])
                    self.assertTrue(projects.open_chapter(args)["active"])
                finally:
                    release.set()
            finished = projects.open_chapter(args)
            self.assertFalse(finished["active"])
            self.assertTrue(finished["compiled"])
            other = projects.open_chapter(dict(args, chapter=2))
            self.assertEqual(other["rows"][0]["text"], "Новое письмо")
            self.assertTrue(other["compiled"])

    def test_merge_and_keep_audio(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            data = projects.open_chapter(args)
            folder = Path(root) / data["id"]
            original = projects.load(folder)
            original["rows"] = [
                dict(text=t, gap=i * 100)
                for i, t in enumerate(["Утро", "Город спал.", "Светало.", "Конец."])
            ]
            original["rows"][-1]["gap"] = 0
            projects.save(folder, original)
            sibling = projects.recording(folder, 3, original["rows"][3])
            sibling.touch()
            data = projects.open_chapter(args)
            for invalid in [[0, 2], [1], [-1, 0]]:
                with self.assertRaises(ValueError):
                    api.dispatch("save", dict(data, merge=invalid))
            data["rows"][1]["text"] = "Я" * 240
            with self.assertRaises(ValueError):
                api.dispatch("save", dict(data, merge=[0, 1]))
            data["rows"][1]["text"] = "Город ещё спал."
            result = api.dispatch("save", dict(data, merge=[0, 1, 2]))
            self.assertEqual(len(result["rows"]), 2)
            self.assertEqual(
                result["rows"][0]["text"], "Утро. Город ещё спал. Светало."
            )
            self.assertEqual(result["rows"][0]["gap"], 200)
            self.assertIsNone(result["rows"][0]["audio"])
            self.assertEqual(
                api.dispatch("save", result)["rows"][1]["audio"], sibling.name
            )

    def test_websocket_queue(self):
        import json
        import threading
        from websockets.sync.client import connect

        release = threading.Event()
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
            patch.object(
                synthesis, "generate", side_effect=lambda *args: release.wait(5)
            ),
        ):
            with (
                ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
                chapter_pools(2),
            ):
                threading.Thread(target=server.serve_forever, daemon=True).start()
                host = "127.0.0.1:" + str(server.server_port)
                url = "ws://" + host + "/progress"
                try:
                    with connect(
                        url, origin="http://" + host, proxy=None, close_timeout=1
                    ) as client:
                        self.assertEqual(json.loads(client.recv(2)), {})
                        for n in (1, 2):
                            result = projects.open_chapter(
                                dict(
                                    book="demo.fb2", voice=settings.VOICES[0], chapter=n
                                )
                            )
                            api.dispatch("enqueue", result)
                            queue = json.loads(client.recv(2))
                            self.assertEqual(len(queue), n)
                            self.assertEqual(queue[result["id"]]["chapter"], n)
                        with connect(url, proxy=None, close_timeout=1) as second:
                            self.assertEqual(json.loads(second.recv(2)), queue)
                        release.set()
                        while json.loads(client.recv(3)):
                            pass
                finally:
                    release.set()
                    server.shutdown()

    def test_two_independent_fragments_same_chapter(self):
        from threading import Event

        started = [Event(), Event()]
        release = Event()

        def fake(folder, voice, i, row):
            started[i].set()
            if not release.wait(5):
                raise TimeoutError("Second fragment did not start")
            with wave.open(str(projects.recording(folder, i, row)), "wb") as out:
                out.setparams((1, 2, 24000, 0, "NONE", ""))
                out.writeframes(bytes([i + 1, 0]))

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
            patch.object(synthesis, "generate", side_effect=fake),
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            with (
                patch.object(neural, "join", wraps=neural.join) as join,
                chapter_pools(2),
            ):
                try:
                    first = api.dispatch(
                        "enqueue", dict(projects.open_chapter(args), index=0)
                    )
                    self.assertTrue(started[0].wait(2))
                    with self.assertRaises(ValueError):
                        api.dispatch("enqueue", dict(first, index=0))
                    first["rows"][1]["text"] = "Новый текст."
                    edited = api.dispatch("save", first)
                    second = api.dispatch("enqueue", dict(edited, index=1))
                    self.assertTrue(started[1].wait(2))
                    self.assertEqual(set(second["jobs"]), {0, 1})
                    self.assertFalse(join.called)
                finally:
                    release.set()
            join.assert_called_once()
            result = projects.open_chapter(args)
            self.assertTrue(result["compiled"])
            self.assertFalse(result["active"])
            self.assertEqual(result["rows"][1]["text"], "Новый текст.")
            self.assertTrue(all(row["audio"] for row in result["rows"]))

    def test_voice_switch_and_restart(self):
        import json
        import subprocess
        import sys

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            other = dict(args, voice=settings.VOICES[1])
            source = projects.open_chapter(args)
            source["rows"][0].update(text="Раннее утро", gap=335)
            source = api.dispatch("save", dict(source, checkpoint=True))
            target = projects.open_chapter(other)

            def switch(state, mode):
                return api.dispatch(
                    "switch",
                    dict(
                        state,
                        mode=mode,
                        allowLoss=True,
                        sourceVoice=source["voice"],
                        sourceVersion=source["version"],
                    ),
                )

            copied = switch(target, "keep")
            self.assertEqual(copied["rows"], source["rows"])
            self.assertNotEqual(copied["id"], source["id"])
            merged = api.dispatch("save", dict(copied, merge=[0, 1]))
            saved = api.dispatch("checkpoint", merged)
            reset = switch(saved, "reset")
            self.assertEqual(reset["rows"], target["rows"])
            self.assertEqual(projects.open_chapter(args)["rows"][0]["gap"], 335)
            script = """import json,sys
from pathlib import Path
from studio_app import settings, projects, api
settings.OUT=Path(sys.argv[1])
state=projects.open_chapter(json.loads(sys.argv[2]))
print(json.dumps(api.dispatch('restore',state)))"""
            restored = json.loads(
                subprocess.check_output(
                    [sys.executable, "-B", "-c", script, root, json.dumps(other)]
                )
            )
            self.assertEqual(restored["rows"], merged["rows"])
            self.assertEqual(len(restored["rows"]), 1)
            self.assertTrue(restored["saved"])
            with self.assertRaises(ValueError):
                switch(saved, "reset")

    def test_cancel_queued_and_chapter(self):
        from threading import Barrier, Event

        for whole in (False, True):
            barrier, release = Barrier(3, timeout=5), Event()

            def fake(lines, path, voice, rate):
                barrier.wait()
                release.wait(5)
                with wave.open(str(path), "wb") as out:
                    out.setparams((1, 2, 24000, 0, "NONE", ""))
                    out.writeframes(bytes([1, 0]))

            with (
                tempfile.TemporaryDirectory() as root,
                patch.object(settings, "OUT", Path(root)),
                patch.object(settings, "WINDOWS", True),
                patch.object(synthesis, "render", side_effect=fake) as render,
            ):
                args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
                data = projects.open_chapter(args)
                folder = Path(root) / data["id"]
                state = projects.load(folder)
                state["rows"].append(dict(text="Третий", gap=0))
                projects.save(folder, state)
                with chapter_pools(2):
                    active = api.dispatch("enqueue", data)
                    try:
                        barrier.wait()
                        with self.assertRaises(ValueError):
                            api.dispatch("cancel", data)
                        api.dispatch(
                            "cancel", active if whole else dict(active, index=2)
                        )
                        jobs = runtime.snapshot()[data["id"]]["jobs"]
                        self.assertEqual(jobs[2], "cancelled")
                        self.assertEqual(jobs[0], "cancelled" if whole else "running")
                    finally:
                        release.set()
                finished = projects.open_chapter(args)
                self.assertEqual(render.call_count, 2)
                self.assertFalse(finished["compiled"])
                self.assertFalse(finished["active"])
                self.assertEqual(
                    sum(bool(r["audio"]) for r in finished["rows"]), 0 if whole else 2
                )

    def test_cancel_preserves_previous_take(self):
        from threading import Event

        started, release = Event(), Event()

        def fake(lines, path, voice, rate):
            started.set()
            release.wait(5)
            path.write_bytes(b"discard")

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
            patch.object(settings, "WINDOWS", True),
            patch.object(synthesis, "render", fake),
        ):
            data = projects.open_chapter(
                dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            )
            folder = Path(root) / data["id"]
            original = projects.recording(folder, 0, data["rows"][0])
            original.write_bytes(b"original")
            (folder / "chapter.wav").write_bytes(b"compiled")
            with chapter_pools(2):
                active = api.dispatch("enqueue", dict(data, index=0))
                try:
                    self.assertTrue(started.wait(2))
                    api.dispatch("cancel", dict(active, index=0))
                finally:
                    release.set()
            self.assertEqual(original.read_bytes(), b"original")
            self.assertEqual((folder / "chapter.wav").read_bytes(), b"compiled")
            self.assertFalse(list(folder.glob(".job-*")))

    def test_zip_import(self):
        import io
        import zipfile

        raw = Path("demo.fb2").read_bytes()

        def archive(*names):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for name in names:
                    z.writestr(name, raw)
            return buf.getvalue()

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "ROOT", Path(root)),
            patch.object(settings, "OUT", Path(root) / "output"),
        ):
            events = []
            packed = archive("папка/роман.FB2", "cover.jpg")
            result = library.import_book("Книга.FB2.ZIP", packed, events.append)
            self.assertEqual(result["titles"], ["Утро", "Письмо"])
            self.assertEqual(events[0]["stage"], "Распаковка FB2.ZIP")
            self.assertEqual(library.books()["Книга.fb2"].read_bytes(), raw)
            self.assertEqual(len(list((Path(root) / "books").iterdir())), 1)
            for invalid in [
                b"bad zip",
                archive("cover.jpg"),
                archive("a.fb2", "b.fb2"),
            ]:
                with self.assertRaises(ValueError):
                    library.import_book("bad.fb2.zip", invalid, events.append)
            with self.assertRaises(ValueError):
                library.import_book("Книга.fb2.zip", packed, events.append)
            with (
                patch.object(library, "MAX_BOOK", len(raw) - 1),
                self.assertRaises(ValueError),
            ):
                library.unpack_fb2(packed)

    @patch.object(settings, "WINDOWS", True)
    def test_batch_selection_and_resume(self):
        from threading import Event

        release = Event()
        rendered = []

        def fake(folder, voice, i, row):
            if not release.wait(5):
                raise TimeoutError("Batch blocked")
            rendered.append(row["text"])
            with wave.open(str(projects.recording(folder, i, row)), "wb") as out:
                out.setparams((1, 2, 24000, 0, "NONE", ""))
                out.writeframes(bytes([1, 0]))

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "ROOT", Path(root)),
            patch.object(settings, "OUT", Path(root) / "output"),
            patch.object(synthesis, "generate", fake),
        ):
            library = Path(root) / "books"
            library.mkdir()
            (library / "test.fb2").write_text(
                "<FictionBook><body>"
                + "".join(
                    f"<section><p>{t}</p><p>Текст.</p></section>"
                    for t in ["Утро", "День", "Вечер"]
                )
                + "</body></FictionBook>",
                encoding="utf8",
            )
            args = dict(book="test.fb2", voice=settings.VOICES[0])
            first = projects.open_chapter(dict(args, chapter=1))
            first["rows"][0]["text"] = "Рассвет."
            first = api.dispatch("save", first)
            release.set()
            api.dispatch("generate", dict(first, index=1))
            rendered.clear()
            release.clear()
            with chapter_pools(2):
                try:
                    for invalid in [[], [0], [1, 4], [True]]:
                        with self.assertRaises(ValueError):
                            api.dispatch("enqueue-book", dict(args, chapters=invalid))
                    selected = api.dispatch(
                        "enqueue-book", dict(args, chapters=[3, 1, 3])
                    )
                    self.assertEqual(selected["queued"], [1, 3])
                    self.assertEqual(set(runtime.snapshot()[first["id"]]["jobs"]), {0})
                    whole = api.dispatch("enqueue-book", dict(args, chapters="all"))
                    self.assertEqual(whole["active"], [1, 3])
                    self.assertEqual(whole["queued"], [2])
                finally:
                    release.set()
            self.assertEqual(len(rendered), 5)
            self.assertIn("Рассвет.", rendered)
            self.assertEqual(
                api.dispatch("enqueue-book", dict(args, chapters="all"))["ready"],
                [1, 2, 3],
            )

    def test_fragment_voice_and_cleanup(self):
        calls = []

        def fake(lines, path, voice, rate):
            calls.append(voice)
            with wave.open(str(path), "wb") as out:
                out.setparams((1, 2, 24000, 0, "NONE", ""))
                out.writeframes(bytes([len(calls), 0]))

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
            patch.object(settings, "WINDOWS", True),
            patch.object(synthesis, "render", fake),
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            data = api.dispatch("generate", projects.open_chapter(args))
            folder = Path(root) / data["id"]
            original, other = [folder / r["audio"] for r in data["rows"]]
            neighbor = other.read_bytes()
            data["rows"][0]["speaker"] = settings.VOICES[1]
            data = api.dispatch("save", dict(data, checkpoint=True))
            self.assertIsNone(data["rows"][0]["audio"])
            self.assertTrue(original.exists())
            data = api.dispatch("generate", data)
            self.assertEqual(calls[-1], settings.VOICES[1])
            self.assertFalse(original.exists())
            self.assertEqual(other.read_bytes(), neighbor)
            new = folder / data["rows"][0]["audio"]
            previous = new.read_bytes()
            data = api.dispatch("generate", dict(data, index=0))
            self.assertNotEqual(new.read_bytes(), previous)
            self.assertEqual(len(list(folder.glob("0-*.wav"))), 1)
            unrelated = folder / "unrelated.wav"
            unrelated.touch()
            clean = api.dispatch("clear-audio", data)
            self.assertTrue(unrelated.exists())
            self.assertTrue(clean["saved"])
            self.assertFalse(clean["compiled"])
            self.assertFalse(any(row["audio"] for row in clean["rows"]))
            self.assertEqual(
                projects.open_chapter(args)["rows"][0]["speaker"], settings.VOICES[1]
            )

    def test_mp3_download(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
        ):
            data = projects.open_chapter(
                dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            )
            source = Path(root) / data["id"] / "chapter.wav"
            with wave.open(str(source), "wb") as wav:
                wav.setparams((1, 2, 24000, 0, "NONE", ""))
                wav.writeframes(bytes(48000))
            folder = source.parent
            state = projects.load(folder)
            for chapter, name in (
                (1, "gl-001.mp3"),
                (12, "gl-012.mp3"),
                (100, "gl-100.mp3"),
                (1000, "gl-1000.mp3"),
            ):
                with self.subTest(chapter=chapter):
                    projects.save(folder, dict(state, chapter=chapter))
                    self.check_download(source, name)

    def check_download(self, source, name):
        import threading
        import subprocess
        from http.client import HTTPConnection
        from imageio_ffmpeg import get_ffmpeg_exe

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            threading.Thread(target=server.handle_request, daemon=True).start()
            client = HTTPConnection(*server.server_address, timeout=15)
            try:
                client.request("GET", "/" + source.parent.name + "/chapter.mp3?v=1")
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Content-Type"), "audio/mpeg")
                self.assertEqual(
                    response.getheader("Content-Disposition"),
                    f"attachment; filename={name}; filename*=UTF-8''{name}",
                )
                content = response.read()
            finally:
                client.close()
        self.assertTrue(content.startswith(b"ID3"))
        decoded = subprocess.check_output(
            [
                get_ffmpeg_exe(),
                "-loglevel",
                "error",
                "-f",
                "mp3",
                "-i",
                "pipe:0",
                "-f",
                "s16le",
                "pipe:1",
            ],
            input=content,
        )
        self.assertAlmostEqual(len(decoded) / 48000, 1, delta=0.06)
        self.assertTrue(source.exists())

    def test_book_accent_panel(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            data = projects.open_chapter(args)
            data["rows"][0]["gap"] = 321
            data = api.dispatch("save", dict(data, checkpoint=True))
            folder = Path(root) / data["id"]
            for i, row in enumerate(data["rows"]):
                projects.recording(folder, i, row).touch()
            original = projects.open_chapter(args)
            with self.assertRaises(ValueError):
                api.dispatch("accent", dict(original, word="слово"))
            updated = api.dispatch("accent", dict(original, word="у́тро"))
            self.assertEqual(updated["id"], original["id"])
            self.assertEqual(updated["rows"][0]["text"], "Утро")
            self.assertEqual(updated["rows"][0]["spoken"], "У́тро")
            self.assertEqual(updated["rows"][0]["gap"], 321)
            self.assertIsNone(updated["rows"][0]["audio"])
            self.assertEqual(updated["rows"][1]["audio"], original["rows"][1]["audio"])
            second = projects.open_chapter(dict(args, voice=settings.VOICES[1]))
            self.assertEqual(second["rows"][0]["spoken"], "У́тро")
            edited = api.dispatch("accent", dict(updated, old="у́тро", word="утро́"))
            self.assertEqual(edited["rows"][0]["spoken"], "Утро́")
            edited["rows"][0]["text"] = "У́тро"
            manual = api.dispatch("save", edited)
            self.assertNotIn("spoken", manual["rows"][0])
            cleared = api.dispatch("accent", dict(manual, old="утро́", word=""))
            self.assertFalse(cleared["accents"])
            self.assertTrue(cleared["saved"])

    def test_dictionary_scopes_and_pronunciation(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "ROOT", Path(root)),
            patch.object(settings, "OUT", Path(root) / "output"),
        ):
            books = Path(root) / "books"
            books.mkdir()
            for name in ("А", "Б"):
                (books / f"{name}.fb2").write_text(
                    f"<FictionBook><body><p>Солнце и замок.</p><p>{name}</p></body></FictionBook>",
                    encoding="utf8",
                )

            def read(name):
                return projects.open_chapter(
                    dict(book=name + ".fb2", chapter=1, voice=settings.VOICES[0])
                )

            a = read("А")
            self.assertEqual(a["rows"][0]["spoken"], "Со́нце и замок.")
            a = api.dispatch("accent", dict(a, scope="global", word="за́мок"))
            self.assertEqual(read("Б")["rows"][0]["spoken"], "Со́нце и за́мок.")
            a = api.dispatch("accent", dict(a, scope="book", word="замо́к"))
            a = api.dispatch(
                "accent",
                dict(
                    a,
                    scope="book",
                    section="pronunciation",
                    source="солнце",
                    word="со́нцэ",
                ),
            )
            self.assertEqual(a["rows"][0]["text"], "Солнце и замок.")
            self.assertEqual(a["rows"][0]["spoken"], "Со́нцэ и замо́к.")
            self.assertEqual(read("Б")["rows"][0]["spoken"], "Со́нце и за́мок.")
            a = api.dispatch(
                "accent",
                dict(a, section="pronunciation", oldKey="солнце", old="со́нцэ", word=""),
            )
            self.assertEqual(a["rows"][0]["spoken"], "Со́нце и замо́к.")
            a = api.dispatch("accent", dict(a, word="со́лнце"))
            self.assertEqual(a["rows"][0]["spoken"], "Со́лнце и замо́к.")
            b = api.dispatch(
                "accent",
                dict(
                    read("Б"),
                    scope="global",
                    section="pronunciation",
                    oldKey="солнце",
                    old="со́нце",
                    word="",
                ),
            )
            self.assertEqual(b["rows"][0]["spoken"], "Солнце и за́мок.")
            self.assertEqual(read("А")["rows"][0]["spoken"], "Со́лнце и замо́к.")

    def test_legacy_dictionary(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
        ):
            path = lexicon.accent_file("demo.fb2")
            path.parent.mkdir()
            path.write_text('{"утро":"у́тро"}', encoding="utf8")
            data = projects.open_chapter(
                dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            )
            self.assertEqual(data["rows"][0]["spoken"], "У́тро")
            data = api.dispatch(
                "accent",
                dict(data, section="pronunciation", source="город", word="го́рат"),
            )
            self.assertEqual(data["lexicons"]["book"]["stress"], {"утро": "у́тро"})
            self.assertEqual(data["rows"][0]["spoken"], "У́тро")

    def test_continuous_take(self):
        def fake(lines, path, voice, rate):
            with wave.open(str(path), "wb") as out:
                out.setparams((1, 2, 24000, 0, "NONE", ""))
                out.writeframes(
                    b"\x00\x10" * 12000 + bytes(12000) + b"\x00\x20" * 12000
                )

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
            patch.object(settings, "WINDOWS", True),
            patch.object(synthesis, "render", side_effect=fake) as render,
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            data = projects.open_chapter(args)
            data["rows"][1]["text"] = "Вечер."
            data = api.dispatch("save", data)
            data = api.dispatch("generate", dict(data, group=[0, 1]))
            self.assertEqual(render.call_count, 1)
            self.assertEqual(render.call_args.args[0], ["Утро.\nВечер."])
            self.assertTrue(data["compiled"])
            folder = Path(root) / data["id"]
            parts = [folder / row["audio"] for row in data["rows"]]
            self.assertEqual(len(parts), 2)
            before = [p.read_bytes() for p in parts]
            with wave.open(str(folder / "chapter.wav")) as audio:
                self.assertEqual(audio.getnframes(), 24000 + 2 * 960 + 20400)
            with patch.object(
                neural, "split_take", side_effect=ValueError("ambiguous")
            ):
                with self.assertRaisesRegex(ValueError, "ambiguous"):
                    api.dispatch("generate", dict(data, group=[0, 1]))
                self.assertEqual([p.read_bytes() for p in parts], before)
                data = projects.open_chapter(args)
                self.assertTrue(data["compiled"])
                data = api.dispatch("clear-audio", data)
                render.reset_mock()
                data = api.dispatch("generate", dict(data, continuous=True))
                self.assertEqual(render.call_count, 3)
                self.assertTrue(data["compiled"])
            data["rows"][1]["speaker"] = settings.VOICES[1]
            data = api.dispatch("save", data)
            self.assertEqual(synthesis.take_groups(data, [0, 1]), [[0], [1]])
            with self.assertRaises(ValueError):
                api.dispatch("enqueue", dict(data, group=[0, 1]))

    def test_continuous_cancel(self):
        from threading import Event

        start, release = Event(), Event()

        def fake(*args):
            start.set()
            release.wait(5)

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(settings, "OUT", Path(root)),
            patch.object(settings, "WINDOWS", True),
            patch.object(synthesis, "render", fake),
        ):
            args = dict(book="demo.fb2", voice=settings.VOICES[0], chapter=1)
            data = projects.open_chapter(args)
            with chapter_pools(1):
                try:
                    pending = api.dispatch("enqueue", dict(data, group=[0, 1]))
                    self.assertTrue(start.wait(3))
                    api.dispatch("cancel", dict(pending, index=1))
                    self.assertEqual(
                        runtime.snapshot()[data["id"]]["jobs"],
                        {0: "cancelled", 1: "cancelled"},
                    )
                finally:
                    release.set()
            self.assertFalse(projects.open_chapter(args)["active"])

    def test_worker_metrics(self):
        from unittest.mock import Mock

        pool = Mock()
        pool.submit.return_value.result.return_value = dict(
            gpu=1, pid=47, audio=10, elapsed=20, peak=3800, rtf=2
        )
        with patch.object(runtime, "worker_stats", {}):
            synthesis.gpu_synthesis(pool, "Тест", Path("test.wav"), "Ryan")
            stats = api.dispatch("runtime", {})["workers"]
            self.assertEqual(len(stats), 1)
            self.assertEqual((stats[0]["gpu"], stats[0]["rtf"]), (1, 2))


class SceneBooks(unittest.TestCase):
    raw = (
        "<FictionBook><body><section><p>⁂</p></section>"
        "<section><title>***</title><p>До.</p><p>* * *</p><p>После.</p></section>"
        "<section><p>───</p></section><section><p>Конец.</p></section>"
        "</body></FictionBook>"
    ).encode()

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(settings, "ROOT", root))
        self.enterContext(patch.object(settings, "OUT", root / "studio"))
        self.enterContext(patch.object(settings, "WINDOWS", True))
        self.args = dict(book="scenes.fb2", voice=settings.VOICES[0])

    def test_only_ornaments(self):
        raw = "<FictionBook><body><p>***</p><p>⁂</p></body></FictionBook>".encode()
        with self.assertRaisesRegex(ValueError, "В книге нет текста для озвучки"):
            library.import_book(self.args["book"], raw, lambda event: None)
        self.assertNotIn(self.args["book"], library.books())
        self.assertFalse(store.documents(library.prepared(raw, {}), "*.json"))

    def test_title_after_silent_chunks(self):
        pattern = "*" * 239 + " " + "-" * 239
        text = "Слово " * 15
        raw = (
            f"<FictionBook><body><section><p>{pattern}</p></section>"
            f"<section><p>{pattern}</p><p>{text}</p></section></body></FictionBook>"
        ).encode()
        imported = library.import_book(self.args["book"], raw, lambda event: None)
        self.assertEqual(imported["titles"], ["Разделитель сцен", text[:70]])
        self.assertEqual(
            api.dispatch("chapters", self.args),
            dict(titles=imported["titles"], disabled=[1]),
        )

    def test_saved_project_takes_priority(self):
        library.import_book(self.args["book"], self.raw, lambda event: None)
        book = library.books()[self.args["book"]]
        voice = self.args["voice"]
        key = projects.project_key(book, voice, 1, {}, sha256(self.raw))
        folder = settings.OUT / key
        folder.mkdir()
        rows = [dict(text="***", gap=123), dict(text="Правка.", gap=0)]
        state = dict(
            book=book.name,
            chapter=1,
            voice=voice,
            rows=rows,
            checkpoint=rows,
            version=3,
        )
        projects.save(folder, state)
        path = projects.recording(folder, 0, rows[0])
        wav(path)
        wav(folder / "chapter.wav")
        wav(folder / "take.wav")
        store.put(path.with_suffix(".takes.json"), ["take.wav"])
        self.assertEqual(api.dispatch("chapters", self.args)["disabled"], [3])
        other = dict(self.args, voice=settings.VOICES[1])
        self.assertEqual(api.dispatch("chapters", other)["disabled"], [1, 3])
        opened = api.dispatch("open", dict(self.args, chapter=1))
        self.assertEqual(opened["rows"][0]["takes"], ["take.wav"])
        self.assertEqual(opened["rows"][0]["audio"], path.name)
        report = api.dispatch("enqueue-book", dict(self.args, chapters=[1, 3]))
        self.assertEqual(report["ready"], [1])
        self.assertEqual(report["skipped"], [3])
        self.assertEqual(projects.load(folder), state)

    def test_prepared_and_uncached(self):
        events = []
        imported = library.import_book(self.args["book"], self.raw, events.append)
        self.assertEqual(events[-1]["done"], events[-1]["total"])
        self.assertEqual(events[-1]["total"], 7)
        titles = ["Разделитель сцен", "До.", "Разделитель сцен", "Конец."]
        self.assertEqual(imported["titles"], titles)
        self.assertEqual(
            api.dispatch("chapters", self.args), dict(titles=titles, disabled=[1, 3])
        )
        expected = [
            dict(text="До.", gap=850, scene_after=True),
            dict(text="После.", gap=0),
        ]
        cache = library.prepared(self.raw, {})
        prepared = store.documents(cache, "*.json")
        for n, rows in [(1, []), (2, expected), (3, [])]:
            self.assertEqual(prepared[cache / f"{n}.json"], rows)
        for cached in (True, False):
            for batch in (True, False):
                with (
                    self.subTest(cached=cached, batch=batch),
                    patch.object(
                        settings, "OUT", settings.ROOT / f"out-{cached}-{batch}"
                    ),
                ):
                    if cached:
                        for path, rows in prepared.items():
                            store.put(library.prepared(self.raw, {}) / path.name, rows)
                    with self.assertRaisesRegex(
                        ValueError, "В главе нет текста для озвучки"
                    ):
                        api.dispatch("open", dict(self.args, chapter=1))
                    self.assertFalse(list(store.paths(settings.OUT, "*/state.json")))
                    with (
                        patch.object(
                            synthesis,
                            "render",
                            side_effect=lambda text, path, *args: wav(path),
                        ) as render,
                        chapter_pools(2),
                    ):
                        if batch:
                            result = api.dispatch(
                                "enqueue-book",
                                dict(self.args, chapters="all", continuous=True),
                            )
                            self.assertEqual(result["skipped"], [1, 3])
                            self.assertEqual(result["queued"], [2, 4])
                            self.assertFalse(result["failed"])
                        else:
                            current = api.dispatch("open", dict(self.args, chapter=2))
                            api.dispatch("generate", dict(current, continuous=True))
                    current = api.dispatch("open", dict(self.args, chapter=2))
                    self.assertTrue(current["compiled"])
                    folder = settings.OUT / current["id"]
                    self.assertEqual(projects.load(folder)["rows"], expected)
                    self.assertEqual(len(list(folder.glob("*.wav"))), 3)
                    self.assertEqual(
                        len(list(store.paths(settings.OUT, "*/state.json"))), 2 if batch else 1
                    )
                    self.assertCountEqual(
                        [c.args[0] for c in render.call_args_list],
                        [["До."], ["После."]] + ([["Конец."]] if batch else []),
                    )


class DirectSpeechBooks(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(settings, "ROOT", root))
        self.enterContext(patch.object(settings, "OUT", root / "studio"))
        self.enterContext(patch.object(settings, "WINDOWS", True))
        self.args = dict(book="dialogue.fb2", voice=settings.VOICES[0])
        sections = "".join(f"<section><p>{line}</p></section>" for line, _ in CASES)
        self.raw = f"<FictionBook><body>{sections}</body></FictionBook>".encode()
        self.events = []
        self.imported = library.import_book(
            self.args["book"], self.raw, self.events.append
        )
        self.book = library.books()[self.args["book"]]

    def test_import_and_open(self):
        self.assertEqual(self.imported["titles"], [line[:70] for line, _ in CASES])
        for key in ("done", "total", "chapter"):
            self.assertEqual(self.events[-1][key], len(CASES))
        cache = library.prepared(self.raw, {})
        prepared = store.documents(cache, "*.json")
        for n, (line, texts) in enumerate(CASES, 1):
            with self.subTest(chapter=n):
                rows = prepared[cache / f"{n}.json"]
                self.assertEqual([r["text"] for r in rows], texts)
                self.assertEqual(
                    [(r["text"], r["gap"]) for r in rows],
                    list(neural.fragments([line], {})),
                )
                with patch.object(library, "speech_rows", side_effect=AssertionError):
                    opened = api.dispatch("open", dict(self.args, chapter=n))
                self.assertEqual(projects.load(settings.OUT / opened["id"])["rows"], rows)

        for batch in (False, True):
            with (
                self.subTest(batch=batch),
                patch.object(settings, "OUT", settings.ROOT / f"uncached-{batch}"),
            ):
                if batch:
                    with patch.object(api, "dispatch") as enqueue:
                        report = api.enqueue_book(dict(self.args, chapters="all"))
                    self.assertEqual(report["queued"], list(range(1, len(CASES) + 1)))
                    self.assertEqual(enqueue.call_count, len(CASES))
                for n in range(1, len(CASES) + 1):
                    expected = prepared[cache / f"{n}.json"]
                    self.assertEqual(
                        library.normalized_rows(self.book, self.raw, {}, n), expected
                    )
                    if not batch:
                        api.dispatch("open", dict(self.args, chapter=n))
                    key = projects.project_key(
                        self.book, self.args["voice"], n, {}, sha256(self.raw)
                    )
                    self.assertEqual(projects.load(settings.OUT / key)["rows"], expected)

    def test_saved_dialogue_and_voice_switch(self):
        args = dict(self.args, chapter=1)
        key = projects.project_key(self.book, args["voice"], 1, {}, sha256(self.raw))
        folder = settings.OUT / key
        folder.mkdir(parents=True)
        rows = [dict(text=CASES[0][0].replace("Британию", "Англию"), gap=335)]
        state = dict(args, rows=rows, checkpoint=rows, version=7)
        projects.save(folder, state)
        path = projects.recording(folder, 0, rows[0])
        wav(path)
        selected = path.read_bytes()
        take = "0-00000000000000000001.wav"
        wav(folder / take, size=2400)
        store.put(path.with_suffix(".takes.json"), [take])
        with patch.object(projects, "normalized_rows", side_effect=AssertionError):
            source = api.dispatch("open", args)
        self.assertEqual(projects.load(folder), state)
        self.assertEqual(len(source["rows"]), 1)
        row = source["rows"][0]
        self.assertEqual((row["text"], row["gap"]), (rows[0]["text"], 335))
        self.assertEqual(row["audio"], path.name)
        self.assertEqual(row["takes"], [take])
        self.assertEqual(path.read_bytes(), selected)

        target = api.dispatch("open", dict(args, voice=settings.VOICES[1]))
        origin = dict(sourceVoice=source["voice"], sourceVersion=source["version"])
        copied = api.dispatch("switch", dict(target, mode="keep", **origin))
        self.assertEqual(projects.load(settings.OUT / copied["id"])["rows"], rows)
        reset = api.dispatch("switch", dict(copied, mode="reset", **origin))
        self.assertEqual([r["text"] for r in reset["rows"]], CASES[0][1])
        self.assertEqual([r["gap"] for r in reset["rows"]], [100, 220, 0])
        self.assertEqual(projects.load(folder), state)
        self.assertEqual(path.read_bytes(), selected)
