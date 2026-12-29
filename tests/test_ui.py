"""Opt-in browser checks with a temporary library and a fresh Chrome profile."""

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
import wave
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

from studio_app import projects, runtime, server, settings, synthesis


@unittest.skipUnless(
    os.getenv("AUDIOGEN_CHROME"), "Set AUDIOGEN_CHROME to the Chrome executable"
)
class StudioUI(unittest.TestCase):
    def test_compact(self):
        for width in (1280, 800):
            with self.subTest(width=width):
                self.run_studio(width, "compact_ui.js", expected_renders=0)

    def test_components(self):
        for width in (1280, 800):
            with self.subTest(width=width):
                self.run_studio(width, "studio_ui.js", expected_renders=2)

    def test_qwen_voices(self):
        for width in (1280, 800):
            with self.subTest(width=width):
                self.run_studio(width, "studio_ui.js", expected_renders=0, windows=False)

    def test_intonation(self):
        self.run_studio(1280, "intonation_ui.js", expected_renders=0)

    def run_studio(self, width, script, expected_renders, windows=True):
        names = ["Irina", "Pavel"] if windows else [
            "Ryan", "Vivian", "Aiden", "Serena", "Uncle_Fu", "Dylan", "Eric", "Ono_Anna", "Sohee"
        ]
        labels = {
            name: f"{name} ({mark})"
            for name, mark in zip(names, "ЖМ" if windows else "МЖМЖМММЖЖ", strict=True)
        }
        finished = threading.Event()
        results = []

        def render(lines, path, voice, rate):
            with wave.open(str(path), "wb") as wav:
                wav.setparams((1, 2, 24000, 0, "NONE", ""))
                wav.writeframes(bytes(48000))

        class BrowserHandler(server.Handler):
            def do_GET(self):
                if self.path.startswith("/test-done?"):
                    results.append(unquote(self.path.partition("?")[2]))
                    finished.set()
                elif self.path == "/test-legacy":
                    book = root / "books" / "browser.fb2"
                    voice = settings.VOICES[1]
                    key = projects.project_key(book, voice, 1, {}, sha256(book.read_bytes()))
                    folder = settings.OUT / key
                    folder.mkdir()
                    projects.save(
                        folder,
                        dict(
                            book=book.name,
                            voice=voice,
                            version=1,
                            chapter=1,
                            rows=[dict(text="Моя правка", gap=0)],
                        ),
                    )
                elif self.path == "/test-queue":
                    return self.send(
                        json.dumps(runtime.snapshot()).encode(), "application/json"
                    )
                elif self.path.partition("?")[0].endswith(
                    ("/test-player.wav", "/neighbor.wav", "/take1.wav", "/take2.wav")
                ):
                    return self.send(sample.read_bytes(), "audio/wav")
                elif self.path == "/test-download":
                    target = downloads / "gl-002.mp3"
                    deadline = time.monotonic() + 5
                    while not target.is_file() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    if not target.is_file() or not target.read_bytes().startswith(
                        b"ID3"
                    ):
                        return self.send_error(404)
                else:
                    return super().do_GET()
                self.send_response(204)
                self.end_headers()

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            sample = root / "test-player.wav"
            render([], sample, None, None)
            downloads = root / "downloads"
            downloads.mkdir()
            profile = root / "profile" / "Default"
            profile.mkdir(parents=True)
            (profile / "Preferences").write_text(
                json.dumps(
                    {
                        "download": {
                            "default_directory": str(downloads),
                            "prompt_for_download": False,
                        }
                    }
                ),
                encoding="utf8",
            )
            page = root / "studio.html"
            html = (server.APP_DIR / "studio.html").read_text(encoding="utf8")
            # Exercise the bundled Vue fallback without making external requests.
            policy = """<meta http-equiv="Content-Security-Policy"
                              content="script-src 'self' 'unsafe-eval' 'unsafe-inline'">"""
            checks = Path(__file__).with_name(script).read_text(encoding="utf8")
            page.write_text(
                html.replace("<title>", policy + "<title>").replace(
                    "</html>",
                    f"<script>{checks}</script></html>",
                ),
                encoding="utf8",
            )
            with (
                patch.object(settings, "ROOT", root),
                patch.object(settings, "OUT", root / "out"),
                patch.object(settings, "WINDOWS", windows),
                patch.object(settings, "VOICES", names),
                patch.object(settings, "VOICE_LABELS", labels),
                patch.object(synthesis, "render", side_effect=render) as speech,
                patch.dict(server.ASSETS, {"/": (page, "text/html")}),
                server.StudioServer(("127.0.0.1", 0), BrowserHandler) as http,
            ):
                if not windows:
                    for name in ("Ryan", "Ono_Anna"):
                        chapter = projects.open_chapter(
                            dict(book="demo.fb2", voice=name, chapter=1)
                        )
                        folder = settings.OUT / chapter["id"]
                        state = projects.load(folder)
                        if name == "Ono_Anna":
                            state["rows"][1]["speaker"] = name
                        else:
                            state["rows"][0]["text"] = "Моя правка"
                        projects.save(folder, state)
                thread = threading.Thread(target=http.serve_forever, daemon=True)
                thread.start()
                try:
                    with subprocess.Popen(
                        [
                            os.environ["AUDIOGEN_CHROME"],
                            "--headless",
                            "--autoplay-policy=no-user-gesture-required",
                            "--no-first-run",
                            "--disable-background-networking",
                            "--disable-gpu",
                            f"--window-size={width},900",
                            f"--user-data-dir={root / 'profile'}",
                            f"http://127.0.0.1:{http.server_port}/",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    ) as chrome:
                        try:
                            self.assertTrue(
                                finished.wait(30), "Chrome did not report a result"
                            )
                            self.assertEqual(results[0], "Studio UI passed")
                            self.assertEqual(speech.call_count, expected_renders)
                        finally:
                            chrome.terminate()
                finally:
                    http.shutdown()
                    thread.join()
