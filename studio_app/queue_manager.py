from concurrent.futures import ThreadPoolExecutor

import neural
from . import runtime, settings, journal, queue_store
from .projects import chapter_takes, load, recording, save
from .runtime import notify_queue
from .synthesis import live, run_take, static_groups, take_groups, work_units
from neural import log


def _register_batch(key, state, saved):
    if not runtime.busy:
        runtime.begin_run()
    runtime.busy.add(key)
    runtime.progress.setdefault(key, {})
    runtime.pending_runs.setdefault(key, 0)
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
            units={},
            cancelled=False,
        ),
    )
    batch["journal"] = saved
    return batch


def queue_fragments(
    folder, state, index, group, continuous, *, restored=None, saved=None
):
    """Register a run under runtime.lock before dispatching its tasks."""
    key = folder.name
    rows = state["rows"]
    paths = [recording(folder, i, row) for i, row in enumerate(rows)]
    if restored is None:
        manifests = chapter_takes(folder) if index is None and not group else {}
        selected = group or [
            i
            for i, path in enumerate(paths)
            if i == index
            or (index is None and not path.exists() and not manifests.get(path))
        ]
        if not selected:
            return []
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
    batch = _register_batch(key, state, saved)
    runtime.progress[key].update(dict.fromkeys(selected, "queued"))
    runtime.pending_runs[key] += 1
    batch["units"].update(
        {
            i: work_units(rows[i].get("spoken", rows[i]["text"]))
            * state.get("_takes", 1)
            for i in selected
        }
    )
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
    if batch.get("assembly") == "queued":
        _release(settings.OUT / key)
    else:
        notify_queue()
    return {"ok": True}


def process_chapter(folder, state, groups, strict):
    key = folder.name
    assembly = None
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
            if not runtime.pending_runs[key]:
                batch = runtime.batches[key]
                if (
                    batch.get("skip")
                    or key in runtime.errors
                    or batch["cancelled"]
                    or "cancelled" in runtime.progress[key].values()
                ):
                    _release(folder)
                else:
                    assembly = queue_assembly(folder)
    return assembly


def _release(folder):
    key = folder.name
    try:
        queue_store.remove(folder)
    except OSError:
        log.exception("queue.cleanup.failed id=%s", key)
    runtime.busy.remove(key)
    if not runtime.busy:
        runtime.end_run()
    runtime.pending_runs.pop(key)
    runtime.progress.pop(key)
    runtime.batches.pop(key)
    notify_queue()


def _inputs(folder, state):
    rows = state["rows"]
    paths = [recording(folder, i, row) for i, row in enumerate(rows)]
    return paths, [row["gap"] for row in rows], [journal.stamp(p) for p in paths]


def queue_assembly(folder, state=None):
    """Under runtime.lock, transition a complete chapter to its own worker."""
    key = folder.name
    try:
        # Other rows may have been edited while synthesis was running.
        if state is None:
            state = load(folder)
        inputs = _inputs(folder, state)
        if None in inputs[2]:
            # An individual take or an unresolved choice can leave the chapter incomplete.
            if key in runtime.busy:
                _release(folder)
            return None
        saved = dict(skip=False, jobs=[])
        if runtime.batches.get(key, {}).get("journal") != saved:
            journal.write(folder, saved)
        batch = _register_batch(key, state, saved)
        runtime.errors.pop(key, None)
        batch["assembly"] = "queued"
        notify_queue()
        return runtime.assembly.submit(assemble, folder, batch, inputs)
    except Exception as exc:
        runtime.errors[key] = str(exc) or type(exc).__name__
        if key in runtime.busy:
            _release(folder)
        log.exception("assembly.enqueue.failed id=%s", key)
        raise


def assemble(folder, batch, inputs):
    key = folder.name
    with runtime.lock:
        # A queued assembly can be cancelled and replaced before its worker starts.
        if runtime.batches.get(key) is not batch:
            return
        batch["assembly"] = "running"
        notify_queue()
    target = folder / "assembly.wav"
    try:
        paths, gaps, _ = inputs
        neural.join(paths, target, gaps)
        with runtime.lock:
            if runtime.batches.get(key) is not batch or batch["cancelled"]:
                return
            state = load(folder)
            if state["version"] != batch["version"] or _inputs(folder, state) != inputs:
                raise ValueError("Глава или записи изменились. Повторите сборку.")
            target.replace(folder / "chapter.wav")
            if state.pop("assembly_stale", False):
                save(folder, state)
            _release(folder)
    except Exception as exc:
        with runtime.lock:
            if runtime.batches.get(key) is batch and not batch["cancelled"]:
                runtime.errors[key] = str(exc) or type(exc).__name__
        log.exception("assembly.failed id=%s", key)
        raise
    finally:
        with runtime.lock:
            if runtime.batches.get(key) is batch:
                for path in (target, target.with_suffix(".tmp.wav")):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        log.exception("assembly.cleanup.failed path=%s", path)
                _release(folder)


def restore_queue():
    """Register every saved run before letting the background executors start."""
    tasks = []
    assemblies = 0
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
                    if queue_assembly(folder, state) is not None:
                        assemblies += 1
                    else:
                        queue_store.remove(folder)
                    continue
                for job in saved["jobs"]:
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
    return len(tasks) + assemblies
