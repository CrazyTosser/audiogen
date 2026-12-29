"""Временные одноразовые ссылки на архивы студии."""
import secrets
import shutil
import tempfile
from pathlib import Path
from threading import Timer

from . import runtime, transfer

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
    raise ValueError("Неизвестная операция с проектом.")


def recover():
    """Восстановление файлов при запуске студии."""
