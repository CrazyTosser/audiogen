"""Удаление книги с проверкой принадлежности и восстановлением после сбоя."""
import shutil
import uuid
from hashlib import sha256
from pathlib import Path

from preparation import dictionary
from . import history, lexicon, library, queue_store, runtime, settings, store, transfer

_MARKER = "removal-pending.json"


def preview(book: str) -> dict:
    with runtime.lock:
        info = transfer.inventory(book)
        versions = info["folders"].values()
        return dict(book=book, revision=info["revision"], chapters=len(info["folders"]),
                    voices=len({v["voice"] for v in versions}),
                    recordings=sum(p.suffix == ".wav" for p in info["files"]),
                    demo=info["path"] == Path("demo.fb2"))


def _private_cache(info):
    for name, path in library.books().items():
        if name == info["book"] or path.stat().st_size != len(info["raw"]):
            continue
        if path.read_bytes() == info["raw"]:
            rules = dictionary(path.with_suffix(".json"), readonly=True)
            if info["cache"] == library.prepared(info["raw"], rules):
                return False
    return True


def recover():
    marker = settings.OUT / _MARKER
    journal = store.get(marker, readonly=True)
    if journal is None:
        return
    for original, moved in journal["moves"]:
        source, stage = Path(original), Path(moved)
        if not stage.exists():
            continue
        if not journal["committed"]:
            if source.exists():
                raise OSError("Не удалось вернуть файлы книги. Путь уже занят.")
            stage.rename(source)
        elif stage.is_dir():
            shutil.rmtree(stage)
        else:
            stage.unlink()
    history.collect()
    store.delete(marker)


def _commit(info, journal, keep):
    path = info["path"]
    root = settings.OUT
    marker = root / _MARKER
    removed = [*info["documents"], lexicon.accent_file(path.name)]
    if path != Path("demo.fb2"):
        removed.append(root / "rules" / path.with_suffix(".json").name)
    if info["private_cache"]:
        removed.extend(info["cache_docs"])
    entries = {marker: dict(journal, committed=True)}
    if keep:
        entries[library.hidden_file(path.name)] = sha256(info["raw"]).hexdigest()
    store.put_many(entries, remove=removed)


def remove(book: str, revision: str, *, delete_fb2: bool, export_receipt: str | None,
           skip_export: bool) -> dict:
    from .transfer_api import _receipts

    with runtime.lock:
        recover()
        info = transfer.inventory(book)
        if revision != info["revision"]:
            raise ValueError("Книга изменилась. Повторите проверку перед удалением.")
        if type(delete_fb2) is not bool or type(skip_export) is not bool:
            raise ValueError("Проверьте параметры удаления.")
        if not skip_export and _receipts.get(export_receipt) != (book, revision):
            raise ValueError("Скачайте архив этой версии и подтвердите сохранение.")
        folders = info["folders"]
        queued = set()
        if (settings.OUT / "queue.sqlite").exists():
            queued.update(queue_store.folders(settings.OUT))
        if (any(batch.get("book") == book for batch in runtime.batches.values())
                or any(folder.name in runtime.busy or folder.name in runtime.pending_runs
                       or folder in queued or (folder / "queue.json").exists()
                       or store.exists(folder / "history-publish.json") for folder in folders)):
            raise ValueError("Дождитесь завершения заданий книги.")
        path = info["path"]
        keep = not delete_fb2 or path == Path("demo.fb2")
        targets = [folder for folder in folders if folder.exists()]
        if not keep:
            if (path.is_symlink() or path.resolve() != settings.ROOT.resolve() / "books" / book):
                raise ValueError("Исходный файл вне библиотеки.")
            targets.append(path)
        info["private_cache"] = _private_cache(info)
        moves = [(str(p.absolute()), str(p.with_name(".remove-" + uuid.uuid4().hex).absolute()))
                 for p in targets]
        journal = dict(moves=moves, committed=False)
        store.put(settings.OUT / _MARKER, journal)
        try:
            for source, stage in moves:
                Path(source).rename(stage)
            _commit(info, journal, keep)
        finally:
            recover()
        for folder in folders:
            runtime.errors.pop(folder.name, None)
        if not skip_export:
            _receipts.pop(export_receipt, None)
        return dict(books=list(library.books()))
