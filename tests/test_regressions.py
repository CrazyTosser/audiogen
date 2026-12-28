import http.client
import socket
import tempfile
import threading
import unittest
import wave
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import neural
from studio_app import api, projects, runtime, settings, synthesis
from studio_app.server import Handler, StudioServer


def write_wav(path, data=b"ab"):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 1000, 0, "NONE", ""))
        stream.writeframes(data)


class Regression(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        replacement = patch.object(settings, "OUT", self.root)
        replacement.start()
        self.addCleanup(replacement.stop)

    def chapter(self, n):
        return projects.chapter_state(
            Path("test.fb2"),
            settings.VOICES[0],
            n,
            {},
            sha256(b"book"),
            lambda: [dict(text=t, gap=0) for t in ("замок", "дом", "сад")],
        )

    @patch.object(settings, "WINDOWS", True)
    def test_other_tab_refreshes_cached_audio(self):
        def generate(folder, voice, i, row):
            write_wav(projects.recording(folder, i, row))

        with patch.object(synthesis, "generate", side_effect=generate) as gen:
            first = self.chapter(1)
            second = api.dispatch("generate", self.chapter(2))
            api.dispatch("accent", dict(first, word="замо́к"))
            gen.reset_mock()
            updated = api.dispatch("generate", second)
            self.assertEqual(gen.call_count, 1)
            self.assertEqual(gen.call_args.args[-1]["spoken"], "замо́к")
            self.assertNotEqual(second["rows"][0]["audio"], updated["rows"][0]["audio"])
            self.assertTrue(updated["compiled"])

    def test_retry_while_another_job_is_pending(self):
        jobs = []

        def generate(folder, voice, i, row):
            if i in failing:
                raise RuntimeError(str(i))
            write_wav(projects.recording(folder, i, row))

        failing = {0, 1}
        with (
            patch.object(
                runtime.background,
                "submit",
                side_effect=lambda *args: jobs.append(args),
            ),
            patch.object(synthesis, "generate", side_effect=generate),
        ):
            data = self.chapter(1)
            for i in range(3):
                data = api.dispatch("enqueue", dict(data, index=i))
            for fn, *args in jobs[:2]:
                with self.assertRaises(RuntimeError):
                    fn(*args)
            failing.clear()
            data = api.dispatch("generate", dict(data, index=0))
            self.assertEqual(data["error"], "1")
            data = api.dispatch("generate", dict(data, index=1))
            self.assertIsNone(data["error"])
            fn, *args = jobs[2]
            fn(*args).result(timeout=5)
            self.assertTrue(self.chapter(1)["compiled"])

    def test_bounded_reads_and_exact_samples(self):
        src, dest = self.root / "part.wav", self.root / "chapter.wav"
        data = b"ab" * 40001
        write_wav(src, data)
        read = wave.Wave_read.readframes

        def bounded(stream, count):
            self.assertLessEqual(count, 16384)
            return read(stream, count)

        with patch.object(wave.Wave_read, "readframes", bounded):
            neural.join([src, src], dest, [5, 0])
        with wave.open(str(dest)) as stream:
            self.assertEqual(
                stream.readframes(stream.getnframes()), data + bytes(10) + data
            )
        src.write_bytes(src.read_bytes()[:-2])
        with self.assertRaises(ValueError):
            neural.join([src], dest)

    def test_http_limits(self):
        with (
            StudioServer(("127.0.0.1", 0), Handler, limit=2) as server,
            patch.object(Handler, "timeout", 0.3),
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for path, mime in [
                    ("/library", "application/json"),
                    ("/upload", "application/octet-stream"),
                ]:
                    for length, status in [
                        ("-1", 400),
                        ("0", 400),
                        ("bad", 400),
                        ("99999999", 413),
                        ("2", 408),
                    ]:
                        client = http.client.HTTPConnection(
                            *server.server_address, timeout=3
                        )
                        try:
                            client.request(
                                "POST",
                                path,
                                headers={
                                    "Content-Type": mime,
                                    "Content-Length": length,
                                },
                            )
                            with client.getresponse() as response:
                                self.assertEqual(response.status, status)
                                response.read()
                        finally:
                            client.close()
            finally:
                server.shutdown()
                thread.join()

    def test_server_releases_slot(self):
        entered, release = threading.Event(), threading.Event()

        class Blocking(Handler):
            def handle(self):
                entered.set()
                release.wait(3)

        with StudioServer(("127.0.0.1", 0), Blocking, limit=1) as server:
            with socket.create_connection(server.server_address, timeout=2):
                server.handle_request()
                self.assertTrue(entered.wait(2))
                with socket.create_connection(
                    server.server_address, timeout=2
                ) as extra:
                    server.handle_request()
                    self.assertEqual(extra.recv(1), b"")
                release.set()
                self.assertTrue(server.slots.acquire(timeout=2))
                server.slots.release()
