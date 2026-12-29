"""Временные одноразовые ссылки на архивы студии."""
import secrets
import shutil
import tempfile
from pathlib import Path
from threading import Timer

from . import removal, runtime, transfer

_pending = {}
_receipts = {}


def _expire(token):
    with runtime.lock:
        item = _pending.pop(token, None)
        _receipts.pop(token, None)
    if item:
        item[0].cleanup()


def _export(data):
    temp = tempfile.TemporaryDirectory()
    try:
        snap = transfer.snapshot(data["book"], data.get("options", {}))
        revision = transfer.export_project(snap, Path(temp.name) / "project.zip")
    except Exception:
        temp.cleanup()
        raise
    token = secrets.token_urlsafe(32)
    with runtime.lock:
        _pending[token] = (temp, data["book"], revision)
    timer = Timer(1800, _expire, (token,))
    timer.daemon = True
    timer.start()
    return dict(url="/project-download/" + token, receipt=token, revision=revision)


def download(handler, token):
    with runtime.lock:
        item = _pending.pop(token, None)
    if not item:
        return handler.send_error(404)
    temp, book, revision = item
    with temp:
        target = Path(temp.name) / "project.zip"
        with target.open("rb") as stream:
            handler.send_response(200)
            handler.send_header("Content-Type", "application/zip")
            handler.send_header("Content-Disposition", 'attachment; filename="project.zip"')
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("Content-Length", str(target.stat().st_size))
            handler.end_headers()
            shutil.copyfileobj(stream, handler.wfile)
            handler.wfile.flush()
    with runtime.lock:
        _receipts[token] = (book, revision)


def dispatch(action, data):
    if action == "project-export":
        return _export(data)
    if action == "project-preview":
        return removal.preview(data["book"])
    if action == "project-remove":
        receipt = data.get("receipt") if data.get("confirmed") is True else None
        return removal.remove(data["book"], data["revision"], delete_fb2=data["deleteFb2"],
                              export_receipt=receipt, skip_export=data["skipExport"])
    raise ValueError("Неизвестная операция с проектом.")


def recover():
    """Восстановление файлов при запуске студии."""

    transfer.recover()
    removal.recover()


def upload(handler, size):
    import json
    from urllib.parse import unquote

    if not 0 < size <= transfer.MAX_BYTES + 16 * 1024**2:
        return handler.send_error(413)
    if handler.headers.get("Content-Type") != "application/octet-stream":
        return handler.send_error(400)
    try:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "project.zip"
            with path.open("wb") as file:
                while size:
                    chunk = handler.rfile.read(min(size, 1024 * 1024))
                    if not chunk:
                        raise ValueError("Архив передан не полностью.")
                    file.write(chunk)
                    size -= len(chunk)
            result = transfer.import_project(path, unquote(handler.headers.get("X-Book-Name", "")))
    except Exception as exc:
        return handler.send(json.dumps(str(exc)).encode(), "application/json", 400)
    return handler.send(json.dumps(result).encode(), "application/json")
