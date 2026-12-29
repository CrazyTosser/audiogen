"""История структуры. Все изменения выполняются под runtime.lock."""

import hashlib
import re
import shutil
import time
from copy import deepcopy
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import projects, settings, store

MAX_BYTES = 2 * 1024**3
MAX_STEPS = 50
_JOURNAL = "history-publish.json"
_HISTORY = "history.json"
_FIELDS = ("deletedOrigins", "_manual_layout")


class ConfirmationRequired(ValueError):
    """Замена последующих правок или потеря истории требует подтверждения."""


def _empty():
    return {"undo": [], "redo": [], "notice": ""}


def _read(folder):
    return store.get(folder / _HISTORY, _empty(), readonly=True)


def summary(folder):
    data = _read(folder)
    return dict(undoDepth=len(data["undo"]), redoDepth=len(data["redo"]),
                historyNotice=data["notice"])


def _steps(data):
    yield from data["undo"]
    yield from data["redo"]


def reserved_slots(folder):
    return {entry["row"]["slot"] for step in _steps(_read(folder))
            for side in ("target", "expected") for entry in step[side]["entries"]}


def _blob(digest):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Неверная контрольная сумма истории.")
    return settings.OUT / ".history" / digest


def _audio(folder, name):
    if not re.fullmatch(r"[0-9]+-[0-9a-f]{20}[.]wav", name):
        raise ValueError("Неверное имя записи в истории.")
    return folder / name


def _copy(source, target, digest):
    target.parent.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        path = Path(temp.name)
    try:
        shutil.copyfile(source, path)
        if _digest(path) != digest:
            raise OSError("Запись изменилась во время копирования.")
        path.replace(target)
    finally:
        path.unlink(missing_ok=True)


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _publish(folder, journal):
    for name, digest in journal["write"].items():
        _copy(_blob(digest), _audio(folder, name), digest)
    for name in journal["remove"]:
        _audio(folder, name).unlink(missing_ok=True)
    store.delete(folder / _JOURNAL)


def _documents(name):
    return store.documents(settings.OUT, "*/" + name, readonly=True)


def collect():
    live = {digest for data in _documents(_HISTORY).values() for step in _steps(data)
            for digest in step["target"]["files"].values()}
    for journal in _documents(_JOURNAL).values():
        live.update(journal["write"].values())
    for path in (settings.OUT / ".history").glob("*"):
        if re.fullmatch("[0-9a-f]{64}", path.name) and path.name not in live:
            path.unlink(missing_ok=True)


def recover():
    for path, journal in _documents(_JOURNAL).items():
        _publish(path.parent, journal)
    collect()


def _rows(state):
    return [dict(row, slot=row.get("slot", i)) for i, row in enumerate(state["rows"])]


def _capture(folder, rows, indices, *, save):
    files, manifests, entries = {}, {}, []
    for i in indices:
        row = rows[i]
        entries.append(dict(index=i, row=row, left=rows[i-1]["slot"] if i else None,
                            right=rows[i+1]["slot"] if i+1 < len(rows) else None))
        main = projects.recording(folder, i, row)
        takes = store.get(main.with_suffix(".takes.json"), readonly=True)
        if takes is not None:
            manifests[main.name] = takes
        names = list(takes or [])
        if main.is_file():
            names.append(main.name)
        for name in names:
            path = _audio(folder, name)
            digest = files[name] = _digest(path)
            if save and not _blob(digest).exists():
                _copy(path, _blob(digest), digest)
    return dict(entries=entries, files=files, manifests=manifests)


def _delta(before, after):
    # Меняются только границы затронутого участка базового разбиения.
    result = {k: before[k] for k in _FIELDS if k in before}
    for key in ("rows", "ranges"):
        old = (before.get("normalization") or {}).get(key, [])
        new = (after.get("normalization") or {}).get(key, [])
        if old == new:
            continue
        start = 0
        while start < min(len(old), len(new)) and old[start] == new[start]:
            start += 1
        a, b = len(old), len(new)
        while min(a, b) > start and old[a-1] == new[b-1]:
            a -= 1
            b -= 1
        result[key] = [start, b, old[start:a]]
    return result


def _restore(state, step):
    result = deepcopy(state)
    rows = _rows(result)
    for entry in reversed(step["expected"]["entries"]):
        rows.pop(entry["index"])
    for entry in step["target"]["entries"]:
        rows.insert(entry["index"], entry["row"])
    result["rows"] = rows
    delta = step["delta"]
    for key in _FIELDS:
        result.pop(key, None)
        if key in delta:
            result[key] = delta[key]
    for key in ("rows", "ranges"):
        if key in delta:
            start, end, values = delta[key]
            result["normalization"][key][start:end] = values
    return result


def _retained(folder, after, target, sizes):
    """Поиск записей действующих версий и копий нужен только при превышении квоты."""
    live = set(target["files"].values())
    wanted = set(sizes.values())
    states = _documents("state.json")
    states[folder / "state.json"] = after
    for path, state in states.items():
        if not isinstance(state, dict) or "rows" not in state:
            continue
        manifests = projects.chapter_takes(path.parent, readonly=True)
        files = set()
        for rows in (state["rows"], state.get("checkpoint", [])):
            for i, row in enumerate(rows):
                main = projects.recording(path.parent, i, row)
                files.add(main)
                files.update(_audio(path.parent, name) for name in manifests.get(main, []))
        for file in files:
            if file.parent == folder and file.name in target["files"]:
                continue
            if file.is_file() and file.stat().st_size in wanted:
                live.add(_digest(file))
    return live


def _trim(histories, newest, folder, after, target):
    sizes = {}
    for data in histories.values():
        for step in _steps(data):
            for digest in step["target"]["files"].values():
                if digest not in sizes:
                    sizes[digest] = _blob(digest).stat().st_size
    if sum(sizes.values()) <= MAX_BYTES:
        return
    for digest in _retained(folder, after, target, sizes):
        sizes[digest] = 0
    while True:
        used = {digest for data in histories.values() for step in _steps(data)
                for digest in step["target"]["files"].values()}
        if sum(sizes[d] for d in used) <= MAX_BYTES:
            return
        candidates = [(stack[0]["time"], path, key)
                      for path, data in histories.items() for key in ("undo", "redo")
                      if (stack := data[key]) and stack[0] is not newest]
        if not candidates:
            raise ConfirmationRequired("Для этой операции не хватает места в истории. "
                                       "Продолжить без возможности отмены?")
        _, path, key = min(candidates)
        histories[path][key].pop(0)
        histories[path]["notice"] = "История сокращена из-за ограничения места."


def _save(folder, before, after, data, current, target, newest, *, allow_loss):
    originals = _documents(_HISTORY)
    histories = deepcopy(originals)
    path = folder / _HISTORY
    histories[path] = data
    if len(data["undo"]) > MAX_STEPS:
        data["undo"].pop(0)
        data["notice"] = "История ограничена последними 50 действиями."
    try:
        _trim(histories, newest, folder, after, target)
    except ConfirmationRequired:
        if not allow_loss:
            raise
        histories = dict(originals)
        histories[path] = dict(_empty(), notice="История очищена из-за нехватки места.")

    state = dict(after, version=before["version"] + 1, assembly_stale=True)
    changes = {p: d for p, d in histories.items() if originals.get(p) != d}
    changes[folder / "state.json"] = state
    keep = {projects.recording(folder, i, row).name
            for i, row in enumerate(state.get("checkpoint", []))}
    for name, takes in current["manifests"].items():
        if name in keep:
            keep.update(takes)
    remove = [_audio(folder, name).with_suffix(".takes.json")
              for name in current["manifests"] if name not in target["manifests"] and name not in keep]
    for name, takes in target["manifests"].items():
        changes[_audio(folder, name).with_suffix(".takes.json")] = takes
    journal = dict(write={name: digest for name, digest in target["files"].items()
                          if current["files"].get(name) != digest},
                   remove=sorted(current["files"].keys() - target["files"].keys() - keep))
    if any(journal.values()):
        changes[folder / _JOURNAL] = journal
    store.put_many(changes, remove=remove)
    if any(journal.values()):
        _publish(folder, journal)
    return state


def finish_pending(folder):
    journal = store.get(folder / _JOURNAL, readonly=True)
    if journal:
        _publish(folder, journal)


def commit(folder: Path, before: dict, after: dict, *, allow_loss=False) -> dict:
    finish_pending(folder)
    if projects.load(folder)["version"] != before["version"]:
        raise ValueError("Версия главы изменилась. Обновите главу.")
    data = _read(folder)
    old, new = _rows(before), _rows(after)
    previous = {row["slot"]: row for row in old}
    unchanged = set()
    for row in new:
        prior = previous.get(row["slot"])
        if prior and "origin" not in prior and "origin" in row:
            prior["origin"] = row["origin"]
        if prior == row:
            unchanged.add(row["slot"])
    try:
        current = _capture(folder, old, [i for i, r in enumerate(old) if r["slot"] not in unchanged],
                           save=True)
        target = _capture(folder, new, [i for i, r in enumerate(new) if r["slot"] not in unchanged],
                          save=False)
        step = dict(target=current, expected=target, delta=_delta(before, after), time=time.time_ns())
        data["undo"].append(step)
        data["redo"].clear()
        return _save(folder, before, after, data, current, target, step, allow_loss=allow_loss)
    finally:
        collect()


def move(folder: Path, direction: str, version: int, *, confirmed=False, allow_loss=False) -> dict:
    finish_pending(folder)
    data = _read(folder)
    if direction not in ("undo", "redo") or not data[direction]:
        raise ValueError("Нет доступных действий.")
    before = projects.load(folder)
    if before["version"] != version:
        raise ValueError("Версия главы изменилась. Обновите главу.")
    step = data[direction].pop()
    expected = step["expected"]
    try:
        current = _capture(folder, _rows(before), [e["index"] for e in expected["entries"]],
                           save=True)
        if current != expected and not confirmed:
            raise ConfirmationRequired("Более поздние правки или записи будут заменены. Продолжить?")
        after = _restore(before, step)
        reverse = dict(target=current, expected=step["target"], delta=_delta(before, after),
                       time=time.time_ns())
        data["redo" if direction == "undo" else "undo"].append(reverse)
        return _save(folder, before, after, data, current, step["target"], reverse,
                     allow_loss=allow_loss)
    finally:
        collect()
