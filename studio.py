import json
import io
import re
import tempfile
import subprocess
from urllib.parse import quote
import zipfile
import zlib
import time
from urllib.parse import unquote
from xml.etree.ElementTree import ParseError
import os
import shutil
import threading
import socket
import select
from websockets.server import ServerProtocol
from websockets.protocol import OPEN
import traceback
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from urllib.parse import urlparse

import neural
from neural import log
from audiogen import chapters, render
from preparation import dictionary
from prosody import fragments, plain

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


MAX_BOOK = 64 * 1024 * 1024


def prepared(raw, rules):
    version = b"".join(Path(__file__).with_name(f).read_bytes()
                       for f in ("audiogen.py", "preparation.py", "prosody.py"))
    return OUT / "prepared" / sha256(raw + version + repr(rules).encode()).hexdigest()


def unpack_fb2(raw):
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = [item for item in archive.infolist()
                       if item.filename.lower().endswith(".fb2")
                       and not item.filename.startswith("__MACOSX/")
                       and not item.filename.split("/")[-1].startswith("._")]
            if len(entries) != 1:
                raise ValueError("В архиве должен быть ровно один файл FB2.")
            item = entries[0]
            if item.flag_bits & 1:
                raise ValueError("Архив с паролем не поддерживается.")
            if not 0 < item.file_size <= MAX_BOOK:
                raise ValueError("Распакованный FB2 должен быть непустым и не больше 64 МБ.")
            # Never materialize paths supplied by the archive.
            with archive.open(item) as stream:
                book = stream.read(MAX_BOOK + 1)
            if len(book) != item.file_size:
                raise ValueError("Не удалось прочитать книгу целиком.")
            log.debug("import.unpacked bytes=%d", len(book))
            return book
    except (zipfile.BadZipFile, EOFError, zlib.error, NotImplementedError, OSError) as exc:
        raise ValueError("Архив повреждён или использует неподдерживаемое сжатие.") from exc


def import_book(name, raw, emit):
    zipped = name.lower().endswith(".fb2.zip")
    if zipped:
        name = name[:-4]
    if (not re.fullmatch(r'[^<>:"/\\|?*\x00-\x1f]+[.]fb2', name, re.I)
            or name.startswith(".") or len(name.encode()) > 220
            or re.match(r"^(con|prn|aux|nul|com\d|lpt\d)\s*\.", name, re.I)):
        raise ValueError("Выберите файл .fb2 или .fb2.zip с допустимым именем.")
    if not 0 < len(raw) <= MAX_BOOK:
        raise ValueError("Допустим непустой FB2 до 64 МБ.")
    log.debug("import.start book=%s bytes=%d", name, len(raw))
    if zipped:
        emit(dict(stage="Распаковка FB2.ZIP"))
        raw = unpack_fb2(raw)
    emit(dict(stage="Проверка FB2"))
    if b"<!ENTITY" in raw.replace(b"\x00", b""):
        raise ValueError("XML с объявлениями сущностей не поддерживается.")
    try:
        sections = list(chapters(io.BytesIO(raw)))
    except (ParseError, LookupError) as exc:
        raise ValueError("Не удалось прочитать XML книги.") from exc
    if not sections:
        raise ValueError("В книге нет текста.")
    library = ROOT / "books"
    library.mkdir(parents=True, exist_ok=True)
    name = name[:-4] + ".fb2"
    target = library / name
    def check_name():
        if target.exists() or name.casefold() in {b.casefold() for b in books()}:
            raise ValueError("Книга с таким именем уже есть. Выберите её в списке или переименуйте файл.")
    check_name()
    rules = dictionary(target.with_suffix(".json"))
    cache = prepared(raw, rules)
    total = sum(map(len, sections))
    done = 0
    last = 0
    def tick():
        nonlocal done, last
        done += 1
        if done == total or time.monotonic() - last >= .15:
            emit(dict(stage="Нормализация", chapter=n, chapters=len(sections), done=done, total=total))
            last = time.monotonic()
    cache.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache.parent) as temp:
        for n, lines in enumerate(sections, 1):
            rows = [dict(text=t, gap=g) for t, g in fragments(lines, rules, on_line=tick)]
            log.debug("normalize.done book=%s chapter=%d fragments=%d", name, n, len(rows))
            if not rows:
                raise ValueError(f"Глава {n} не содержит текста для озвучки.")
            (Path(temp) / f"{n}.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf8")
        with lock:
            check_name()
            cache.mkdir(exist_ok=True)
            for part in Path(temp).iterdir():
                part.replace(cache / part.name)
            with tempfile.NamedTemporaryFile(dir=library, delete=False) as tmp:
                tmp.write(raw)
            try:
                Path(tmp.name).replace(target)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    log.debug("import.done book=%s chapters=%d", name, len(sections))
    return dict(name=name, titles=[lines[0][:70] for lines in sections])


def load(folder):
    return json.loads((folder / "state.json").read_text(encoding="utf8"))


def accent_file(book):
    name = "global" if book is None else sha256(book.encode()).hexdigest()
    return OUT / "accents" / (name + ".json")


def lexicon(book):
    path = accent_file(book)
    if not path.exists():
        return {"stress": {}, "pronunciation": {"солнце": "со́нце"} if book is None else {}}
    raw = json.loads(path.read_text(encoding="utf8"))
    # Older book dictionaries were flat word -> stressed word maps.
    return raw if "stress" in raw else {"stress": raw, "pronunciation": {}}


def dictionaries(book):
    return {"global": lexicon(None), "book": lexicon(book)}


def apply_accents(state):
    rules = dictionaries(state["book"])
    words = {}
    for scope in ("global", "book"):
        words.update(rules[scope]["stress"])
        words.update(rules[scope]["pronunciation"])
    changed = False

    def mark(match):
        word = match[0]
        entry = words.get(word.lower())
        if not entry:
            return word
        if word.isupper():
            return entry.upper()
        if word.istitle():
            return entry[:1].upper() + entry[1:].lower()
        return entry.lower()

    for row in state["rows"]:
        text = row["text"]
        spoken = re.sub(r"(?<!\w)[а-яёА-ЯЁ\u0301\u0341]+(?!\w)", mark, text) if words else text
        expected = spoken if spoken != text else None
        if row.get("spoken") != expected:
            changed = True
            if expected:
                row["spoken"] = expected
            else:
                row.pop("spoken", None)
    return changed


def edit_accent(state, data):
    scope = data.get("scope", "book")
    section = data.get("section", "stress")
    if scope not in ("global", "book") or section not in ("stress", "pronunciation"):
        raise ValueError("Неизвестный раздел словаря.")
    book = state["book"] if scope == "book" else None
    rules = lexicon(book)
    words = rules[section]
    old = data.get("old", "")
    value = data.get("word", "").strip()
    if old:
        key = plain(data.get("oldKey", old)).lower()
        if words.get(key) != old:
            raise ValueError("Запись изменилась. Откройте главу заново.")
        del words[key]
    if value:
        if section == "stress":
            if len(value) > 100 or not re.fullmatch(r"[а-яё]*[аеёиоуыэюя]\u0301[а-яё]*", value, re.I):
                raise ValueError("Введите одно слово с ударением, например Кэ́мбридж.")
            key = plain(value).lower()
        else:
            key = data.get("source", "").strip().lower()
            if not re.fullmatch(r"[а-яё]{1,100}", key):
                raise ValueError("Введите исходное слово без ударения.")
            if len(value) > 100 or not re.fullmatch(r"[а-яё]+(?:[- ][а-яё]+)*", plain(value), re.I) or re.search(r"(?<![аеёиоуыэюя])\u0301", value, re.I):
                raise ValueError("Введите произношение русскими буквами, например со́нце.")
        words[key] = value
    elif not old:
        raise ValueError("Введите слово.")
    path = accent_file(book)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf8")
    tmp.replace(path)


def save(folder, state):
    tmp = folder / "state.tmp"
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
    tmp.replace(folder / "state.json")
    log.debug("state.saved id=%s version=%s", folder.name, state["version"])


def recording(folder, i, row):
    slot = row.get("slot", i)
    # Keep the original cache key for rows using the chapter voice.
    identity = row.get("spoken", row["text"]).encode()
    if row.get("speaker"):
        identity += b"\0" + row["speaker"].encode()
    return folder / f"{slot}-{sha256(identity).hexdigest()[:20]}.wav"


def clear_audio(folder, slot=None, keep=None):
    removed = 0
    for path in folder.glob("*.wav" if slot is None else f"{slot}-*.wav"):
        if path == keep or not re.fullmatch(r"(chapter|assembly|[0-9]+-[a-f0-9]{20})[.]wav", path.name):
            continue
        path.unlink()
        removed += 1
    log.debug("audio.cleanup id=%s slot=%s removed=%d", folder.name, slot, removed)


def view(folder, state):
    rows = [dict(row, audio=path.name if path.exists() else None)
            for i, row in enumerate(state["rows"]) for path in [recording(folder, i, row)]]
    public = {k: v for k, v in state.items() if k != "checkpoint"}
    rules = dictionaries(state["book"])
    return dict(public, lexicons=rules, accents=list(rules["book"]["stress"].values()), saved="checkpoint" in state, rows=rows, id=folder.name, active=folder.name in busy, jobs=progress.get(folder.name, {}).copy(),
                error=errors.get(folder.name), compiled=(folder / "chapter.wav").exists())


def normalized_rows(book, raw, rules, n):
    cached = prepared(raw, rules) / f"{n}.json"
    if cached.exists():
        log.debug("normalize.cache_hit chapter=%d", n)
        return json.loads(cached.read_text(encoding="utf8"))
    lines = next(lines for i, lines in enumerate(chapters(book), 1) if i == n)
    log.debug("normalize.start chapter=%d blocks=%d", n, len(lines))
    rows = [dict(text=t, gap=g) for t, g in fragments(lines, rules)]
    log.debug("normalize.done chapter=%d fragments=%d", n, len(rows))
    return rows


def open_chapter(data):
    book = books()[data["book"]]
    voice = data["voice"]
    n = data["chapter"]
    if voice not in VOICES or type(n) != int or n < 1:
        raise ValueError("Неверная глава или голос")
    rules = dictionary(book.with_suffix(".json"))
    raw = book.read_bytes()
    return chapter_state(book, voice, n, rules, sha256(raw),
                         lambda: normalized_rows(book, raw, rules, n))


def project_key(book, voice, n, rules, digest):
    hasher = digest.copy()
    hasher.update(repr((voice, n, rules)).encode())
    legacy = hasher.hexdigest()[:24]
    # Keep existing projects accessible only to their original book.
    folder = OUT / legacy
    if (folder / "state.json").exists() and load(folder).get("book", book.name) == book.name:
        return legacy
    hasher.update(b"\0" + book.name.encode())
    return hasher.hexdigest()[:24]


def chapter_state(book, voice, n, rules, digest, prepare):
    with lock:
        key = project_key(book, voice, n, rules, digest)
        folder = OUT / key
        if not (folder / "state.json").exists():
            rows = prepare()
            if not rows:
                raise ValueError("Пустая глава")
            folder.mkdir(parents=True, exist_ok=True)
            save(folder, dict(rows=rows, voice=voice, version=0))
        state = load(folder)
        if "book" not in state:
            state.update(book=book.name, chapter=n)
            save(folder, state)
        if "auto" in state:
            state.pop("auto")
            for row in state["rows"]:
                if row["text"] != plain(row["text"]):
                    row["text"] = plain(row["text"])
                    (folder / "chapter.wav").unlink(missing_ok=True)
            state["version"] += 1
            save(folder, state)
        if key not in busy and apply_accents(state):
            (folder / "chapter.wav").unlink(missing_ok=True)
            state["version"] += 1
            save(folder, state)
        return view(folder, state)


def live(key, i, token):
    return batches[key]["tokens"].get(i) == token and progress[key][i] in ("queued", "running")


worker_stats = {}
started = time.time()


def gpu_synthesis(pool, text, target, voice):
    result = pool.submit(neural.synthesize, text, target, voice).result()
    with lock:
        worker_stats[result["gpu"]] = dict(result, completed=time.time())


def generate(folder, voice, i, row):
    key, token = folder.name, row["_token"]
    path = recording(folder, i, row)
    temp = folder / f".job-{token}-{i+1}.wav"
    log.debug("worker.wait id=%s run=%d fragment=%d", key, token, i+1)
    pool = workers.get()
    try:
        with lock:
            if not live(key, i, token):
                return
            progress[key][i] = "running"
            log.debug("job.running id=%s run=%s fragment=%d voice=%s chars=%d", key, token, i+1, voice, len(row["text"]))
            notify_queue()
        temp.unlink(missing_ok=True)
        if WINDOWS:
            render([plain(row.get("spoken", row["text"]))], temp, voice, 1)
        else:
            gpu_synthesis(pool, row.get("spoken", row["text"]), temp, voice)
        with lock:
            if live(key, i, token):
                temp.replace(path)
                (folder / "chapter.wav").unlink(missing_ok=True)
                clear_audio(folder, row.get("slot", i), keep=path)
                progress[key][i] = "done"
            else:
                log.debug("job.discard id=%s fragment=%d", key, i+1)
    finally:
        workers.put(pool)
        temp.unlink(missing_ok=True)
        temp.with_suffix(".tmp.wav").unlink(missing_ok=True)


busy = set()
pending_runs = {}
progress = {}
errors = {}
background = ThreadPoolExecutor(2, thread_name_prefix="chapter")


def tracked(folder, voice, i, row, token):
    key = folder.name
    with lock:
        if not live(key, i, token):
            return
    start = time.monotonic()
    try:
        generate(folder, voice, i, dict(row, _token=token))
    except Exception:
        with lock:
            if not live(key, i, token):
                return
            progress[key][i] = "failed"
        log.exception("job.failed id=%s fragment=%d", key, i+1)
        raise
    finally:
        with lock:
            if live(key, i, token):
                progress[key][i] = "done"
            log.debug("job.exit id=%s run=%d fragment=%d status=%s elapsed=%.3f",
                      key, token, i+1, progress[key][i], time.monotonic()-start)
            notify_queue()


def take_groups(state, selected):
    groups = []
    rows = state["rows"]
    for i in selected:
        row = rows[i]
        if groups:
            group = groups[-1]
            prev = rows[group[-1]]
            if (i == group[-1]+1 and len(group) < 4
                    and (row.get("speaker") or state["voice"]) == (prev.get("speaker") or state["voice"])
                    and len(neural.continuous_text([rows[j].get("spoken", rows[j]["text"])
                                                  for j in group + [i]])) <= 480):
                group.append(i)
                continue
        groups.append([i])
    return groups


def run_take(folder, state, indices, strict):
    try:
        synthesize_group(folder, state, indices, strict)
    except Exception as exc:
        key = folder.name
        with lock:
            batch = batches[key]
            failures = batch.setdefault("failures", {})
            for i in indices:
                if (batch["tokens"].get(i) == state["version"]
                        and progress[key][i] not in ("done", "cancelled")):
                    progress[key][i] = "failed"
                    failures[i] = str(exc) or type(exc).__name__
            if failures:
                errors[key] = next(iter(failures.values()))
            notify_queue()
        raise


def synthesize_group(folder, state, indices, strict):
    if len(indices) > 1:
        try:
            return continuous_take(folder, state, indices)
        except SplitError:
            if strict:
                raise
            log.debug("continuous.fallback id=%s fragments=%s", folder.name, indices)
    for i in indices:
        row = state["rows"][i]
        tracked(folder, row.get("speaker") or state["voice"], i, row, state["version"])


class SplitError(ValueError):
    pass


def continuous_take(folder, state, indices):
    key, token = folder.name, state["version"]
    rows = state["rows"]
    voice = rows[indices[0]].get("speaker") or state["voice"]
    texts = [rows[i].get("spoken", rows[i]["text"]) for i in indices]
    pool = workers.get()
    try:
        with lock:
            if not all(live(key, i, token) for i in indices):
                return
            progress[key].update(dict.fromkeys(indices, "running"))
            notify_queue()
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            take = Path(tmp) / "take.wav"
            text = neural.continuous_text(texts)
            log.debug("continuous.start id=%s fragments=%s voice=%s", key, indices, voice)
            if WINDOWS:
                render([plain(text)], take, voice, 1)
            else:
                gpu_synthesis(pool, text, take, voice)
            files = [recording(folder, i, rows[i]) for i in indices]
            staged = [Path(tmp) / path.name for path in files]
            try:
                neural.split_take(take, texts, staged)
            except ValueError as exc:
                raise SplitError(str(exc)) from exc
            with lock:
                if not all(live(key, i, token) for i in indices):
                    return
                backups = {}
                written = []
                try:
                    for part, dest in zip(staged, files):
                        if dest.exists():
                            backup = part.with_suffix(".bak")
                            shutil.copyfile(dest, backup)
                            backups[dest] = backup
                        part.replace(dest)
                        written.append(dest)
                except OSError:
                    for dest in written:
                        if dest in backups:
                            backups[dest].replace(dest)
                        else:
                            dest.unlink(missing_ok=True)
                    raise
                for i, dest in zip(indices, files):
                    clear_audio(folder, rows[i].get("slot", i), keep=dest)
                    progress[key][i] = "done"
                (folder / "chapter.wav").unlink(missing_ok=True)
                notify_queue()
    except SplitError:
        with lock:
            if not all(live(key, i, token) for i in indices):
                return
            progress[key].update(dict.fromkeys(indices, "queued"))
            notify_queue()
        raise
    except Exception:
        with lock:
            if not all(live(key, i, token) for i in indices):
                return
            progress[key].update(dict.fromkeys(indices, "failed"))
            notify_queue()
        raise
    finally:
        workers.put(pool)


def cancel(key, data):
    batch = batches.get(key)
    if not batch or batch["version"] != data["version"]:
        raise ValueError("Очередь уже изменилась.")
    index = data.get("index")
    if index is None:
        batch["cancelled"] = True
        targets = list(progress[key])
    elif type(index) is int and progress[key].get(index) in ("queued", "running"):
        targets = next((g for g in batch["groups"] if index in g), [index])
    else:
        raise ValueError("Фрагмент уже не в очереди.")
    for i in targets:
        if progress[key][i] in ("queued", "running"):
            log.debug("job.cancel id=%s fragment=%d previous=%s", key, i+1, progress[key][i])
            progress[key][i] = "cancelled"
    log.debug("cancel.accepted id=%s scope=%s", key, "chapter" if index is None else index+1)
    notify_queue()
    return {"ok": True}


def enqueue_book(data):
    book = books()[data["book"]]
    voice = data["voice"]
    if voice not in VOICES:
        raise ValueError("Неизвестный голос.")
    raw = book.read_bytes()
    sections = list(chapters(io.BytesIO(raw)))
    chosen = data["chapters"]
    if chosen == "all":
        chosen = list(range(1, len(sections) + 1))
    if not isinstance(chosen, list) or not chosen or not all(
            type(n) is int and 1 <= n <= len(sections) for n in chosen):
        raise ValueError("Выберите главы из этой книги.")
    digest = sha256(raw)
    rules = dictionary(book.with_suffix(".json"))
    cache = prepared(raw, rules)
    result = dict(queued=[], ready=[], active=[], failed={})
    for n in sorted(set(chosen)):
        try:
            def prepare():
                cached = cache / f"{n}.json"
                if cached.exists():
                    return json.loads(cached.read_text(encoding="utf8"))
                return [dict(text=t, gap=g) for t, g in fragments(sections[n-1], rules)]

            with lock:
                current = chapter_state(book, voice, n, rules, digest, prepare)
                if current["active"]:
                    result["active"].append(n)
                elif current["compiled"]:
                    result["ready"].append(n)
                else:
                    api("enqueue", dict(id=current["id"], version=current["version"], continuous=data.get("continuous", False)))
                    result["queued"].append(n)
        except Exception as exc:
            log.exception("batch.failed book=%s chapter=%d", book.name, n)
            result["failed"][n] = str(exc) or type(exc).__name__
    log.debug("batch.result book=%s voice=%s counts=%s", book.name, voice,
              {k: len(v) for k, v in result.items()})
    return result


def api(action, data):
    if action == "enqueue-book":
        return enqueue_book(data)
    if action == "runtime":
        with lock:
            return dict(engine="Windows Speech" if WINDOWS else "Qwen3-TTS", started=started,
                        workers=list(worker_stats.values()), chapters=len(busy))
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
        if action == "cancel":
            return cancel(key, data)
        state = load(folder)
        if (key in busy and (not pending_runs[key] or batches[key]["cancelled"])) or data["version"] != state["version"]:
            raise ValueError("Глава занята или изменена. Обновите страницу.")
        rows = state["rows"]
        if action == "accent":
            if batches and data.get("scope") == "global":
                raise ValueError("Дождитесь окончания озвучки перед изменением общего словаря.")
            if any(batch["book"] == state["book"] for batch in batches.values()):
                raise ValueError("Дождитесь окончания озвучки этой книги.")
            edit_accent(state, data)
            if apply_accents(state):
                (folder / "chapter.wav").unlink(missing_ok=True)
            state["version"] += 1
            save(folder, state)
            return view(folder, state)
        if action == "clear-audio":
            if key in busy:
                raise ValueError("Дождитесь окончания озвучки главы.")
            clear_audio(folder)
            errors.pop(key, None)
            state["version"] += 1
            save(folder, state)
            return view(folder, state)
        if action in ("restore", "switch", "checkpoint"):
            if action == "checkpoint":
                state["checkpoint"] = rows
            else:
                if key in busy:
                    raise ValueError("Этот голос сейчас озвучивает главу. Дождитесь завершения.")
                if action == "restore":
                    if "checkpoint" not in state:
                        raise ValueError("Нет сохранённой копии.")
                    replacement = state["checkpoint"]
                else:
                    book = books()[state["book"]]
                    raw = book.read_bytes()
                    rules = dictionary(book.with_suffix(".json"))
                    n = state["chapter"]
                    def project(voice):
                        return project_key(book, voice, n, rules, sha256(raw))
                    if project(state["voice"]) != key or data["sourceVoice"] not in VOICES:
                        raise ValueError("Книга или словарь изменены. Откройте главу заново.")
                    if data["mode"] == "keep":
                        source = load(OUT / project(data["sourceVoice"]))
                        if source["version"] != data["sourceVersion"]:
                            raise ValueError("Исходная глава изменилась. Откройте её заново.")
                        replacement = source["rows"]
                    elif data["mode"] == "reset":
                        replacement = normalized_rows(book, raw, rules, n)
                    else:
                        raise ValueError("Неизвестный режим смены голоса.")
                if replacement != rows:
                    if action == "switch":
                        state.setdefault("checkpoint", rows)
                    state["rows"] = replacement
                    apply_accents(state)
                    (folder / "chapter.wav").unlink(missing_ok=True)
                    errors.pop(key, None)
            state["version"] += 1
            if key in busy:
                batches[key]["version"] = state["version"]
                notify_queue()
            save(folder, state)
            return view(folder, state)
        occupied = {i for i, job in progress.get(key, {}).items() if job in ("queued", "running")}
        index = data.get("index")
        accents_changed = action in ("generate", "enqueue") and key not in busy and apply_accents(state)
        group = data.get("group") if action in ("generate", "enqueue") else None
        if group is not None:
            if (index is not None or not isinstance(group, list) or not 2 <= len(group) <= 4
                    or not all(type(i) is int and 0 <= i < len(rows) for i in group)
                    or any(b != a+1 for a, b in zip(group, group[1:]))):
                raise ValueError("Выберите от двух до четырёх соседних строк.")
            if len({rows[i].get("speaker") or state["voice"] for i in group}) != 1:
                raise ValueError("Выберите фрагменты с одним голосом.")
            if len(neural.continuous_text([rows[i].get("spoken", rows[i]["text"]) for i in group])) > 480:
                raise ValueError("Для одного дубля выберите до 480 символов.")
        if action in ("generate", "enqueue"):
            if key in busy and any(index in g for g in batches[key]["groups"]):
                raise ValueError("Дождитесь окончания общего дубля.")
            if index is not None and (type(index) != int or not 0 <= index < len(rows)):
                raise ValueError("Неверный номер фрагмента.")
            if index in occupied or (index is None and key in busy):
                raise ValueError("Задание уже в очереди.")
        if action == "save":
            new = data["rows"]
            if len(new) != len(rows) or not all(isinstance(r["text"], str) and plain(r["text"]).strip()
                    and len(r["text"]) <= 240 and type(r["gap"]) == int and 0 <= r["gap"] <= 10000 for r in new):
                raise ValueError("Введите от 1 до 240 символов и паузу от 0 до 10000 мс.")
            new[-1]["gap"] = 0
            if any(r.get("speaker", "") not in ["", *VOICES] for r in new):
                raise ValueError("Неизвестный голос фрагмента.")
            updated = [dict(text=r["text"], gap=r["gap"], slot=rows[i].get("slot", i),
                            speaker=r.get("speaker", ""))
                       for i, r in enumerate(new)]
            if occupied and ("merge" in data or len(occupied) == len(rows) or any(
                    updated[i]["speaker"] != rows[i].get("speaker", "") or
                    updated[i]["text"] != rows[i]["text"] or updated[i]["gap"] != rows[i]["gap"]
                    for i in occupied)):
                raise ValueError("Нельзя менять занятые фрагменты или объединять строки во время озвучки.")
            if "merge" in data:
                indices = data["merge"]
                if (not isinstance(indices, list) or not 2 <= len(indices) <= len(rows)
                        or not all(type(i) is int and 0 <= i < len(rows) for i in indices)
                        or any(b != a + 1 for a, b in zip(indices, indices[1:]))):
                    raise ValueError("Выберите соседние фрагменты.")
                start, end = indices[0], indices[-1]
                texts = [updated[i]["text"].strip() for i in indices]
                for i in range(len(texts) - 1):
                    if texts[i][-1].isalnum() and texts[i+1][0].isupper():
                        texts[i] += "."
                merged = " ".join(texts)
                if len(merged) > 240:
                    raise ValueError(f"После объединения {len(merged)} символов. Максимум 240.")
                updated[start:end+1] = [dict(text=merged, gap=updated[end]["gap"],
                                             slot=updated[start]["slot"], speaker=updated[start]["speaker"])]
            state["rows"] = updated
            apply_accents(state)
            if data.get("checkpoint"):
                state["checkpoint"] = updated
        elif action not in ("generate", "enqueue"):
            raise ValueError("Неизвестное действие")
        if key not in busy:
            errors.pop(key, None)
        if action == "save" or accents_changed:
            (folder / "chapter.wav").unlink(missing_ok=True)
        state["version"] += 1
        save(folder, state)
        if key in busy:
            batches[key]["version"] = state["version"]
        if action == "save":
            if key in busy:
                notify_queue()
            return view(folder, state)
        paths = [recording(folder, i, row) for i, row in enumerate(rows)]
        selected = group or [i for i, path in enumerate(paths)
                    if i == index or (index is None and not path.exists())]
        progress.setdefault(key, {}).update(dict.fromkeys(selected, "queued"))
        busy.add(key)
        pending_runs[key] = pending_runs.get(key, 0) + 1
        batch = batches.setdefault(key, dict(book=state["book"], chapter=state["chapter"],
                                            voice=state["voice"], version=state["version"], texts={}, audio={}, tokens={}, speakers={}, groups=[], cancelled=False))
        groups = [group] if group else (take_groups(state, selected) if data.get("continuous") else [[i] for i in selected])
        batch["groups"].extend(g for g in groups if len(g) > 1)
        for i in selected:
            log.debug("job.queued id=%s run=%d fragment=%d", key, state["version"], i+1)
        batch["tokens"].update(dict.fromkeys(selected, state["version"]))
        failures = batch.setdefault("failures", {})
        for i in selected:
            failures.pop(i, None)
        if failures:
            errors[key] = next(iter(failures.values()))
        else:
            errors.pop(key, None)
        log.debug("queue.add book=%s chapter=%d id=%s run=%d voice=%s fragments=%d", state["book"], state["chapter"], key, state["version"], state["voice"], len(selected))
        batch["speakers"].update({i: rows[i].get("speaker") or state["voice"] for i in selected})
        batch["audio"].update({i: paths[i].name for i in selected})
        batch["texts"].update({i: rows[i]["text"][:85] for i in selected})
        notify_queue()
        if action == "enqueue":
            background.submit(process_chapter, folder, state, groups, bool(group))
            return view(folder, state)
    process_chapter(folder, state, groups, bool(group))
    return view(folder, state)


def process_chapter(folder, state, groups, strict):
    key = folder.name
    try:
        with ThreadPoolExecutor(2) as executor:
            jobs = [executor.submit(run_take, folder, state, group, strict) for group in groups]
            # Task failures are recorded by run_take against the original token.
        for job in jobs:
            job.result()
    except Exception as exc:
        log.exception("chapter.failed id=%s", key)
        with lock:
            if any(live(key, i, state["version"]) for group in groups for i in group):
                errors[key] = str(exc) or type(exc).__name__
        raise
    finally:
        with lock:
            pending_runs[key] -= 1
            last = pending_runs[key] == 0
        if last:
            finish_chapter(folder)


def finish_chapter(folder):
    key = folder.name
    try:
        # Other rows may have been edited while synthesis was running.
        rows = load(folder)["rows"]
        paths = [recording(folder, i, row) for i, row in enumerate(rows)]
        with lock:
            skip = key in errors or batches[key]["cancelled"] or "cancelled" in progress[key].values()
        if not skip and all(p.exists() for p in paths):
            target = folder / "assembly.wav"
            neural.join(paths, target, [r["gap"] for r in rows])
            with lock:
                if not batches[key]["cancelled"]:
                    target.replace(folder / "chapter.wav")
                target.unlink(missing_ok=True)
        log.debug("chapter.finish id=%s compiled=%s", key, (folder / "chapter.wav").exists())
    except Exception as exc:
        log.exception("chapter.failed id=%s", key)
        with lock:
            errors[key] = str(exc) or type(exc).__name__
        raise
    finally:
        with lock:
            busy.remove(key)
            pending_runs.pop(key)
            progress.pop(key, None)
            batches.pop(key, None)
            notify_queue()


batches = {}
listeners = set()


def notify_queue():
    # Called under lock. Coalesce pending notifications for slow clients.
    for writer in listeners:
        try:
            writer.send(b"1")
        except OSError:
            pass


def snapshot():
    with lock:
        return {key: dict(book=b["book"], chapter=b["chapter"], voice=b["voice"], version=b["version"],
                          cancelled=b["cancelled"], groups=b["groups"].copy(), speakers=b["speakers"].copy(), texts=b["texts"].copy(), audio=b["audio"].copy(),
                          jobs=progress[key].copy()) for key, b in batches.items()}


def export_mp3(source, target, state):
    from imageio_ffmpeg import get_ffmpeg_exe
    log.debug("mp3.start id=%s", source.parent.name)
    subprocess.run([
        get_ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-i", str(source),
        "-vn", "-c:a", "libmp3lame", "-b:a", "128k",
        "-metadata", f"album={Path(state['book']).stem}",
        "-metadata", f"title=Глава {state['chapter']}",
        "-metadata", f"track={state['chapter']}", str(target)
    ], check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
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
        ws = ServerProtocol(origins=[None, f"http://{host}", f"https://{host}"], max_size=1024)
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
            with lock:
                listeners.add(writer)
            try:
                changed = True
                while ws.state == OPEN:
                    if changed:
                        ws.send_text(json.dumps(snapshot(), ensure_ascii=False).encode())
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
                with lock:
                    listeners.discard(writer)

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
                export_mp3(source, target, state)
            except (OSError, RuntimeError, subprocess.SubprocessError, ImportError):
                log.exception("mp3.failed id=%s", folder.name)
                return self.send("Не удалось создать MP3. Проверьте FFmpeg и журнал студии.".encode(),
                                 "text/plain; charset=utf-8", 500)
            name = f"{Path(state['book']).stem} - {state['chapter']:03d} - {state['voice']}.mp3"
            with target.open("rb") as stream:
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Content-Disposition",
                                 f"attachment; filename=chapter.mp3; filename*=UTF-8''{quote(name)}")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(target.stat().st_size))
                self.end_headers()
                shutil.copyfileobj(stream, self.wfile)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/progress":
            return self.stream_progress()
        if path == "/":
            return self.send(Path("studio.html").read_bytes(), "text/html; charset=utf-8")
        if re.fullmatch(r"/[a-f0-9]{24}/chapter[.]mp3", path):
            return self.download_chapter(OUT / path.split("/")[1])
        if re.fullmatch(r"/[a-f0-9]{24}/[0-9]+-[a-f0-9]{20}[.]wav", path):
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

    def upload(self, raw):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        def emit(event):
            self.wfile.write((json.dumps(event) + "\n").encode())
            self.wfile.flush()

        try:
            result = import_book(unquote(self.headers.get("X-Book-Name", "")), raw, emit)
            emit(dict(result=result))
        except Exception as exc:
            emit(dict(error=str(exc) or type(exc).__name__))

    def do_POST(self):
        if self.path == "/progress":
            return self.send_error(405)
        upload = self.path == "/upload"
        lengths = self.headers.get_all("Content-Length", [])
        if (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,18}", lengths[0])
                or "Transfer-Encoding" in self.headers):
            return self.send_error(400)
        size = int(lengths[0])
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
            result = api(self.path[1:], json.loads(raw))
        except Exception as exc:
            traceback.print_exc()
            return self.send(json.dumps(str(exc) or type(exc).__name__).encode(), "application/json", 400)
        self.send(json.dumps(result, ensure_ascii=False).encode(), "application/json")


if __name__ == "__main__":
    StudioServer(("127.0.0.1" if WINDOWS else "0.0.0.0", 8765), Handler).serve_forever()
