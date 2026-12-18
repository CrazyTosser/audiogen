import threading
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
