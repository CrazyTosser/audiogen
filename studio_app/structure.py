"""Правки структуры без доступа к хранилищу и аудио."""

from copy import deepcopy
from unicodedata import combining

from prosody import DEFAULTS, fragment_pause, plain


def _text(value):
    if not isinstance(value, str) or not plain(value).strip() or len(value) > 240:
        raise ValueError("Введите от 1 до 240 символов.")
    return value.strip()


def _split(text, offset):
    if type(offset) is int and offset > 0:
        for i, char in enumerate(text):
            if offset == 0 and not combining(char):
                return _text(text[:i]), _text(text[i:])
            offset -= 2 if ord(char) > 0xFFFF else 1
    raise ValueError("Поставьте курсор между символами внутри фрагмента.")


def _merge(group):
    texts = [row["text"].strip() for row in group]
    for i, following in enumerate(texts[1:]):
        if texts[i][-1].isalnum() and following[0].isupper():
            texts[i] += "."
    text = " ".join(texts)
    if len(text) > 240:
        raise ValueError(f"После объединения {len(text)} символов. Максимум 240.")
    merged = dict(group[-1], text=text, speaker=group[0].get("speaker", ""))
    merged.pop("spoken", None)
    merged["slot"] = group[0]["slot"]
    if all("origin" in row for row in group):
        merged["origin"] = list(dict.fromkeys(n for row in group for n in row["origin"]))
        if merged["origin"]:
            merged.pop("between", None)
    else:
        merged.pop("origin", None)
    return merged


def edit_rows(rows: list[dict], command: dict) -> list[dict]:
    if not isinstance(command, dict):
        raise ValueError("Неизвестная операция.")
    kind, indices = command.get("kind"), command.get("indices")
    if (not isinstance(indices, list) or not indices
            or any(type(i) is not int or not 0 <= i < len(rows) for i in indices)
            or len(set(indices)) != len(indices)):
        raise ValueError("Выберите фрагменты главы.")
    result = deepcopy(rows)
    for i, row in enumerate(result):
        row.setdefault("slot", i)
    i = indices[0]
    row = result[i]
    if kind == "delete":
        removed = set(indices)
        if len(removed) == len(rows):
            raise ValueError("В главе должен остаться хотя бы один фрагмент.")
        kept = []
        for j, current in enumerate(result):
            if j not in removed:
                kept.append(current)
            elif kept and current.get("scene_after"):
                kept[-1]["scene_after"] = True
                kept[-1]["gap"] = max(kept[-1]["gap"], DEFAULTS["scene"])
        result = kept
    elif kind == "merge":
        if len(indices) < 2 or indices != list(range(i, i + len(indices))):
            raise ValueError("Выберите соседние фрагменты.")
        span = slice(i, i + len(indices))
        result[span] = [_merge(result[span])]
    elif len(indices) != 1:
        raise ValueError("Выберите один фрагмент.")
    elif kind == "split":
        left, right = _split(row["text"], command.get("offset"))
        row.pop("slot")
        row.pop("spoken", None)
        first = dict(row, text=left, gap=DEFAULTS[fragment_pause(left)])
        first.pop("scene_after", None)
        row["text"] = right
        result.insert(i, first)
    elif kind in ("insert", "duplicate"):
        duplicate = kind == "duplicate"
        side = "after" if duplicate else command.get("side")
        if side not in ("before", "after"):
            raise ValueError("Укажите место вставки.")
        pos = i + (side == "after")
        text = row["text"] if duplicate else _text(command.get("text"))
        gap = row["gap"] if duplicate else DEFAULTS[fragment_pause(text)]
        between = [result[pos-1].get("origin") if pos else None,
                   result[pos].get("origin") if pos < len(rows) else None]
        result.insert(pos, dict(text=text, speaker=row.get("speaker", ""), gap=gap,
                                origin=[], between=between))
    else:
        raise ValueError("Неизвестная операция.")
    result[-1]["gap"] = 0
    result[-1].pop("scene_after", None)
    return result


def edit_state(state, command):
    result = deepcopy(state)
    rows = result["rows"]
    base = result.get("normalization") or {}
    aligned = not result.get("_manual_layout") and len(base.get("rows", [])) == len(rows)
    if aligned and not any("origin" in row for row in rows):
        for i, original in enumerate(base["rows"]):
            if original and "parts" not in original:
                rows[i]["origin"] = [i]
    updated = edit_rows(rows, command)
    if command["kind"] == "delete":
        excluded = set(result.get("deletedOrigins", []))
        excluded.update(n for i in command["indices"] for n in rows[i].get("origin", []))
        excluded.difference_update(n for row in updated for n in row.get("origin", []))
        result["deletedOrigins"] = sorted(excluded)
    if command["kind"] != "merge":
        result["_manual_layout"] = True
    elif aligned:
        indices = command["indices"]
        span = slice(indices[0], indices[-1] + 1)
        group = base["rows"][span]
        parts = [part for row in group if row for part in row.get("parts", [row])]
        base["rows"][span] = [{"parts": parts} if all(group) else None]
        if base.get("ranges"):
            base["ranges"][span] = [None]
    result["rows"] = updated
    return result
