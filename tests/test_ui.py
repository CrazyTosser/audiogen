"""Opt-in browser checks with a temporary library and a fresh Chrome profile."""

import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from studio_app import server, settings


@unittest.skipUnless(
    os.getenv("AUDIOGEN_CHROME"), "Set AUDIOGEN_CHROME to the Chrome executable"
)
class StudioUI(unittest.TestCase):
    def test_components(self):
        for width in (1280, 800):
            with self.subTest(width=width):
                self.run_studio(width)

    def run_studio(self, width):
        finished = threading.Event()

        class BrowserHandler(server.Handler):
            def do_GET(self):
                # Keep Chrome's load event pending until the async checks finish.
                if self.path == "/test-wait":
                    finished.wait(20)
                elif self.path == "/test-done":
                    finished.set()
                else:
                    return super().do_GET()
                self.send_response(204)
                self.end_headers()

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            page = root / "studio.html"
            html = (server.APP_DIR / "studio.html").read_text(encoding="utf8")
            # Exercise the bundled Vue fallback without making external requests.
            policy = """<meta http-equiv="Content-Security-Policy"
                              content="script-src 'self' 'unsafe-eval' 'unsafe-inline'">"""
            checks = Path(__file__).with_name("studio_ui.js").read_text(encoding="utf8")
            page.write_text(
                html.replace("<title>", policy + "<title>").replace(
                    "</html>",
                    f'<img hidden src="/test-wait"><script>{checks}</script></html>',
                ),
                encoding="utf8",
            )
            with (
                patch.object(settings, "ROOT", root),
                patch.object(settings, "OUT", root / "out"),
                patch.dict(server.ASSETS, {"/": (page, "text/html")}),
                server.StudioServer(("127.0.0.1", 0), BrowserHandler) as http,
            ):
                thread = threading.Thread(target=http.serve_forever, daemon=True)
                thread.start()
                try:
                    result = subprocess.run(
                        [
                            os.environ["AUDIOGEN_CHROME"],
                            "--headless",
                            "--no-first-run",
                            "--disable-background-networking",
                            "--disable-gpu",
                            f"--window-size={width},900",
                            f"--user-data-dir={root / 'profile'}",
                            "--dump-dom",
                            f"http://127.0.0.1:{http.server_port}/",
                        ],
                        capture_output=True,
                        timeout=30,
                        check=True,
                    )
                finally:
                    finished.set()
                    http.shutdown()
                    thread.join()
            title = (
                result.stdout.decode("utf8")
                .partition("<title>")[2]
                .partition("</title>")[0]
            )
            self.assertEqual(title, "Studio UI passed")
