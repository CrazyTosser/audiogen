import threading
import wave
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue

from .gpu import Devices
from . import settings


lock = threading.RLock()
workers = Queue()
for gpu in range(2):
    workers.put(None)
devices = Devices()


def acquire(engine):
    return workers.get() if settings.WINDOWS else devices.get(engine)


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

batches = {}
listeners = set()


# Updated under lock. A run spans all chapters until the queue drains.
run = {}


def begin_run():
    run.clear()
    run.update(start=time.monotonic(), audio=0.0, units=0.0, count=0)


def end_run():
    run["end"] = time.monotonic()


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
    run["last"] = time.monotonic()


def metrics():
    if not run.get("audio"):
        return dict(totalRtf=None, forecasts=[])
    elapsed = run.get("end", run["last"]) - run["start"]
    # Include other books ahead of this book in the shared queue.
    pending = 0.0
    by_book = {}
    for key, batch in batches.items():
        remaining = sum(weight for i, weight in batch["units"].items()
                        if progress[key].get(i) in ("queued", "running"))
        if remaining:
            pending += remaining
            by_book[batch["book"]] = pending
    now = time.monotonic()
    forecasts = []
    for book, units in by_book.items():
        seconds = elapsed * units / run["units"] - (now - run["last"])
        forecasts.append(dict(book=book, seconds=round(seconds) if seconds > 0 else None))
    return dict(totalRtf=round(elapsed / run["audio"], 3), forecasts=forecasts)


def notify_queue():
    # Called under lock. Coalesce pending notifications for slow clients.
    for writer in listeners:
        try:
            writer.send(b"1")
        except OSError:
            pass


def snapshot():
    with lock:
        return {key: dict(book=b["book"], chapter=b["chapter"], voice=b["voice"], version=b["version"],
                          cancelled=b["cancelled"], groups=b["groups"].copy(), speakers=b["speakers"].copy(), texts=b["texts"].copy(), audio=b["audio"].copy(),
                          takeInfo=b.get("takeInfo", {}).copy(), takes=b.get("takes", {}).copy(), jobs=progress[key].copy()) for key, b in batches.items()}
