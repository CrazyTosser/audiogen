"""Сравнение фрагментов без доступа к проектам на диске."""

from collections import Counter
from copy import deepcopy
from itertools import groupby

from prosody import plain


def _signature(rows):
    return [
        (r["text"], r.get("spoken", r["text"]), r["gap"], bool(r.get("scene_after")))
        for r in rows
    ]


def _base(state):
    size = len(state["rows"])
    saved = state.get("normalization") or {}
    rows = saved.get("rows") or []
    ranges = saved.get("ranges") or []
    if len(rows) != size:
        return [None] * size, [None] * size
    return rows, ranges if len(ranges) == size else [None] * size


def _blocks(numbers):
    pos = 0
    for number, group in groupby(numbers):
        end = pos + sum(1 for _ in group)
        yield number, (pos, end)
        pos = end


def _regions(old, new):
    # Не разделяем участки по недостоверным или устаревшим привязкам.
    if any(n is None for n in old + new) or old != sorted(old) or new != sorted(new):
        yield 0, len(old), 0, len(new)
        return
    left, right = dict(_blocks(old)), dict(_blocks(new))
    i = j = 0
    for block in sorted(left.keys() & right.keys()):
        start, end = left[block]
        new_start, new_end = right[block]
        if i < start or j < new_start:
            yield i, start, j, new_start
        yield start, end, new_start, new_end
        i, j = end, new_end
    if i < len(old) or j < len(new):
        yield i, len(old), j, len(new)


def _spans(old, new):
    # При полном совпадении последовательностей сохраняем и повторы.
    # Изменившаяся пауза не должна приводить к замене соседних записей.
    if old == new:
        for i in range(len(old)):
            yield i, i + 1, i, i + 1
        return
    # Якорь должен быть уникален с обеих сторон и не пересекать другие якоря.
    count = Counter(old)
    freq = Counter(new)
    index = {text: i for i, text in enumerate(new) if freq[text] == 1}
    pairs = [(i, index[t]) for i, t in enumerate(old) if count[t] == 1 and t in index]
    minimum = len(new)
    candidates = set()
    for i, j in reversed(pairs):
        if j < minimum:
            candidates.add(i)
            minimum = j
    a = b = 0
    maximum = -1
    for i, j in pairs:
        if i in candidates and j > maximum:
            if a < i or b < j:
                yield a, i, b, j
            yield i, i + 1, j, j + 1
            a, b = i + 1, j + 1
        maximum = max(maximum, j)
    if a < len(old) or b < len(new):
        yield a, len(old), b, len(new)


def _manual_base(state):
    """Идентификаторы origin нумеруют исходные строки до склейки."""
    saved = state.get("normalization") or {}
    base, ranges = [], []
    blocks = saved.get("ranges") or []
    for i, row in enumerate(saved.get("rows", [])):
        if not row:
            return [], []
        parts = row.get("parts", [row])
        base.extend(parts)
        ranges.extend([blocks[i] if i < len(blocks) else None] * len(parts))
    return base, ranges


def _manual_regions(work, base, old_ranges, fresh, ranges):
    # Граница внутри склейки не годится для независимого применения.
    inside = {n for row in work if row["origin"]
              for n in range(row["origin"][0] + 1, row["origin"][-1] + 1)}
    pending = None
    for a, end, b, stop in _regions(old_ranges, ranges):
        old = [r["text"] for r in base[a:end]]
        new = [r["text"] for r in fresh[b:stop]]
        for x, y, u, v in _spans(old, new):
            if pending is None:
                pending = a + x, b + u
            if a + y not in inside:
                yield pending[0], a + y, pending[1], b + v
                pending = None


def _manual_changes(state, fresh, ranges):
    work = state["rows"]
    base, blocks = _manual_base(state)
    deleted = set(state.get("deletedOrigins", []))
    known = {n for row in work for n in row.get("origin", [])}
    if (not base or known | deleted != set(range(len(base))) or known & deleted
            or any("origin" not in row for row in work)):
        # Не приписываем старым проектам утраченную привязку.
        if _signature(work) == _signature(fresh):
            return []
        return [dict(id="0", kind="unknown", selected=False, start=0, end=len(work),
                     freshStart=0, freshEnd=len(fresh), before=None, working=work,
                     fresh=fresh, ranges=ranges, resetOrigins=True)]
    changes = []
    pos = 0
    for a, end, b, stop in _manual_regions(work, base, blocks, fresh, ranges):
        while pos < len(work) and not work[pos]["origin"]:
            pos += 1
        i = j = pos
        while pos < len(work):
            ids = work[pos]["origin"]
            if ids and ids[0] >= end:
                break
            pos += 1
            if ids:
                j = pos
        before, current, update = base[a:end], work[i:j], fresh[b:stop]
        if _signature(update) in (_signature(before), _signature(current)):
            continue
        if _signature(current) != _signature(before) or deleted.intersection(range(a, end)):
            kind = "conflict"
        elif len(current) == len(update) == 1:
            kind = "replace"
        else:
            kind = "structure"
        changes.append(dict(
            id=str(len(changes)), kind=kind, selected=kind == "replace",
            start=i, end=j, freshStart=b, freshEnd=stop, sourceStart=a, sourceEnd=end,
            before=before, working=current, fresh=update, ranges=ranges[b:stop],
            previous=work[i - 1]["text"] if i else "",
            next=work[j]["text"] if j < len(work) else "",
        ))
    return changes


def _rebind(result, change, count):
    """Сдвигаем ссылки после замены диапазона исходных строк, включая места вставок."""
    a, end = change["sourceStart"], change["sourceEnd"]
    ids = list(range(a, a + count))
    delta = count - (end - a)

    def remap(numbers):
        new = []
        for n in numbers:
            if n < a:
                new.append(n)
            elif n >= end:
                new.append(n + delta)
            else:
                new.extend(ids)
        return list(dict.fromkeys(new))

    excluded = [n for n in result.get("deletedOrigins", []) if not a <= n < end]
    result["deletedOrigins"] = remap(excluded)
    start, stop = change["start"], change["end"]
    for i, row in enumerate(result["rows"]):
        if not start <= i < stop:
            row["origin"] = remap(row["origin"])
        if "between" in row:
            row["between"] = [remap(side) if side else side for side in row["between"]]
    return ids


def compare(state: dict, fresh: list, ranges: list | None) -> list[dict]:
    working = state["rows"]
    base, old_ranges = _base(state)
    complete = all(base)
    ranges = ranges or [None] * len(fresh)
    if state.get("_manual_layout") or any("origin" in row for row in working):
        return _manual_changes(state, fresh, ranges)
    changes = []
    for a, end, b, stop in _regions(old_ranges, ranges):
        # У объединённой строки нет единственной исходной реплики.
        old = [
            None if "parts" in (base[i] or {}) else (base[i] or working[i])["text"]
            for i in range(a, end)
        ]
        new = [r["text"] for r in fresh[b:stop]]
        for x, y, u, v in _spans(old, new):
            i, j, k, m = a + x, a + y, b + u, b + v
            rows = working[i:j]
            update = fresh[k:m]
            current, proposed = _signature(rows), _signature(update)
            if current == proposed:
                continue
            before = None
            if complete or (rows and all(base[i:j])):
                before = [part for row in base[i:j] for part in row.get("parts", [row])]
                if _signature(before) == proposed:
                    continue
            if before is None:
                kind = "unknown"
            elif _signature(before) != current:
                kind = "conflict"
            elif len(rows) == len(update) == 1:
                kind = "replace"
            else:
                kind = "structure"
            changes.append(dict(
                id=str(len(changes)), kind=kind, selected=kind == "replace",
                start=i, end=j, freshStart=k, freshEnd=m,
                before=before, working=rows, fresh=update, ranges=ranges[k:m],
                previous=working[i - 1]["text"] if i else "",
                next=working[j]["text"] if j < len(working) else "",
            ))
    return changes


def _edit(rows, texts):
    if not rows or not isinstance(texts, list) or len(texts) != len(rows):
        raise ValueError("Сохраните разбиение рабочей версии.")
    for row, text in zip(rows, texts):
        if not (isinstance(text, str) and plain(text).strip() and len(text) <= 240
                and type(row["gap"]) is int and 0 <= row["gap"] <= 10000):
            raise ValueError("Введите от 1 до 240 символов и паузу от 0 до 10000 мс.")
        if row["text"] != text:
            row["text"] = text
            row.pop("spoken", None)


def resolve(state: dict, changes: list, choices: dict) -> dict:
    if not isinstance(choices, dict) or choices.keys() - {c["id"] for c in changes}:
        raise ValueError("Неизвестный участок нормализации.")
    result = deepcopy(state)
    rows = result["rows"]
    for i, row in enumerate(rows):
        row.setdefault("slot", i)
    manual = any("sourceStart" in change for change in changes)
    base, ranges = _manual_base(result) if manual else _base(result)
    for change in reversed(changes):
        choice = choices.get(change["id"], {"mode": "keep"})
        if not isinstance(choice, dict):
            raise ValueError("Некорректный выбор.")
        mode = choice.get("mode")
        keys = {"mode", "texts"} if mode == "edit" else {"mode"}
        if mode not in ("replace", "edit", "keep") or choice.keys() != keys:
            raise ValueError("Некорректный выбор.")
        if mode == "keep":
            continue
        span = slice(change["start"], change["end"])
        current = rows[span]
        fresh = deepcopy(change["fresh"])
        if manual:
            source = slice(change["sourceStart"], change["sourceEnd"])
            ids = _rebind(result, change, len(fresh))
            base[source] = fresh
            ranges[source] = change["ranges"]
            result["_manual_layout"] = True
            if mode == "edit":
                _edit(current, choice["texts"])
                for row in current:
                    row["origin"] = ids
            elif len(current) == len(fresh) == 1:
                row = current[0]
                row.pop("spoken", None)
                row.pop("scene_after", None)
                row.update(fresh[0], origin=ids)
            else:
                result.setdefault("_replaced_slots", []).extend(r["slot"] for r in current)
                rows[span] = [dict(row, origin=[n]) for row, n in zip(fresh, ids)]
            continue
        if change.get("resetOrigins"):
            result.pop("_manual_layout", None)
            result.pop("deletedOrigins", None)
            for row in current:
                row.pop("origin", None)
                row.pop("between", None)
        if mode == "edit":
            _edit(current, choice["texts"])
            if len(current) != len(fresh):
                # Сохраняем полную машинную версию, не меняя рабочее разбиение.
                base[span] = [
                    {"parts": fresh if not i else []} for i in range(len(current))
                ]
                ranges[span] = [None] * len(current)
                continue
        elif len(current) == len(fresh) == 1:
            row = current[0]
            row.pop("spoken", None)
            row.pop("scene_after", None)
            row.update(fresh[0])
        else:
            if current and fresh:
                result.setdefault("_replaced_slots", []).extend(r["slot"] for r in current)
            rows[span] = deepcopy(fresh)
        base[span] = fresh
        ranges[span] = change["ranges"]
    if not rows:
        raise ValueError("В главе не останется текста для озвучки.")
    rows[-1]["gap"] = 0
    result.setdefault("normalization", {}).update(rows=base, ranges=ranges)
    return result
