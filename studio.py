import json
import os
import shutil
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from urllib.parse import urlparse

import neural
from audiogen import chapters, render
from preparation import dictionary
from prosody import fragments

ROOT = Path(os.getenv("DATA_DIR", "."))
OUT = ROOT / "output" / "studio"
WINDOWS = os.name == "nt"
VOICES = ["Irina", "Pavel"] if WINDOWS else ["Ryan", "Vivian", "Aiden", "Serena"]
lock = threading.RLock()
workers = Queue()
for gpu in range(2):
    workers.put(None if WINDOWS else ProcessPoolExecutor(1, initializer=neural.initialize,
                initargs=(gpu,), mp_context=neural.multiprocessing.get_context("spawn")))


def books():
    return {p.name: p for p in [Path("demo.fb2"), *sorted((ROOT / "books").glob("*.fb2"))] if p.is_file()}


def load(folder):
    return json.loads((folder / "state.json").read_text(encoding="utf8"))


def save(folder, state):
    tmp = folder / "state.tmp"
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
    tmp.replace(folder / "state.json")


def recording(folder, i, row):
    return folder / f"{i}-{sha256(row['text'].encode()).hexdigest()[:20]}.wav"


def view(folder, state):
    rows = [dict(row, audio=path.name if path.exists() else None)
            for i, row in enumerate(state["rows"]) for path in [recording(folder, i, row)]]
    return dict(state, rows=rows, id=folder.name, compiled=(folder / "chapter.wav").exists())


def open_chapter(data):
    book = books()[data["book"]]
    voice = data["voice"]
    n = data["chapter"]
    if voice not in VOICES or type(n) != int or n < 1:
        raise ValueError("Неверная глава или голос")
    rules = dictionary(book.with_suffix(".json"))
    key = sha256(book.read_bytes() + repr((voice, n, rules)).encode()).hexdigest()[:24]
    folder = OUT / key
    with lock:
        if not (folder / "state.json").exists():
            lines = next(lines for i, lines in enumerate(chapters(book), 1) if i == n)
            auto = (ROOT / "models/ruaccent").is_dir() and not WINDOWS
            rows = [dict(text=t, gap=g) for t, g in fragments(lines, rules, auto)]
            if not rows:
                raise ValueError("Пустая глава")
            folder.mkdir(parents=True, exist_ok=True)
            save(folder, dict(rows=rows, voice=voice, version=0, auto=auto))
        return view(folder, load(folder))


def generate(folder, voice, i, row):
    path = recording(folder, i, row)
    pool = workers.get()
    try:
        if WINDOWS:
            temp = path.with_suffix(".new.wav")
            temp.unlink(missing_ok=True)
            render([row["text"]], temp, voice, 1)
            temp.replace(path)
        else:
            pool.submit(neural.synthesize, row["text"], path, voice).result()
    finally:
        workers.put(pool)


busy = set()


def api(action, data):
    if action == "library":
        return dict(books=list(books()), voices=VOICES)
    if action == "chapters":
        return [lines[0][:70] for lines in chapters(books()[data["book"]])]
    if action == "open":
        return open_chapter(data)
    key = data["id"]
    if len(key) != 24 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("Неизвестный проект")
    folder = OUT / key
    with lock:
        state = load(folder)
        if key in busy or data["version"] != state["version"]:
            raise ValueError("Глава занята или изменена. Обновите страницу.")
        rows = state["rows"]
        if action == "save":
            new = data["rows"]
            if len(new) != len(rows) or not all(isinstance(r["text"], str) and r["text"].strip()
                    and len(r["text"]) <= 240 and type(r["gap"]) == int and 0 <= r["gap"] <= 10000 for r in new):
                raise ValueError("Введите от 1 до 240 символов и паузу от 0 до 10000 мс.")
            new[-1]["gap"] = 0
            state["rows"] = [dict(text=r["text"], gap=r["gap"]) for r in new]
        elif action != "generate":
            raise ValueError("Неизвестное действие")
        (folder / "chapter.wav").unlink(missing_ok=True)
        state["version"] += 1
        save(folder, state)
        if action == "save":
            return view(folder, state)
        busy.add(key)
    try:
        index = data.get("index")
        paths = [recording(folder, i, row) for i, row in enumerate(rows)]
        with ThreadPoolExecutor(2) as executor:
            jobs = [executor.submit(generate, folder, state["voice"], i, row)
                    for i, row in enumerate(rows) if i == index or (index is None and not paths[i].exists())]
            for job in jobs:
                job.result()
        if all(p.exists() for p in paths):
            neural.join(paths, folder / "chapter.wav", [r["gap"] for r in rows])
        return view(folder, state)
    finally:
        with lock:
            busy.remove(key)


class Handler(BaseHTTPRequestHandler):
    def send(self, body, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            return self.send(Path("studio.html").read_bytes(), "text/html; charset=utf-8")
        import re
        if re.fullmatch(r"/[a-f0-9]{24}/(chapter|[0-9]+-[a-f0-9]{20})[.]wav", path):
            file = OUT / path[1:]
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

    def do_POST(self):
        if self.headers.get("Content-Type") != "application/json" or int(self.headers.get("Content-Length", 0)) > 8000000:
            return self.send_error(400)
        try:
            result = api(self.path[1:], json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        except Exception as exc:
            traceback.print_exc()
            return self.send(json.dumps(str(exc) or type(exc).__name__).encode(), "application/json", 400)
        self.send(json.dumps(result, ensure_ascii=False).encode(), "application/json")


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1" if WINDOWS else "0.0.0.0", 8765), Handler).serve_forever()
