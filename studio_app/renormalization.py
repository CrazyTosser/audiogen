"""Предпросмотр обновления книги. Запись разрешена только при подтверждении."""

from collections import Counter
import io
import secrets
import time
from copy import deepcopy
from hashlib import sha256
from threading import RLock, Timer

from audiogen import chapters
from preparation import dictionary
from . import history, library, projects, queue_store, runtime, settings, store
from .lexicon import apply_accents, dictionaries
from .normalization_diff import compare, resolve


_sessions = {}
_lock = RLock()
_TIMEOUT = 1800
_STALE = "Данные книги изменились. Повторите сравнение."


def _expire(token):
    with _lock:
        job = _sessions.get(token)
        if not job:
            return
        delay = job["touched"] + _TIMEOUT - time.monotonic()
        if delay <= 0:
            del _sessions[token]
            return
        timer = Timer(delay, _expire, (token,))
        timer.daemon = True
        timer.start()


def _inputs(name, voice):
    if voice not in settings.VOICES:
        raise ValueError("Неизвестный голос.")
    book = library.books()[name]
    raw = book.read_bytes()
    rules = dictionary(book.with_suffix(".json"), readonly=True)
    return book, raw, rules, library.prepared(raw, rules), dictionaries(name, readonly=True)


def _audio(folder):
    files = {}
    for path in folder.glob("*.wav"):
        stat = path.stat()
        files[path.name] = (stat.st_mtime_ns, stat.st_size)
    return files, projects.chapter_takes(folder, readonly=True)


def boundary_report(items, path, voice, rules, digest):
    issues = []
    for key, n in store.chapters_after(path.name, voice, len(items)):
        if key.split("/")[0] == projects.project_key(path, voice, n, rules, digest, readonly=True):
            issues.append(dict(chapter=n, title="", reason="extra_chapter",
                               detail="Сохранённая глава отсутствует в текущем разбиении книги."))
    # A legacy chapter number alone is not proof of identity. Require a
    # matching fragment that occurs in only one section of the current book.
    counts = Counter(text for item in items.values()
                     for text in {row["text"] for row in item["fresh"]})
    for n, item in items.items():
        state = item["state"]
        if not state:
            continue
        base = state.get("normalization") or {}
        if base.get("source"):
            if base["source"] != item["meta"]["source"]:
                issues.append(dict(chapter=n, title=item["title"], reason="source_changed",
                                   detail="Исходный текст главы отличается от сохранённого."))
            continue
        anchors = {row["text"] for row in item["fresh"] if counts[row["text"]] == 1}
        if not any(row["text"] in anchors for row in state["rows"]):
            issues.append(dict(chapter=n, title=item["title"], reason="no_anchor",
                               detail="В старом проекте нет совпадения, уникального для этой главы."))
    return sorted(issues, key=lambda issue: issue["chapter"])


def _boundaries(items, path, voice, rules, digest):
    issues = boundary_report(items, path, voice, rules, digest)
    invalid = {issue["chapter"] for issue in issues}
    # У старой главы без хеша источника единственный совпавший фрагмент
    # не доказывает конец сдвига. Проверяем весь текст либо обе границы.
    def sequence(rows):
        return tuple(row["text"] for row in rows)

    current = [sequence(item["fresh"]) for item in items.values()]
    saved = [sequence(item["state"]["rows"]) for item in items.values() if item["state"]]
    for issue in issues:
        if issue["reason"] == "extra_chapter":
            key = projects.project_key(path, voice, issue["chapter"], rules, digest, readonly=True)
            extra = store.get(settings.OUT / key / "state.json", readonly=True)
            if extra:
                saved.append(sequence(extra["rows"]))

    def pairs(sections):
        return Counter(pair for section in sections for pair in zip(section, section[1:]))

    current_pairs, saved_pairs = pairs(current), pairs(saved)
    current_counts, saved_counts = Counter(current), Counter(saved)

    def confirmed(old, new):
        if old == new and saved_counts[old] == current_counts[new] == 1:
            return True
        if min(len(old), len(new)) < 4:
            return False
        return all(old[edge] == new[edge] and saved_pairs[old[edge]] == current_pairs[new[edge]] == 1
                   for edge in (slice(2), slice(-2, None)))

    blocked = set()
    uncertain = False
    for n, item in items.items():
        state = item["state"] or {}
        original = (state.get("normalization") or {}).get("source")
        if n in invalid:
            uncertain = True
        elif original and original == item["meta"]["source"]:
            uncertain = False
        elif uncertain and state and item["fresh"]:
            if confirmed(sequence(state["rows"]), sequence(item["fresh"])):
                uncertain = False
        if uncertain:
            blocked.add(n)
    return issues, blocked


def _calculate(book, voice, token):
    inputs = _inputs(book, voice)
    path, raw, rules, cache, _ = inputs
    sections = list(chapters(io.BytesIO(raw)))
    digest = sha256(raw)
    items = {}
    report = []
    with _lock:
        if token not in _sessions:
            return
        job = _sessions[token]
        job["total"] = len(sections)

    for n, lines in enumerate(sections, 1):
        with _lock:
            if token not in _sessions:
                return
        titles = []
        fresh, blocks = library.fresh_rows(lines, rules, on_title=titles.append)
        meta = library.source_info(lines, blocks, cache)
        key = projects.project_key(path, voice, n, rules, digest, readonly=True)
        folder = settings.OUT / key
        cached = cache / f"{n}.json"
        with runtime.lock:
            state = store.get(folder / "state.json", readonly=True)
            saved = store.get(cached, readonly=True)
            saved_meta = store.get(cached.with_suffix(".source"), readonly=True)
            depth = history.summary(folder) if state else None
            audio = _audio(folder) if state else None
        changes = []
        if state:
            working = deepcopy(state)
            base = working.get("normalization") or {}
            original = [part for row in base.get("rows", []) if row
                        for part in row.get("parts", [row])]
            current = deepcopy(fresh)
            apply_accents(dict(book=book, rows=original + current + working["rows"]), readonly=True)
            changes = compare(working, current, blocks)
        report.append(dict(chapter=n, changes=changes, unopened=state is None,
                           prepare=state is None and fresh != saved))
        items[n] = dict(folder=folder, state=state, audio=audio, fresh=fresh, meta=meta,
                        cached=cached, saved=saved, changes=changes, depth=depth, saved_meta=saved_meta,
                        title=titles[0][:70] if titles else "")
        with _lock:
            job["done"] = n

    issues, blocked = _boundaries(items, path, voice, rules, digest)
    for chapter in report:
        chapter["blocked"] = chapter["chapter"] in blocked
        if chapter["blocked"]:
            chapter.update(changes=[], prepare=False)
    with _lock:
        job.update(status="ready", chapters=report, inputs=inputs, items=items,
                   issues=issues, blocked=blocked)


def preview(book, voice, token):
    try:
        _calculate(book, voice, token)
    except Exception as exc:
        with _lock:
            if token in _sessions:
                _sessions[token].update(status="error", error=f"Ошибка сравнения. {exc}")


def _selection(job, choices, prepare):
    items = job["items"]
    if not isinstance(choices, dict) or not isinstance(prepare, list):
        raise ValueError("Некорректный выбор.")
    if any(n in prepare or str(n) in choices for n in job["blocked"]):
        raise ValueError("Границы глав не подтверждены. Проверьте подробности сравнения.")
    allowed = {str(n): n for n, item in items.items() if item["changes"]}
    if choices.keys() - allowed.keys() or any(
        type(n) is not int or n not in items or not job["chapters"][n - 1]["prepare"]
        for n in prepare
    ) or len(set(prepare)) != len(prepare):
        raise ValueError("Неизвестная глава.")
    selected = dict.fromkeys(prepare)
    for key, group in choices.items():
        if not isinstance(group, dict) or not group or any(
            not isinstance(c, dict) or c.get("mode") not in ("replace", "edit")
            for c in group.values()
        ):
            raise ValueError("Некорректный выбор участка.")
        selected[allowed[key]] = group
    if not selected:
        raise ValueError("Выберите изменения.")
    return selected


def _plan(job, choices, prepare, *, saving):
    selected = _selection(job, choices, prepare)
    entries = {}
    remove = []
    totals = dict(chapters=len(selected), rerecord=0, missing=0, rebuild=0, warnings=[], historyLoss=0)
    if saving:
        inputs = _inputs(job["book"], job["voice"])
        if inputs != job["inputs"]:
            raise ValueError(_STALE)
        path, raw, rules, _, _ = inputs
        current = {n: dict(item, state=store.get(item["folder"] / "state.json", readonly=True))
                   for n, item in job["items"].items()}
        _, blocked = _boundaries(current, path, job["voice"], rules, sha256(raw))
        if blocked.intersection(selected):
            raise ValueError(_STALE)
    queued = set()
    if saving and (settings.OUT / "queue.sqlite").is_file():
        queued = set(queue_store.folders(settings.OUT))
    for n, group in selected.items():
        item = job["items"][n]
        folder, state, cached = item["folder"], item["state"], item["cached"]
        target = folder / "state.json"
        if saving:
            if (folder in queued or folder.name in runtime.busy or folder.name in runtime.batches
                    or folder.name in runtime.pending_runs):
                raise ValueError(f"Глава {n} в очереди или озвучивается.")
            if (store.get(target, readonly=True) != state
                    or store.get(cached, readonly=True) != item["saved"]
                    or store.get(cached.with_suffix(".source"), readonly=True) != item["saved_meta"]
                    or (state and history.summary(folder) != item["depth"])
                    or store.get(folder / "history-publish.json", readonly=True)
                    or (state and _audio(folder) != item["audio"])):
                raise ValueError(_STALE)
        entries[cached] = item["fresh"]
        entries[cached.with_suffix(".source")] = item["meta"]
        if group:
            depth = item["depth"]
            totals["historyLoss"] += depth["undoDepth"] + depth["redoDepth"]
            remove.append(folder / "history.json")
            proposed = resolve(state, item["changes"], group)
            proposed["normalization"]["source"] = item["meta"]["source"]
            impact = projects.audio_impact(folder, state, proposed)
            entries[target] = dict(impact["state"], version=state["version"] + 1)
            for key in ("rerecord", "missing", "rebuild"):
                totals[key] += impact[key]
            totals["warnings"].extend(f"Глава {n}. {msg}" for msg in impact["warnings"])
    return totals, entries, remove


def dispatch(action, data):
    if action == "renorm-start":
        token = secrets.token_urlsafe()
        name, voice = data["book"], data["voice"]
        with _lock:
            _sessions[token] = dict(book=name, voice=voice, touched=time.monotonic(),
                                    status="running", done=0, total=0)
        _expire(token)
        runtime.background.submit(preview, name, voice, token)
        return dict(token=token)

    token = data["token"]
    with _lock:
        job = _sessions.get(token)
        if not job:
            raise ValueError("Просмотр завершён. Повторите сравнение.")
        job["touched"] = time.monotonic()
        if action == "renorm-cancel":
            del _sessions[token]
            return {}
        if action == "renorm-status":
            fields = ("status", "error", "done", "total", "chapters", "issues")
            return {k: job[k] for k in fields if k in job}
        if job["status"] != "ready":
            raise ValueError("Сравнение ещё не завершено.")
    choices = data.get("choices", {})
    prepare = data.get("prepareChapters", [])
    if action == "renorm-estimate":
        with runtime.lock:
            return _plan(job, choices, prepare, saving=False)[0]
    if action != "renorm-apply":
        raise ValueError("Неизвестное действие.")
    with runtime.lock:
        totals, entries, remove = _plan(job, choices, prepare, saving=True)
        if totals["historyLoss"] and data.get("confirmHistory") is not True:
            raise ValueError("Подтвердите удаление истории изменяемых глав.")
        with _lock:
            if token not in _sessions:
                raise ValueError("Просмотр завершён.")
            store.put_many(entries, remove=remove)
            del _sessions[token]
        if totals["historyLoss"]:
            history.collect()
        return totals
