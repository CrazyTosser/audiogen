"""Перенос подготовки книги без рабочих записей."""
import json
import re
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from preparation import dictionary
from . import lexicon, library, projects, runtime, settings, store, voice_profiles


def _json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _hash(data):
    return sha256(data).hexdigest()


def inventory(book: str) -> dict:
    path = library.books().get(book)
    if path is None:
        raise ValueError("Книга не найдена.")
    raw = path.read_bytes()
    rules = dictionary(path.with_suffix(".json"), readonly=True)
    cache = library.prepared(raw, rules)
    root = settings.OUT
    folders = {}
    documents = {}
    files = {}
    for key, state in store.documents(root, "*/state.json", readonly=True).items():
        if state.get("book") != book:
            continue
        folder = key.parent
        expected = projects.project_key(path, state["voice"], state["chapter"], rules,
                                        sha256(raw), readonly=True)
        if folder != root / expected or folder.resolve() != root.resolve() / expected:
            raise ValueError("Не удалось подтвердить принадлежность главы книге.")
        folders[folder] = state
        documents.update(store.documents(folder, "*", readonly=True))
        for file in sorted(folder.iterdir()) if folder.exists() else ():
            if file.is_symlink() or not file.is_file():
                raise ValueError("Неизвестный объект в каталоге главы.")
            stat = file.stat()
            files[file] = (stat.st_size, stat.st_mtime_ns)
    cache_docs = store.documents(cache, "*", readonly=True)
    lexicons = lexicon.dictionaries(book, readonly=True)
    def entries(values):
        return sorted((p.relative_to(root).as_posix(), v) for p, v in values.items())

    revision = _hash(_json([book, _hash(raw), rules, lexicons, entries(documents),
                            entries(files), entries(cache_docs)]))
    return dict(book=book, path=path, raw=raw, folders=folders, files=files, rules=rules,
                documents=documents, cache=cache, cache_docs=cache_docs, lexicons=lexicons,
                revision=revision)


def _voices(chapters):
    return {c["voice"] for c in chapters} | {
        r["speaker"] for c in chapters for r in c["rows"] if r.get("speaker")
    }


def snapshot(book: str, options: dict) -> dict:
    with runtime.lock:
        info = inventory(book)
        fields = ("voice", "chapter", "normalization", "deletedOrigins", "_manual_layout", "rows")
        chapters = [{k: state[k] for k in fields if k in state}
                    for state in info["folders"].values()]
        for chapter in chapters:
            for row in chapter["rows"]:
                for key in ("audio", "takes", "takeInfo", "slot"):
                    row.pop(key, None)
        files = {"source.fb2": info["raw"]}
        profiles = {}
        for voice in sorted(_voices(chapters)):
            if not voice_profiles.is_designed(voice):
                continue
            path, _ = voice_profiles.resolve(voice)
            profile = store.profile(voice)
            data = path.read_bytes()
            if _hash(data) != profile["sha256"]:
                raise ValueError("Эталон голоса изменён.")
            files[f"voices/{voice}/reference.wav"] = data
            profiles[voice] = {k: v for k, v in profile.items()
                               if k not in ("name_key", "wav_path", "variant_id")}
        cache = {p.name: data for p, data in info["cache_docs"].items()
                 if re.fullmatch(r"[1-9]\d*\.(json|source)", p.name)}
        project = dict(book=book, chapters=chapters, profiles=profiles, rules=info["rules"],
                       options=options, lexicons=info["lexicons"], cache=cache)
        files["project.json"] = _json(project)
        return dict(files=files, revision=info["revision"], preparation=info["cache"].name)


def export_project(snapshot: dict, target: Path) -> str:
    files = snapshot["files"]
    checksums = {name: _hash(data) for name, data in files.items()}
    manifest = dict(version=1, revision=snapshot["revision"],
                    preparation=snapshot["preparation"], sha256=checksums)
    with ZipFile(target, "w", ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", _json(manifest))
        for name, data in files.items():
            archive.writestr(name, data)
    with ZipFile(target) as archive:
        if json.loads(archive.read("manifest.json")) != manifest or any(
            _hash(archive.read(name)) != digest for name, digest in checksums.items()
        ):
            raise ValueError("Ошибка проверки архива.")
    return snapshot["revision"]
