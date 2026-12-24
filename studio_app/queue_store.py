"""Transactional queue storage, including one-time import of chapter journals."""

from contextlib import closing, contextmanager
import json
import logging
import re
import sqlite3

log = logging.getLogger("audiogen")


def _save(db, key, journal):
    db.execute(
        "INSERT OR REPLACE INTO chapters(id, skip) VALUES (?, ?)",
        (key, journal["skip"]),
    )
    # REPLACE cascades to the previous list of pending jobs for this chapter.
    db.executemany(
        """INSERT INTO jobs
        (chapter, queued_ns, token, strict_group, options, groups_json, items)
        VALUES (?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                key,
                job["order"],
                job["token"],
                job["strict"],
                json.dumps(job["options"]),
                json.dumps(job["groups"]),
                json.dumps(job["items"]),
            )
            for job in journal["jobs"]
        ],
    )


def _initialize(db, root):
    db.execute(
        "CREATE TABLE state (id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL)"
    )
    db.execute("CREATE TABLE chapters (id TEXT PRIMARY KEY, skip INTEGER NOT NULL)")
    db.execute("""CREATE TABLE jobs (
        chapter TEXT NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
        queued_ns INTEGER NOT NULL, token INTEGER NOT NULL, strict_group INTEGER NOT NULL,
        options TEXT NOT NULL, groups_json TEXT NOT NULL, items TEXT NOT NULL,
        PRIMARY KEY(chapter, token))""")
    marker = root / "queue.paused"
    db.execute("INSERT INTO state VALUES (1, ?)", (marker.is_file(),))
    imported = [marker] if marker.is_file() else []
    for path in root.glob("*/queue.json"):
        if not re.fullmatch("[a-f0-9]{24}", path.parent.name):
            continue
        db.execute("SAVEPOINT legacy")
        try:
            _save(
                db, path.parent.name, json.loads(path.read_text(encoding="utf-8-sig"))
            )
        except (ValueError, KeyError, TypeError, OverflowError, sqlite3.IntegrityError):
            db.execute("ROLLBACK TO legacy")
            log.exception("queue.import.failed path=%s", path)
        else:
            imported.append(path)
        db.execute("RELEASE legacy")
    db.execute("PRAGMA user_version=1")
    return imported


@contextmanager
def transaction(root):
    root.mkdir(parents=True, exist_ok=True)
    imported = []
    try:
        with closing(sqlite3.connect(root / "queue.sqlite")) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                imported = _initialize(db, root)
            elif version != 1:
                raise RuntimeError(f"Unknown queue schema version {version}")
            yield db
    except sqlite3.Error as exc:
        # Existing callers roll back in-memory cancellations on storage I/O errors.
        raise OSError(f"Ошибка базы очереди {root / 'queue.sqlite'}: {exc}") from exc
    # Delete legacy files only after commit. user_version prevents replay after a crash.
    for path in imported:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            log.warning("queue.import.cleanup.failed path=%s", path)


def pause(root, value=None):
    with transaction(root) as db:
        if value is not None:
            db.execute("UPDATE state SET paused=? WHERE id=1", (value,))
        return bool(db.execute("SELECT paused FROM state WHERE id=1").fetchone()[0])


def folders(root):
    with transaction(root) as db:
        return [
            root / key
            for (key,) in db.execute("""SELECT id FROM chapters
            LEFT JOIN jobs ON chapter=id GROUP BY id ORDER BY MIN(queued_ns)""")
            if re.fullmatch("[a-f0-9]{24}", key)
        ]


def save(folder, journal):
    with transaction(folder.parent) as db:
        _save(db, folder.name, journal)


def remove(folder):
    with transaction(folder.parent) as db:
        db.execute("DELETE FROM chapters WHERE id=?", (folder.name,))


def load(folder):
    with transaction(folder.parent) as db:
        (skip,) = db.execute(
            "SELECT skip FROM chapters WHERE id=?", (folder.name,)
        ).fetchone()
        rows = db.execute(
            """SELECT queued_ns, token, strict_group, options, groups_json, items
                             FROM jobs WHERE chapter=? ORDER BY queued_ns""",
            (folder.name,),
        )
        return dict(
            skip=bool(skip),
            jobs=[
                dict(
                    order=order,
                    token=token,
                    strict=bool(strict),
                    options=json.loads(options),
                    groups=json.loads(groups),
                    items=json.loads(items),
                )
                for order, token, strict, options, groups, items in rows
            ],
        )
