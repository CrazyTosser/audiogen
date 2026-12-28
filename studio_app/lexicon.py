import re
from hashlib import sha256

from . import settings, store
from prosody import plain


def accent_file(book):
    name = "global" if book is None else sha256(book.encode()).hexdigest()
    return settings.OUT / "accents" / (name + ".json")


def lexicon(book, *, readonly=False):
    path = accent_file(book)
    raw = store.get(path, readonly=readonly)
    if raw is None:
        return {
            "stress": {},
            "pronunciation": {"солнце": "со́нце"} if book is None else {},
        }
    # Older book dictionaries were flat word -> stressed word maps.
    return raw if "stress" in raw else {"stress": raw, "pronunciation": {}}


def dictionaries(book, *, readonly=False):
    return {"global": lexicon(None, readonly=readonly), "book": lexicon(book, readonly=readonly)}


def apply_accents(state, *, readonly=False):
    rules = dictionaries(state["book"], readonly=readonly)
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
        spoken = (
            re.sub(r"(?<!\w)[а-яёА-ЯЁ\u0301\u0341]+(?!\w)", mark, text)
            if words
            else text
        )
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
            if len(value) > 100 or not re.fullmatch(
                r"[а-яё]*[аеёиоуыэюя]\u0301[а-яё]*", value, re.I
            ):
                raise ValueError("Введите одно слово с ударением, например Кэ́мбридж.")
            key = plain(value).lower()
        else:
            key = data.get("source", "").strip().lower()
            if not re.fullmatch(r"[а-яё]{1,100}", key):
                raise ValueError("Введите исходное слово без ударения.")
            if (
                len(value) > 100
                or not re.fullmatch(r"[а-яё]+(?:[- ][а-яё]+)*", plain(value), re.I)
                or re.search(r"(?<![аеёиоуыэюя])\u0301", value, re.I)
            ):
                raise ValueError(
                    "Введите произношение русскими буквами, например со́нце."
                )
        words[key] = value
    elif not old:
        raise ValueError("Введите слово.")
    store.put(accent_file(book), rules)
