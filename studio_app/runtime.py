import threading
import wave
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue

from .gpu import Devices
from . import settings, queue_store


lock = threading.RLock()
queue_changed = threading.Condition(lock)
paused = False
workers = Queue()
for gpu in range(2):
    workers.put(None)
devices = Devices()


def acquire(engine, kind="custom"):
    return workers.get() if settings.WINDOWS else devices.get(engine, kind)


def release(pool):
    if pool is None:
        workers.put(None)
    else:
        devices.put(pool)


worker_stats = {}
started = time.time()

busy = set()
pending_runs = {}
progress = {}
errors = {}
background = ThreadPoolExecutor(4, thread_name_prefix="chapter")
assembly = ThreadPoolExecutor(1, thread_name_prefix="assembly")

batches = {}
listeners = set()


# Updated under lock. A run spans all chapters until the queue drains.
run = {}


def restore_pause():
    global paused
    with lock:
        paused = queue_store.pause(settings.OUT)


def set_paused(value):
    global paused
    if type(value) is not bool:
        raise ValueError("Укажите состояние паузы.")
    with lock:
        paused = queue_store.pause(settings.OUT, value)
        notify_queue()
        return {"paused": paused}


def active_time():
    if "frozen" in run:
        return run["frozen"] - run.get("idle", 0)
    return time.monotonic() - run.get("idle", 0)


def begin_run():
    run.clear()
    run.update(start=time.monotonic(), audio=0.0, units=0.0, count=0)


def end_run():
    run["end"] = active_time()


def completed(key, index, paths):
    try:
        seconds = 0.0
        for path in paths:
            with wave.open(str(path), "rb") as wav:
                seconds += wav.getnframes() / wav.getframerate()
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        return
    if not seconds:
        return
    run["audio"] += seconds
    run["units"] += batches[key]["units"][index]
    run["count"] += 1
    run["last"] = active_time()


def metrics():
    if not run.get("audio"):
        return dict(totalRtf=None, forecasts=[])
    elapsed = run.get("end", run["last"]) - run["start"]
    # Include other books ahead of this book in the shared queue.
    pending = 0.0
    by_book = {}
    for key, batch in batches.items():
        remaining = sum(
            weight
            for i, weight in batch["units"].items()
            if progress[key].get(i) in ("queued", "running")
        )
        if remaining:
            pending += remaining
            by_book[batch["book"]] = pending
    now = active_time()
    forecasts = []
    for book, units in by_book.items():
        seconds = elapsed * units / run["units"] - (now - run["last"])
        forecasts.append(
            dict(
                book=book,
                seconds=round(seconds) if seconds > 0 and not paused else None,
            )
        )
    return dict(totalRtf=round(elapsed / run["audio"], 3), forecasts=forecasts)


def notify_queue():
    if paused and busy and "frozen" not in run:
        if not any("running" in jobs.values() for jobs in progress.values()):
            run["frozen"] = time.monotonic()
    elif not paused and "frozen" in run:
        run["idle"] = run.get("idle", 0) + time.monotonic() - run.pop("frozen")
    queue_changed.notify_all()
    # Called under lock. Coalesce pending notifications for slow clients.
    for writer in listeners:
        try:
            writer.send(b"1")
        except OSError:
            pass


def snapshot():
    with lock:
        return {
            key: dict(
                book=b["book"],
                chapter=b["chapter"],
                voice=b["voice"],
                version=b["version"],
                cancelled=b["cancelled"],
                assembly=b.get("assembly"),
                groups=b["groups"].copy(),
                speakers=b["speakers"].copy(),
                texts=b["texts"].copy(),
                audio=b["audio"].copy(),
                takeInfo=b.get("takeInfo", {}).copy(),
                takes=b.get("takes", {}).copy(),
                jobs=progress[key].copy(),
            )
            for key, b in batches.items()
        }
