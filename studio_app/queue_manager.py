from concurrent.futures import ThreadPoolExecutor

import neural
from . import runtime, settings, journal, queue_store
from .projects import alternatives, load, recording
from .runtime import notify_queue
from .synthesis import live, run_take, static_groups, take_groups, work_units
from neural import log


def queue_fragments(
    folder, state, index, group, continuous, *, restored=None, saved=None
):
    """Register a run under runtime.lock before dispatching its tasks."""
    key = folder.name
    rows = state["rows"]
    paths = [recording(folder, i, row) for i, row in enumerate(rows)]
    if restored is None:
        selected = group or [
            i
            for i, path in enumerate(paths)
            if i == index
            or (index is None and not path.exists() and not alternatives(path))
        ]
        groups = (
            [group]
            if group
            else (
                take_groups(state, selected) if continuous else [[i] for i in selected]
            )
        )
        previous = runtime.batches.get(key, {}).get("journal")
        saved = journal.append(folder, state, groups, bool(group), previous)
    else:
        groups = restored
        selected = [i for g in groups for i in g]
    runtime.progress.setdefault(key, {}).update(dict.fromkeys(selected, "queued"))
    if not runtime.busy:
        runtime.begin_run()
    runtime.busy.add(key)
    runtime.pending_runs[key] = runtime.pending_runs.get(key, 0) + 1
    batch = runtime.batches.setdefault(
        key,
        dict(
            book=state["book"],
            chapter=state["chapter"],
            voice=state["voice"],
            version=state["version"],
            texts={},
            audio={},
            tokens={},
            speakers={},
            groups=[],
            cancelled=False,
        ),
    )
    batch.setdefault("units", {}).update(
        {
            i: work_units(rows[i].get("spoken", rows[i]["text"]))
            * state.get("_takes", 1)
            for i in selected
        }
    )
    batch["journal"] = saved
    batch["groups"].extend(g for g in groups if len(g) > 1)
    for i in selected:
        log.debug("job.queued id=%s run=%d fragment=%d", key, state["version"], i + 1)
    batch["tokens"].update(dict.fromkeys(selected, state["version"]))
    failures = batch.setdefault("failures", {})
    for i in selected:
        failures.pop(i, None)
        batch.get("takes", {}).pop(i, None)
        batch.get("takeInfo", {}).pop(i, None)
    if failures:
        runtime.errors[key] = next(iter(failures.values()))
    else:
        runtime.errors.pop(key, None)
    log.debug(
        "queue.add book=%s chapter=%d id=%s run=%d voice=%s fragments=%d",
        state["book"],
        state["chapter"],
        key,
        state["version"],
        state["voice"],
        len(selected),
    )
    batch["speakers"].update(
        {i: rows[i].get("speaker") or state["voice"] for i in selected}
    )
    batch["audio"].update({i: paths[i].name for i in selected})
    batch["texts"].update({i: rows[i]["text"][:85] for i in selected})
    notify_queue()
    return groups


def cancel(key, data):
    batch = runtime.batches.get(key)
    if not batch or batch["version"] != data["version"]:
        raise ValueError("Очередь уже изменилась.")
    index = data.get("index")
    if index is None:
        targets = list(runtime.progress[key])
    elif type(index) is int and runtime.progress[key].get(index) in (
        "queued",
        "running",
    ):
        targets = next((g for g in batch["groups"] if index in g), [index])
    else:
        raise ValueError("Фрагмент уже не в очереди.")
    before = runtime.progress[key].copy()
    was_cancelled = batch["cancelled"]
    if index is None:
        batch["cancelled"] = True
    for i in targets:
        if runtime.progress[key][i] in ("queued", "running"):
            log.debug(
                "job.cancel id=%s fragment=%d previous=%s",
                key,
                i + 1,
                runtime.progress[key][i],
            )
            runtime.progress[key][i] = "cancelled"
    try:
        journal.checkpoint(settings.OUT / key, batch, runtime.progress[key])
    except OSError:
        runtime.progress[key] = before
        batch["cancelled"] = was_cancelled
        raise
    log.debug(
        "cancel.accepted id=%s scope=%s", key, "chapter" if index is None else index + 1
    )
    notify_queue()
    return {"ok": True}


def process_chapter(folder, state, groups, strict):
    key = folder.name
    try:
        groups = static_groups(state, groups)
        with ThreadPoolExecutor(2) as executor:
            jobs = [
                executor.submit(run_take, folder, state, group, strict)
                for group in groups
            ]
            # Task failures are recorded by run_take against the original token.
        for job in jobs:
            job.result()
    except Exception as exc:
        log.exception("chapter.failed id=%s", key)
        with runtime.lock:
            if any(live(key, i, state["version"]) for group in groups for i in group):
                runtime.errors[key] = str(exc) or type(exc).__name__
        raise
    finally:
        with runtime.lock:
            runtime.pending_runs[key] -= 1
            last = runtime.pending_runs[key] == 0
        if last:
            finish_chapter(folder)


def finish_chapter(folder):
    key = folder.name
    try:
        # Other rows may have been edited while synthesis was running.
        rows = load(folder)["rows"]
        paths = [recording(folder, i, row) for i, row in enumerate(rows)]
        with runtime.lock:
            skip = (
                runtime.batches[key].get("skip")
                or key in runtime.errors
                or runtime.batches[key]["cancelled"]
                or "cancelled" in runtime.progress[key].values()
            )
        if not skip and all(p.exists() for p in paths):
            target = folder / "assembly.wav"
            neural.join(paths, target, [r["gap"] for r in rows])
            with runtime.lock:
                if not runtime.batches[key]["cancelled"]:
                    target.replace(folder / "chapter.wav")
                target.unlink(missing_ok=True)
        log.debug(
            "chapter.finish id=%s compiled=%s", key, (folder / "chapter.wav").exists()
        )
    except Exception as exc:
        log.exception("chapter.failed id=%s", key)
        with runtime.lock:
            runtime.errors[key] = str(exc) or type(exc).__name__
        raise
    finally:
        with runtime.lock:
            try:
                queue_store.remove(folder)
            except OSError:
                log.exception("queue.cleanup.failed id=%s", key)
            runtime.busy.remove(key)
            if not runtime.busy:
                runtime.end_run()
            runtime.pending_runs.pop(key)
            runtime.progress.pop(key, None)
            runtime.batches.pop(key, None)
            notify_queue()


def restore_queue():
    """Register every saved run before letting the background executors start."""
    tasks = []
    with runtime.lock:
        runtime.restore_pause()
        for folder in queue_store.folders(settings.OUT):
            key = folder.name
            if key in runtime.busy:
                continue
            start = len(tasks)
            try:
                state = load(folder)
                saved = journal.read(folder, state)
                if not saved["jobs"]:
                    if saved["skip"]:
                        queue_store.remove(folder)
                        continue
                    # All results were published but chapter assembly may have been interrupted.
                    jobs = [
                        dict(
                            order=0,
                            options={},
                            token=state["version"],
                            groups=[],
                            strict=False,
                        )
                    ]
                else:
                    jobs = saved["jobs"]
                for job in jobs:
                    snapshot = dict(state, **job["options"], version=job["token"])
                    groups = queue_fragments(
                        folder,
                        snapshot,
                        None,
                        None,
                        False,
                        restored=job["groups"],
                        saved=saved,
                    )
                    batch = runtime.batches[key]
                    batch.update(version=state["version"], skip=saved["skip"])
                    tasks.append(
                        (job["order"], folder, snapshot, groups, job["strict"])
                    )
                log.info(
                    "queue.restored id=%s chapter=%s fragments=%d",
                    key,
                    state["chapter"],
                    len(runtime.progress[key]),
                )
            except Exception:
                del tasks[start:]
                runtime.progress.pop(key, None)
                runtime.batches.pop(key, None)
                runtime.pending_runs.pop(key, None)
                runtime.busy.discard(key)
                runtime.errors[key] = (
                    "Не удалось восстановить очередь главы. Проверьте журнал студии."
                )
                log.exception("queue.restore.failed id=%s", key)
        for _, folder, state, groups, strict in sorted(tasks, key=lambda task: task[0]):
            runtime.background.submit(process_chapter, folder, state, groups, strict)
    return len(tasks)
