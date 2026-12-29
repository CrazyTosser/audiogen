"""Studio documents and voice catalogue. Both SQLite files commit together."""

import json
import logging
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from threading import RLock

log = logging.getLogger("audiogen")
_lock = RLock()
_VERSION = 2
_SEED = {
    "qwen": [
        ("Ryan", "М"),
        ("Vivian", "Ж"),
        ("Aiden", "М"),
        ("Serena", "Ж"),
        ("Uncle_Fu", "М"),
        ("Dylan", "М"),
        ("Eric", "М"),
        ("Ono_Anna", "Ж"),
        ("Sohee", "Ж"),
    ],
    "windows": [("Irina", "Ж"), ("Pavel", "М")],
}


def _root(root):
    if root is None:
        from . import settings

        return settings.OUT
    return Path(root)


def _key(root, path):
    if path.is_relative_to(root):
        return path.relative_to(root).as_posix()
    return "cli/" + path.relative_to(root.parent).as_posix()


def _create(db, schema):
    db.execute(
        f"CREATE TABLE {schema}.documents (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )
    db.execute(f"""CREATE TABLE {schema}.voices (
        engine TEXT NOT NULL, position INTEGER NOT NULL, name TEXT NOT NULL,
        gender TEXT NOT NULL CHECK(gender IN ('М', 'Ж')),
        PRIMARY KEY(engine, name), UNIQUE(engine, position))""")
    _add_profiles(db, schema)


def _add_profiles(db, schema):
    db.execute(f"""CREATE TABLE {schema}.designed_voices (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
        description TEXT NOT NULL, ref_text TEXT NOT NULL, wav_path TEXT NOT NULL,
        sha256 TEXT NOT NULL, design_revision TEXT NOT NULL, base_revision TEXT NOT NULL,
        created_at TEXT NOT NULL, variant_id TEXT NOT NULL UNIQUE)""")
    db.execute(f"PRAGMA {schema}.user_version={_VERSION}")


def _seed(db):
    db.executemany(
        "INSERT INTO voices VALUES (?,?,?,?)",
        [
            (engine, pos, name, gender)
            for engine, voices in _SEED.items()
            for pos, (name, gender) in enumerate(voices)
        ],
    )


def _legacy_files(root):
    for pattern in (
        "*/state.json",
        "*/*.takes.json",
        "accents/*.json",
        "prepared/*/*.json",
    ):
        yield from root.glob(pattern)
    if root.name == "studio":
        for path in root.parent.glob("*_*/parts/*.json"):
            if path.stem.isdecimal() and re.search(
                r"_[a-f0-9]{12}$", path.parent.parent.name
            ):
                yield path


def _import(db, root):
    files = []
    for path in _legacy_files(root):
        raw = path.read_text(encoding="utf-8-sig")
        try:
            json.loads(raw)
        except ValueError as exc:
            raise ValueError(f"Ошибка импорта {path}: {exc}") from exc
        db.execute("INSERT INTO documents VALUES (?,?)", (_key(root, path), raw))
        files.append(path)
    return files


def _initialize(db, root):
    versions = {
        s: db.execute(f"PRAGMA {s}.user_version").fetchone()[0]
        for s in ("main", "mirror")
    }
    if any(v not in (0, 1, _VERSION) for v in versions.values()):
        raise OSError("Неизвестная версия базы данных студии.")
    for schema, version in versions.items():
        if version == 1:
            _add_profiles(db, schema)
            source = "main" if schema == "mirror" else "mirror"
            if versions[source] == _VERSION:
                db.execute(
                    f"INSERT INTO {schema}.designed_voices "
                    f"SELECT * FROM {source}.designed_voices"
                )
    files = []
    if not any(versions.values()):
        if (root / ".data-initialized").exists():
            raise OSError(
                "Обе базы данных студии потеряны. Восстановите data.sqlite из резервной копии."
            )
        _create(db, "main")
        _seed(db)
        files = _import(db, root)
        versions["main"] = _VERSION
    for target, source in (("main", "mirror"), ("mirror", "main")):
        if not versions[target]:
            _create(db, target)
            for table in ("documents", "voices", "designed_voices"):
                db.execute(
                    f"INSERT INTO {target}.{table} SELECT * FROM {source}.{table}"
                )
            if target == "main":
                log.warning("База data.sqlite восстановлена из data.backup.sqlite")
    return files


@contextmanager
def _transaction(root, write=False):
    primary = root / "data.sqlite"
    backup = root / "data.backup.sqlite"
    marker = root / ".data-initialized"
    with _lock:
        root.mkdir(parents=True, exist_ok=True)
        try:
            with closing(sqlite3.connect(primary, timeout=15)) as db:
                if (
                    not write
                    and marker.exists()
                    and backup.exists()
                    and db.execute("PRAGMA user_version").fetchone()[0] == _VERSION
                ):
                    yield db
                    return
                # SQLite's rollback journal commits attached databases atomically.
                db.execute("ATTACH DATABASE ? AS mirror", (str(backup),))
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    files = _initialize(db, root)
                    yield db
                if not marker.exists():
                    marker.touch()
                for path in files:
                    try:
                        archive = path.with_suffix(".json.migrated")
                        if not archive.exists():
                            path.rename(archive)
                    except OSError:
                        log.warning("Не удалось архивировать %s", path)
        except sqlite3.Error as exc:
            raise OSError(f"Ошибка базы данных {primary}: {exc}") from exc


@contextmanager
def _readonly(root):
    for name in ("data.sqlite", "data.backup.sqlite"):
        path = root / name
        if path.is_file() and path.stat().st_size:
            with closing(
                sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            ) as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if not version:
                    continue
                if version not in (1, _VERSION):
                    raise OSError("Неизвестная версия базы данных студии.")
                yield db
            return
    if (root / ".data-initialized").exists():
        raise OSError(
            "Обе базы данных студии потеряны. Восстановите data.sqlite из резервной копии."
        )
    with closing(sqlite3.connect(":memory:")) as db:
        _create(db, "main")
        _seed(db)
        yield db


def catalog(engine, *, readonly=False):
    root = _root(None)
    with _readonly(root) if readonly else _transaction(root) as db:
        return {
            name: f"{name} ({gender})"
            for name, gender in db.execute(
                "SELECT name, gender FROM voices WHERE engine=? ORDER BY position",
                (engine,),
            )
        }


def designed_catalog(*, readonly=False):
    root = _root(None)
    with _readonly(root) if readonly else _transaction(root) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] == 1:
            return {}
        return dict(db.execute("SELECT id, name FROM designed_voices ORDER BY rowid"))


def profile(voice):
    with _transaction(_root(None)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT * FROM designed_voices WHERE id=?", (voice,)
        ).fetchone()
        return dict(row) if row else None


def _saved_profile(db, variant_id):
    row = db.execute(
        "SELECT id, name FROM designed_voices WHERE variant_id=?", (variant_id,)
    ).fetchone()
    return dict(id=row[0], name=row[1]) if row else None


def saved_profile(variant_id):
    with _transaction(_root(None)) as db:
        return _saved_profile(db, variant_id)


def register_profile(profile, publish):
    """Reserve the name and publish the WAV before committing both catalogues."""
    with _transaction(_root(None), write=True) as db:
        existing = _saved_profile(db, profile["variant_id"])
        if existing:
            return existing
        if db.execute(
            "SELECT 1 FROM designed_voices WHERE name_key=?", (profile["name_key"],)
        ).fetchone():
            raise ValueError("Такое название голоса уже занято.")
        for schema in ("main", "mirror"):
            db.execute(
                f"INSERT INTO {schema}.designed_voices VALUES "
                "(:id, :name, :name_key, :description, :ref_text, :wav_path, :sha256, "
                ":design_revision, :base_revision, :created_at, :variant_id)",
                profile,
            )
        publish()
        return dict(id=profile["id"], name=profile["name"])


def get(path, default=None, *, root=None, readonly=False):
    root = _root(root)
    with _readonly(root) if readonly else _transaction(root) as db:
        row = db.execute(
            "SELECT value FROM documents WHERE key=?", (_key(root, path),)
        ).fetchone()
    return json.loads(row[0]) if row else default


def exists(path):
    root = _root(None)
    with _transaction(root) as db:
        return (
            db.execute(
                "SELECT 1 FROM documents WHERE key=?", (_key(root, path),)
            ).fetchone()
            is not None
        )


def put_many(entries, *, root=None, remove=()):
    root = _root(root)
    removed = [(_key(root, path),) for path in remove]
    values = [
        (_key(root, path), json.dumps(value, ensure_ascii=False))
        for path, value in entries.items()
    ]
    with _transaction(root, True) as db:
        for schema in ("main", "mirror"):
            if removed:
                db.executemany(f"DELETE FROM {schema}.documents WHERE key=?", removed)
            db.executemany(
                f"INSERT OR REPLACE INTO {schema}.documents VALUES (?,?)", values
            )


def put(path, value, *, root=None):
    put_many({path: value}, root=root)


def delete(path, *, root=None):
    root = _root(root)
    with _transaction(root, True) as db:
        for schema in ("main", "mirror"):
            db.execute(
                f"DELETE FROM {schema}.documents WHERE key=?", (_key(root, path),)
            )


def documents(folder, pattern, *, readonly=False):
    root = _root(None)
    with _readonly(root) if readonly else _transaction(root) as db:
        return {
            root / key: json.loads(value)
            for key, value in db.execute(
                "SELECT key,value FROM documents WHERE key GLOB ?",
                (_key(root, folder / pattern),),
            )
        }


def paths(folder, pattern):
    return list(documents(folder, pattern))


def chapters_after(book, voice, last):
    """Find saved chapters that no longer fit the parsed book."""
    with _readonly(_root(None)) as db:
        return db.execute(
            """SELECT key, json_extract(value, '$.chapter') FROM documents
               WHERE key GLOB '*/state.json'
               AND json_extract(value, '$.book') = ?
               AND json_extract(value, '$.voice') = ?
               AND json_extract(value, '$.chapter') > ?""",
            (book, voice, last),
        ).fetchall()
