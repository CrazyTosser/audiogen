import json
import re
import select
import shutil
import socket
import subprocess
import tempfile
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from websockets.protocol import OPEN
from websockets.server import ServerProtocol

from . import runtime
from . import settings, voice_design
from .api import dispatch
from .library import MAX_BOOK, import_book
from .projects import compiled_available, load
from .runtime import snapshot
from neural import log

APP_DIR = Path(__file__).resolve().parents[1]
STATIC_DIR = APP_DIR / "static"
ASSETS = {
    "/": (APP_DIR / "studio.html", "text/html"),
    "/static/studio.css": (STATIC_DIR / "studio.css", "text/css"),
    **{
        f"/static/components/{file.name}": (file, "text/css")
        for file in (STATIC_DIR / "components").glob("*.css")
    },
    **{
        f"/static/{file.relative_to(STATIC_DIR).as_posix()}": (file, "text/javascript")
        for pattern in ("*.js", "components/*.js")
        for file in STATIC_DIR.glob(pattern)
    },
}


def export_mp3(source, target, state):
    from imageio_ffmpeg import get_ffmpeg_exe

    log.debug("mp3.start id=%s", source.parent.name)
    subprocess.run(
        [
            get_ffmpeg_exe(),
            "-nostdin",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "128k",
            "-metadata",
            f"album={Path(state['book']).stem}",
            "-metadata",
            f"title=Глава {state['chapter']}",
            "-metadata",
            f"track={state['chapter']}",
            str(target),
        ],
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    log.debug("mp3.done id=%s bytes=%d", source.parent.name, target.stat().st_size)


class StudioServer(ThreadingHTTPServer):
    def __init__(self, address, handler, limit=64):
        self.slots = threading.BoundedSemaphore(limit)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def stream_progress(self):
        self.close_connection = True
        host = self.headers.get("Host")
        ws = ServerProtocol(
            origins=[None, f"http://{host}", f"https://{host}"], max_size=1024
        )
        headers = "".join(f"{k}: {v}\r\n" for k, v in self.headers.raw_items())
        ws.receive_data(self.raw_requestline + headers.encode("latin1") + b"\r\n")
        events = ws.events_received()
        if not events:
            return self.send_error(400)
        ws.send_response(ws.accept(events[0]))
        conn = self.connection
        conn.settimeout(15)

        def flush():
            for packet in ws.data_to_send():
                if packet:
                    conn.sendall(packet)

        flush()
        if ws.state != OPEN:
            return
        reader, writer = socket.socketpair()
        with reader, writer:
            writer.setblocking(False)
            with runtime.lock:
                runtime.listeners.add(writer)
            try:
                changed = True
                while ws.state == OPEN:
                    if changed:
                        ws.send_text(
                            json.dumps(snapshot(), ensure_ascii=False).encode()
                        )
                        flush()
                    ready, _, _ = select.select([conn, reader], [], [], 25)
                    changed = reader in ready
                    if changed:
                        reader.recv(65536)
                    if conn in ready:
                        data = conn.recv(4096)
                        if not data:
                            return
                        ws.receive_data(data)
                        ws.events_received()
                        flush()
                    if not ready:
                        ws.send_ping(b"queue")
                        flush()
            except OSError:
                return
            finally:
                with runtime.lock:
                    runtime.listeners.discard(writer)

    def send(self, body, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def download_chapter(self, folder):
        source = folder / "chapter.wav"
        if not source.is_file():
            return self.send_error(404)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "chapter.mp3"
            try:
                state = load(folder)
                if not compiled_available(folder, state):
                    return self.send_error(404)
                export_mp3(source, target, state)
                # The editor may have applied changes while FFmpeg was working.
                current = load(folder)
                if current["version"] != state["version"] or not compiled_available(folder, current):
                    return self.send_error(404)
            except (OSError, RuntimeError, subprocess.SubprocessError, ImportError):
                log.exception("mp3.failed id=%s", folder.name)
                return self.send(
                    "Не удалось создать MP3. Проверьте FFmpeg и журнал студии.".encode(),
                    "text/plain; charset=utf-8",
                    500,
                )
            name = f"gl-{state['chapter']:03d}.mp3"
            with target.open("rb") as stream:
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header(
                    "Content-Disposition",
                    f"attachment; filename={name}; filename*=UTF-8''{name}",
                )
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(target.stat().st_size))
                self.end_headers()
                shutil.copyfileobj(stream, self.wfile)

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/project-download/"):
            from . import transfer_api
            return transfer_api.download(self, path.split("/")[-1])
        if path == "/progress":
            return self.stream_progress()
        sample = re.fullmatch(r"/voice-design/([a-f0-9]{32})/([a-f0-9]{32})[.]wav", path)
        if sample:
            body = voice_design.audio(*sample.groups())
            if body is None:
                return self.send_error(404)
            return self.send(body, "audio/wav")
        if path in ASSETS:
            asset, mime = ASSETS[path]
            return self.send(asset.read_bytes(), mime + "; charset=utf-8")
        if re.fullmatch(r"/[a-f0-9]{24}/chapter[.]mp3", path):
            return self.download_chapter(settings.OUT / path.split("/")[1])
        if re.fullmatch(r"/[a-f0-9]{24}/[0-9]+-[a-f0-9]{20}[.]wav", path):
            file = settings.OUT / path[1:]
            if file.is_file():
                with file.open("rb") as stream:
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(file.stat().st_size))
                    self.end_headers()
                    shutil.copyfileobj(stream, self.wfile)
                return
        self.send_error(404)

    def upload(self, raw):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        def emit(event):
            self.wfile.write((json.dumps(event) + "\n").encode())
            self.wfile.flush()

        try:
            result = import_book(
                unquote(self.headers.get("X-Book-Name", "")), raw, emit
            )
            emit(dict(result=result))
        except Exception as exc:
            emit(dict(error=str(exc) or type(exc).__name__))

    def do_POST(self):
        if self.path == "/progress":
            return self.send_error(405)
        upload = self.path == "/upload"
        lengths = self.headers.get_all("Content-Length", [])
        if (
            len(lengths) != 1
            or not re.fullmatch(r"[0-9]{1,18}", lengths[0])
            or "Transfer-Encoding" in self.headers
        ):
            return self.send_error(400)
        size = int(lengths[0])
        if self.path == "/project-import":
            from . import transfer_api
            return transfer_api.upload(self, size)
        if size > (MAX_BOOK if upload else 8000000):
            return self.send_error(413)
        mime = "application/octet-stream" if upload else "application/json"
        if not size or self.headers.get("Content-Type") != mime:
            return self.send_error(400)
        try:
            raw = self.rfile.read(size)
        except socket.timeout:
            return self.send_error(408)
        if len(raw) != size:
            return self.send_error(400)
        if upload:
            return self.upload(raw)
        try:
            result = dispatch(self.path[1:], json.loads(raw))
        except Exception as exc:
            traceback.print_exc()
            return self.send(
                json.dumps(str(exc) or type(exc).__name__).encode(),
                "application/json",
                400,
            )
        self.send(json.dumps(result, ensure_ascii=False).encode(), "application/json")
