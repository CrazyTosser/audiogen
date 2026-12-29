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


def chapter_takes(folder, *, readonly=False):
    return {
        path.with_suffix("").with_suffix(".wav"): takes
        for path, takes in store.documents(folder, "*.takes.json", readonly=readonly).items()
    }


def compiled_available(folder, state):
    return not state.get("assembly_stale") and (folder / "chapter.wav").is_file()


def audio_impact(folder, old, proposed, *, structural=False):
    """Plan a change without touching audio, take manifests or the saved project."""
    from . import history

    rows = [row.copy() for row in proposed["rows"]]
    state = dict(proposed, rows=rows)
    replaced = set(state.pop("_replaced_slots", ()))
    previous = {row.get("slot", i): row for i, row in enumerate(old["rows"])}
    manifests = chapter_takes(folder, readonly=True)

    # Never recycle a slot with an old WAV, pending takes or a saved checkpoint.
    reserved = set(previous)
    reserved.update(history.reserved_slots(folder))
    reserved.update(row.get("slot", i) for i, row in enumerate(old.get("checkpoint", [])))
    for path in [*folder.glob("*.wav"), *manifests]:
        match = re.match(r"([0-9]+)-", path.name)
        if match:
            reserved.add(int(match[1]))
    next_slot = max(reserved, default=-1) + 1

    changed = []
    for row in rows:
        prior = previous.get(row.get("slot"))
        if not structural:
            if prior is None:
                row.pop("speaker", None)
            elif prior.get("speaker"):
                row["speaker"] = prior["speaker"]
        if prior is None or any(prior.get(k) != row.get(k) for k in ("text", "spoken")):
            changed.append(row)
    if changed:
        apply_accents(dict(book=old["book"], rows=changed), readonly=True)

    def recorded(slot):
        path = recording(folder, slot, previous[slot])
        return path.is_file() or bool(manifests.get(path))

    warnings = []
    if any(previous[slot].get("speaker") for slot in replaced):
        warnings.append("При изменении разбиения индивидуальные голоса заменятся голосом главы.")
    rerecord = sum(recorded(slot) for slot in replaced)
    missing = 0
    for row in rows:
        slot = row.get("slot")
        if slot is not None:
            prior = previous[slot]
            if recording(folder, slot, row) == recording(folder, slot, prior):
                continue
        if slot is not None and recorded(slot):
            rerecord += 1
        else:
            missing += 1
        row["slot"] = next_slot
        next_slot += 1

    def signature(items):
        return [
            (recording(folder, i, row), row["gap"], row.get("scene_after", False))
            for i, row in enumerate(items)
        ]

    stale = signature(rows) != signature(old["rows"])
    if stale:
        state["assembly_stale"] = True
    return dict(
        state=state,
        rerecord=rerecord,
        missing=missing,
        rebuild=int(stale and compiled_available(folder, old)),
        warnings=warnings,
    )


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
    from . import history

    manifests = chapter_takes(folder)
    rows = [
        dict(
            {k: v for k, v in row.items() if not k.startswith("_")},
            audio=path.name if path.exists() else None,
            takes=list(takes),
            takeInfo=takes if isinstance(takes, dict) else {},
        )
        for i, row in enumerate(state["rows"])
        for path in [recording(folder, i, row)]
        for takes in [manifests.get(path, [])]
    ]
    public = {
        k: v
        for k, v in state.items()
        if k not in ("checkpoint", "normalization", "assembly_stale") and not k.startswith("_")
    }
    rules = dictionaries(state["book"])
    return dict(
        public,
        **history.summary(folder),
        lexicons=rules,
        accents=list(rules["book"]["stress"].values()),
        saved="checkpoint" in state,
        rows=rows,
        id=folder.name,
        active=folder.name in runtime.busy,
        assembly=runtime.batches.get(folder.name, {}).get("assembly"),
        jobs=runtime.progress.get(folder.name, {}).copy(),
        error=runtime.errors.get(folder.name),
        compiled=compiled_available(folder, state),
    )


def open_chapter(data):
    book = books()[data["book"]]
    voice = data["voice"]
    n = data["chapter"]
    if voice not in settings.VOICES or type(n) is not int or n < 1:
        raise ValueError("Неверная глава или голос")
    rules = dictionary(book.with_suffix(".json"))
    raw = book.read_bytes()
    metadata = {}
    return chapter_state(
        book, voice, n, rules, sha256(raw),
        lambda: normalized_rows(book, raw, rules, n, metadata=metadata), metadata
    )


def project_key(book, voice, n, rules, digest, *, readonly=False):
    hasher = digest.copy()
    hasher.update(repr((voice, n, rules)).encode())
    legacy = hasher.hexdigest()[:24]
    # Keep existing projects accessible only to their original book.
    folder = settings.OUT / legacy
    legacy_state = store.get(folder / "state.json", readonly=readonly)
    if legacy_state is not None and legacy_state.get("book", book.name) == book.name:
        return legacy
    hasher.update(b"\0" + book.name.encode())
    return hasher.hexdigest()[:24]


class EmptyChapter(ValueError):
    pass


def chapter_state(book, voice, n, rules, digest, prepare, metadata=None):
    with runtime.lock:
        key = project_key(book, voice, n, rules, digest)
        folder = settings.OUT / key
        state = store.get(folder / "state.json")
        if state is None:
            rows = prepare()
            if not rows:
                raise EmptyChapter("В главе нет текста для озвучки")
            folder.mkdir(parents=True, exist_ok=True)
            base = dict(metadata or {}, rows=[row.copy() for row in rows])
            state = dict(rows=rows, voice=voice, version=0, normalization=base)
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
