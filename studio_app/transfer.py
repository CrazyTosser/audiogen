"""Перенос подготовки книги без рабочих записей."""
import io
import json
import os
import tempfile
import uuid
import zlib
from xml.etree.ElementTree import ParseError
import re
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from audiogen import chapters as sections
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


def _voices(chapters, options):
    return ({options["voice"]} if options.get("voice") else set()) | {c["voice"] for c in chapters} | {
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
        for voice in sorted(_voices(chapters, options)):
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


MAX_BYTES = 1024**3
MAX_FILES = 4096
_REFERENCE = r"voices/(design_[a-f0-9]{32})/reference\.wav"
_JOURNAL = "import-pending.json"


def _require(valid):
    if not valid:
        raise ValueError("Повреждён проект или нарушен формат архива.")


def _mapping(data):
    _require(isinstance(data, dict) and all(k.strip() and isinstance(v, str) and v.strip()
                                           for k, v in data.items()))


def _validate_rows(rows):
    _require(isinstance(rows, list))
    for row in rows:
        _require(isinstance(row, dict) and isinstance(row["text"], str)
                 and row["text"].strip() and len(row["text"]) <= 240
                 and type(row["gap"]) is int and 0 <= row["gap"] <= 10000
                 and not {"slot", "takes", "audio", "takeInfo"}.intersection(row)
                 and isinstance(row.get("speaker", ""), str))
        _require(all(type(i) is int and i >= 0 for i in row.get("origin", [])))


def _validate(project, paths, count):
    library.validate_name(project["book"])
    _mapping(project["rules"])
    for scope in ("book", "global"):
        for section in ("stress", "pronunciation"):
            _mapping(project["lexicons"][scope][section])
    options = project["options"]
    _require(isinstance(options, dict) and options.keys() <= {
        "voice", "chapter", "profile", "engine", "mixedTakes", "takeCount", "continuous", "takes"
    })
    for name, value in project["cache"].items():
        _require(re.fullmatch(r"[1-9]\d*\.(json|source)", name) and int(name.split(".")[0]) <= count)
        if name.endswith(".json"):
            _validate_rows(value)
        else:
            _require(isinstance(value, dict))
    seen = set()
    for chapter in project["chapters"]:
        number = chapter["chapter"]
        _require(chapter.keys() <= {"voice", "chapter", "normalization", "deletedOrigins",
                                    "_manual_layout", "rows"})
        key = (chapter["voice"], number)
        _require(type(number) is int and 1 <= number <= count and key not in seen and chapter["rows"])
        seen.add(key)
        _validate_rows(chapter["rows"])
        base = chapter.get("normalization") or {}
        for row in base.get("rows", []):
            if row:
                _validate_rows(row.get("parts", [row]))
    voices = _voices(project["chapters"], options)
    profiles = project["profiles"]
    builtins = set(store.catalog("windows", readonly=True)) | set(store.catalog("qwen", readonly=True))
    _require(voices - builtins == set(profiles))
    _require(set(paths) == {"manifest.json", "project.json", "source.fb2"} |
             {f"voices/{v}/reference.wav" for v in profiles})
    for voice, profile in profiles.items():
        path = paths[f"voices/{voice}/reference.wav"]
        _require(profile["id"] == voice and len(profile["name"].strip()) <= 60
                 and profile["sha256"] == voice_profiles._checksum(path))
        _mapping({k: profile[k] for k in ("name", "ref_text")})
        voice_profiles._validate_wav(path)


def _unpack(source, temp):
    paths, hashes = {}, {}
    total = 0
    try:
        with ZipFile(source) as archive:
            items = archive.infolist()
            _require(len(items) <= MAX_FILES and sum(i.file_size for i in items) <= MAX_BYTES)
            for i, item in enumerate(items):
                name = item.orig_filename
                _require(name in {"manifest.json", "project.json", "source.fb2"}
                         or re.fullmatch(_REFERENCE, name))
                _require(name not in paths and (item.external_attr >> 16) & 0o170000 in (0, 0o100000)
                         and not item.flag_bits & 1)
                limit = library.MAX_BOOK if name == "source.fb2" else MAX_BYTES
                _require(0 < item.file_size <= limit)
                target = Path(temp) / str(i)
                digest = sha256()
                with archive.open(item) as stream, target.open("xb") as out:
                    while chunk := stream.read(1024 * 1024):
                        total += len(chunk)
                        _require(total <= MAX_BYTES and out.tell() + len(chunk) <= limit)
                        digest.update(chunk)
                        out.write(chunk)
                    _require(out.tell() == item.file_size)
                paths[name] = target
                if name != "manifest.json":
                    hashes[name] = digest.hexdigest()
        manifest = json.loads(paths["manifest.json"].read_bytes())
        if manifest["version"] != 1 or type(manifest["version"]) is not int:
            raise ValueError("Версия архива не поддерживается.")
        _require(hashes == manifest["sha256"])
        raw = paths["source.fb2"].read_bytes()
        _require(b"<!ENTITY" not in raw.replace(b"\0", b""))
        count = sum(1 for _ in sections(io.BytesIO(raw)))
        _require(count > 0)
        project = json.loads(paths["project.json"].read_bytes())
        _validate(project, paths, count)
        return manifest, project, paths
    except (BadZipFile, ParseError, LookupError, EOFError, TypeError, AttributeError,
            RecursionError, NotImplementedError, zlib.error, json.JSONDecodeError) as exc:
        raise ValueError("Не удалось прочитать архив проекта.") from exc


def inspect_archive(source: Path) -> dict:
    with tempfile.TemporaryDirectory() as temp:
        manifest, project, _ = _unpack(source, temp)
        return dict(manifest=manifest, project=project)


def _profiles(project, paths):
    existing = [store.profile(v) for v in store.designed_catalog(readonly=True)]
    names = {p["name_key"] for p in existing}
    for engine in ("windows", "qwen"):
        catalog = store.catalog(engine, readonly=True)
        names.update(n.casefold() for n in (*catalog, *catalog.values()))
    mapping, profiles, files = {}, [], {}
    for voice, profile in project["profiles"].items():
        match = next((p for p in existing if p["sha256"] == profile["sha256"]
                      and p["ref_text"] == profile["ref_text"]), None)
        if match:
            voice_profiles.resolve(match["id"])
            mapping[voice] = match["id"]
            continue
        name = profile["name"].strip()
        n = 2
        while name.casefold() in names:
            suffix = f" ({n})"
            name = profile["name"][:60-len(suffix)] + suffix
            n += 1
        names.add(name.casefold())
        new = mapping[voice] = "design_" + uuid.uuid4().hex
        relative = f"voices/{new}/reference.wav"
        profiles.append(dict(profile, id=new, name=name, name_key=name.casefold(),
                             wav_path=relative, variant_id=_hash(new.encode())))
        files[settings.OUT / relative] = paths[f"voices/{voice}/reference.wav"]
    return mapping, profiles, files


def _commit_import(entries, profiles, remove):
    root = settings.OUT
    with store._transaction(root, True) as db:
        for schema in ("main", "mirror"):
            db.executemany(f"DELETE FROM {schema}.documents WHERE key=?",
                           [(store._key(root, p),) for p in remove])
            db.executemany(f"INSERT OR REPLACE INTO {schema}.documents VALUES (?,?)",
                           [(store._key(root, p), _json(v).decode()) for p, v in entries.items()])
            db.executemany(f"INSERT INTO {schema}.designed_voices VALUES "
                           "(:id,:name,:name_key,:description,:ref_text,:wav_path,:sha256,"
                           ":design_revision,:base_revision,:created_at,:variant_id)", profiles)


def recover():
    marker = settings.OUT / _JOURNAL
    journal = store.get(marker, readonly=True)
    if journal is None:
        return
    for target, stage in journal:
        path, tmp = Path(target), Path(stage)
        if tmp.is_file() and path.is_file() and path.samefile(tmp):
            path.unlink()
        tmp.unlink(missing_ok=True)
        if path.parent.name.startswith("design_") and path.parent.is_dir() and not any(path.parent.iterdir()):
            path.parent.rmdir()
    store.delete(marker)


def _publish(files, entries, profiles, remove):
    import shutil

    marker = settings.OUT / _JOURNAL
    stages = {}
    try:
        for target, source in files.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
                stages[target] = Path(tmp.name)
                with source.open("rb") as stream:
                    shutil.copyfileobj(stream, tmp)
        store.put(marker, [(str(p.absolute()), str(s.absolute())) for p, s in stages.items()])
        for target, stage in stages.items():
            # Не заменять уже существующие файлы даже при гонке с другим процессом.
            os.link(stage, target)
        _commit_import(entries, profiles, [marker, *remove])
    except Exception:
        recover()
        raise
    finally:
        for stage in stages.values():
            stage.unlink(missing_ok=True)


def _import(manifest, project, paths, name):
    root = settings.OUT
    target = library.existing_book(name)
    raw = paths["source.fb2"].read_bytes()
    reuse = library.hidden_match(target, raw)
    if (target.exists() and not reuse) or name.casefold() in {b.casefold() for b in library.books()}:
        return dict(conflict=True, name=name)
    if target.with_suffix(".json").exists():
        raise ValueError("Найден внешний словарь. Выберите другое имя.")
    mapping, profiles, files = _profiles(project, paths)
    if not reuse:
        files[target] = paths["source.fb2"]
    rules = project["rules"]
    lexicons = project["lexicons"]
    local = lexicons["book"]
    keys = set(local["stress"]) | set(local["pronunciation"])
    merged = {section: {k: v for k, v in lexicons["global"][section].items() if k not in keys}
              | local[section] for section in ("stress", "pronunciation")}
    entries = {root / "rules" / target.with_suffix(".json").name: rules,
               lexicon.accent_file(name): merged}
    for chapter in project["chapters"]:
        voice = mapping.get(chapter["voice"], chapter["voice"])
        key = projects.project_key(target, voice, chapter["chapter"], rules, sha256(raw), readonly=True)
        folder = root / key
        path = folder / "state.json"
        if path in entries or folder.exists() or store.exists(path):
            raise ValueError("Данные главы уже существуют. Выберите другое имя.")
        for row in chapter["rows"]:
            if row.get("speaker") in mapping:
                row["speaker"] = mapping[row["speaker"]]
        entries[path] = dict(chapter, voice=voice, version=0, book=name)
    cache = library.prepared(raw, rules)
    if cache.name == manifest["preparation"]:
        for key, data in project["cache"].items():
            if not store.exists(cache / key):
                entries[cache / key] = data
    options = project["options"]
    if options.get("voice") in mapping:
        options["voice"] = mapping[options["voice"]]
    _publish(files, entries, profiles, [library.hidden_file(name)])
    settings.load_voices()
    return dict(name=name, options=options)


def import_project(source: Path, name: str) -> dict:
    with tempfile.TemporaryDirectory() as temp:
        manifest, project, paths = _unpack(source, temp)
        name = library.validate_name(name or project["book"])
        with runtime.lock:
            recover()
            return _import(manifest, project, paths, name)
