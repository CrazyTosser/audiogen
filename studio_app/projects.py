import re
from hashlib import sha256

from . import runtime
from . import settings, store
from .lexicon import apply_accents, dictionaries
from .library import books, normalized_rows
from neural import log
from preparation import dictionary
from prosody import plain


def load(folder):
    state = store.get(folder / "state.json")
    if state is None:
        raise FileNotFoundError(f"Данные главы {folder.name} не найдены")
    return state


def save(folder, state):
    store.put(folder / "state.json", state)
    log.debug("state.saved id=%s version=%s", folder.name, state["version"])


def recording(folder, i, row):
    slot = row.get("slot", i)
    # Keep the original cache key for rows using the chapter voice.
    identity = row.get("spoken", row["text"]).encode()
    if row.get("speaker"):
        identity += b"\0" + row["speaker"].encode()
    return folder / f"{slot}-{sha256(identity).hexdigest()[:20]}.wav"


def alternatives(path):
    return store.get(path.with_suffix(".takes.json"), [])


def chapter_takes(folder):
    return {
        path.with_suffix("").with_suffix(".wav"): takes
        for path, takes in store.documents(folder, "*.takes.json").items()
    }


def clear_audio(folder, slot=None, keep=None):
    for manifest in store.paths(
        folder, "*.takes.json" if slot is None else f"{slot}-*.takes.json"
    ):
        store.delete(manifest)
    removed = 0
    for path in folder.glob("*.wav" if slot is None else f"{slot}-*.wav"):
        if path == keep or not re.fullmatch(
            r"(chapter|assembly|[0-9]+-[a-f0-9]{20})[.]wav", path.name
        ):
            continue
        path.unlink()
        removed += 1
    log.debug("audio.cleanup id=%s slot=%s removed=%d", folder.name, slot, removed)


def view(folder, state):
    manifests = chapter_takes(folder)
    rows = [
        dict(
            row,
            audio=path.name if path.exists() else None,
            takes=list(takes),
            takeInfo=takes if isinstance(takes, dict) else {},
        )
        for i, row in enumerate(state["rows"])
        for path in [recording(folder, i, row)]
        for takes in [manifests.get(path, [])]
    ]
    public = {
        k: v for k, v in state.items() if k != "checkpoint" and not k.startswith("_")
    }
    rules = dictionaries(state["book"])
    return dict(
        public,
        lexicons=rules,
        accents=list(rules["book"]["stress"].values()),
        saved="checkpoint" in state,
        rows=rows,
        id=folder.name,
        active=folder.name in runtime.busy,
        assembly=runtime.batches.get(folder.name, {}).get("assembly"),
        jobs=runtime.progress.get(folder.name, {}).copy(),
        error=runtime.errors.get(folder.name),
        compiled=(folder / "chapter.wav").exists(),
    )


def open_chapter(data):
    book = books()[data["book"]]
    voice = data["voice"]
    n = data["chapter"]
    if voice not in settings.VOICES or type(n) is not int or n < 1:
        raise ValueError("Неверная глава или голос")
    rules = dictionary(book.with_suffix(".json"))
    raw = book.read_bytes()
    return chapter_state(
        book, voice, n, rules, sha256(raw), lambda: normalized_rows(book, raw, rules, n)
    )


def project_key(book, voice, n, rules, digest):
    hasher = digest.copy()
    hasher.update(repr((voice, n, rules)).encode())
    legacy = hasher.hexdigest()[:24]
    # Keep existing projects accessible only to their original book.
    folder = settings.OUT / legacy
    legacy_state = store.get(folder / "state.json")
    if legacy_state is not None and legacy_state.get("book", book.name) == book.name:
        return legacy
    hasher.update(b"\0" + book.name.encode())
    return hasher.hexdigest()[:24]


class EmptyChapter(ValueError):
    pass


def chapter_state(book, voice, n, rules, digest, prepare):
    with runtime.lock:
        key = project_key(book, voice, n, rules, digest)
        folder = settings.OUT / key
        state = store.get(folder / "state.json")
        if state is None:
            rows = prepare()
            if not rows:
                raise EmptyChapter("В главе нет текста для озвучки")
            folder.mkdir(parents=True, exist_ok=True)
            state = dict(rows=rows, voice=voice, version=0)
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
        if key not in runtime.busy and apply_accents(state):
            (folder / "chapter.wav").unlink(missing_ok=True)
            state["version"] += 1
            save(folder, state)
        return view(folder, state)
