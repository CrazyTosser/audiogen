"""Durable chapter jobs. All mutations run under runtime.lock."""

import time
from hashlib import sha256

from . import store
from .projects import recording
from .queue_store import load, save as write


def stamp(path):
    if path.name.endswith(".takes.json"):
        # Publishing a new set of takes always assigns fresh random WAV names.
        names = store.get(path)
        return sha256("\0".join(names).encode()).hexdigest() if names else None
    try:
        info = path.stat()
        return [info.st_mtime_ns, info.st_size]
    except FileNotFoundError:
        return None


def target(folder, state, i, takes):
    path = recording(folder, i, state["rows"][i])
    return path.with_suffix(".takes.json") if takes > 1 else path


def append(folder, state, groups, strict, previous):
    takes = state.get("_takes", 1)
    items = {}
    for group in groups:
        for i in group:
            path = target(folder, state, i, takes)
            items[str(i)] = [path.name, stamp(path)]
    job = dict(
        order=time.time_ns(),
        token=state["version"],
        strict=strict,
        options={
            k: state[k]
            for k in ("_engine", "_profile", "_takes", "_mixed")
            if k in state
        },
        groups=groups,
        items=items,
    )
    journal = dict(previous or {"skip": False, "jobs": []})
    journal["jobs"] = [*journal["jobs"], job]
    write(folder, journal)
    return journal


def checkpoint(folder, batch, progress):
    journal = batch.get("journal")
    if journal is None:
        return
    jobs = []
    for job in journal["jobs"]:

        def pending(i):
            return batch["tokens"].get(i) == job["token"] and progress[i] in (
                "queued",
                "running",
            )

        groups = [[i for i in group if pending(i)] for group in job["groups"]]
        groups = [g for g in groups if g]
        if groups:
            jobs.append(
                dict(
                    job,
                    groups=groups,
                    items={str(i): job["items"][str(i)] for g in groups for i in g},
                )
            )
    updated = dict(
        jobs=jobs,
        skip=batch["cancelled"]
        or any(status in ("failed", "cancelled") for status in progress.values())
        or batch.get("skip", False),
    )
    if updated != journal:
        write(folder, updated)
        batch["journal"] = updated


def read(folder, state):
    journal = load(folder)
    restored = []
    for job in journal["jobs"]:
        if job["token"] > state["version"]:
            raise ValueError("Chapter is older than its queue")
        groups = []
        for group in job["groups"]:
            # A crash can occur between publishing a WAV and updating the journal.
            # A continuous take must be recovered as one unit.
            complete = True
            for i in group:
                name, before = job["items"][str(i)]
                path = target(folder, state, i, job["options"].get("_takes", 1))
                if path.name != name:
                    raise ValueError("Queued fragment no longer matches chapter")
                current = stamp(path)
                # A legacy file stamp cannot be compared to a database manifest.
                legacy = isinstance(before, list) and isinstance(current, str)
                if current is None or current == before or legacy:
                    complete = False
            if not complete:
                groups.append(group)
        if groups:
            restored.append(dict(job, groups=groups))
    return dict(jobs=restored, skip=journal["skip"])
