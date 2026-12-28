import shutil
import secrets
import tempfile
import time
from pathlib import Path

import neural
from . import runtime, journal
from . import settings, store, voice_profiles
from .projects import alternatives, clear_audio, recording
from .runtime import notify_queue
from audiogen import render
from neural import log
from prosody import plain


def live(key, i, token):
    return runtime.batches[key]["tokens"].get(i) == token and runtime.progress[key][
        i
    ] in ("queued", "running")


def wait_ready(key, indices, token):
    # Recheck after acquiring the device: a pause can arrive while waiting for it.
    with runtime.queue_changed:
        while runtime.paused and any(live(key, i, token) for i in indices):
            runtime.queue_changed.wait()
        return any(live(key, i, token) for i in indices)


def take_plan(profile, count, mixed):
    profiles = [profile]
    if mixed:
        profiles.extend(p for p in ("expressive", "stable", "narrator") if p != profile)
    plan = [dict(profile=p, temperature=neural.PROFILES[p][0]) for p in profiles]
    if mixed:
        plan.extend(
            [
                dict(profile="narrator", temperature=0.4),
                dict(profile="expressive", temperature=0.75),
            ]
        )
    return (plan * count)[:count]


def gpu_synthesis(pool, text, target, voice, profile=None, temperature=None):
    if voice_profiles.is_designed(voice):
        ref, transcript = voice_profiles.resolve(voice)
        result = pool.submit(
            neural.synthesize_clone, text, target, ref, transcript, profile, temperature
        ).result()
    else:
        result = pool.submit(
            neural.synthesize, text, target, voice, profile, temperature
        ).result()
    with runtime.lock:
        runtime.worker_stats[result["gpu"]] = dict(result, completed=time.time())


def acquire_voice(voice, options):
    if voice_profiles.is_designed(voice):
        return runtime.acquire("sdpa", "base")
    return runtime.acquire(options.get("_engine", "sdpa-b2"))


def generate(folder, voice, i, row):
    key, token = folder.name, row["_token"]
    path = recording(folder, i, row)
    temp = folder / f".job-{token}-{i + 1}.wav"
    log.debug("worker.wait id=%s run=%d fragment=%d", key, token, i + 1)
    if not wait_ready(key, [i], token):
        return
    pool = acquire_voice(voice, row)
    try:
        with runtime.lock:
            wait_ready(key, [i], token)
            if not live(key, i, token):
                return
            runtime.progress[key][i] = "running"
            log.debug(
                "job.running id=%s run=%s fragment=%d voice=%s chars=%d",
                key,
                token,
                i + 1,
                voice,
                len(row["text"]),
            )
            notify_queue()
        temp.unlink(missing_ok=True)
        count = row.get("_takes", 1)
        text = row.get("spoken", row["text"])
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            staged = []
            plan = take_plan(
                row.get("_profile", "narrator"), count, row.get("_mixed", False)
            )
            for n, params in enumerate(plan):
                with runtime.lock:
                    if not live(key, i, token):
                        return
                log.debug(
                    "take.start fragment=%d take=%d/%d engine=%s settings=%s",
                    i + 1,
                    n + 1,
                    count,
                    row.get("_engine"),
                    params,
                )
                target = temp if count == 1 else Path(tmp) / f"{n}.wav"
                if settings.WINDOWS:
                    render([plain(text)], target, voice, 1)
                else:
                    gpu_synthesis(pool, text, target, voice, **params)
                staged.append(target)
            if count > 1:
                with runtime.lock:
                    if not live(key, i, token):
                        return
                    slot = row.get("slot", i)
                    names = [f"{slot}-{secrets.token_hex(10)}.wav" for _ in staged]
                    manifest = path.with_suffix(".takes.json")
                    old = alternatives(path)
                    for src, name in zip(staged, names):
                        src.replace(folder / name)
                    info = {} if settings.WINDOWS else dict(zip(names, plan))
                    store.put(manifest, info or names)
                    for name in old:
                        (folder / name).unlink(missing_ok=True)
                    runtime.completed(key, i, [folder / name for name in names])
                    runtime.batches[key]["audio"][i] = (
                        path.name if path.exists() else None
                    )
                    runtime.batches[key].setdefault("takes", {})[i] = names
                    runtime.batches[key].setdefault("takeInfo", {})[i] = info
                return
        with runtime.lock:
            if live(key, i, token):
                temp.replace(path)
                (folder / "chapter.wav").unlink(missing_ok=True)
                clear_audio(folder, row.get("slot", i), keep=path)
                runtime.progress[key][i] = "done"
                runtime.completed(key, i, [path])
            else:
                log.debug("job.discard id=%s fragment=%d", key, i + 1)
    finally:
        runtime.release(pool)
        temp.unlink(missing_ok=True)
        temp.with_suffix(".tmp.wav").unlink(missing_ok=True)


def tracked(folder, voice, i, row, token):
    key = folder.name
    with runtime.lock:
        if not live(key, i, token):
            return
    start = time.monotonic()
    try:
        generate(folder, voice, i, dict(row, _token=token))
    except Exception:
        with runtime.lock:
            if not live(key, i, token):
                return
            runtime.progress[key][i] = "failed"
        log.exception("job.failed id=%s fragment=%d", key, i + 1)
        raise
    finally:
        with runtime.lock:
            if live(key, i, token):
                runtime.progress[key][i] = "done"
            log.debug(
                "job.exit id=%s run=%d fragment=%d status=%s elapsed=%.3f",
                key,
                token,
                i + 1,
                runtime.progress[key][i],
                time.monotonic() - start,
            )
            notify_queue()


def take_groups(state, selected):
    groups = []
    rows = state["rows"]
    for i in selected:
        row = rows[i]
        if groups:
            group = groups[-1]
            prev = rows[group[-1]]
            if (
                i == group[-1] + 1
                and not prev.get("scene_after")
                and len(group) < 4
                and (row.get("speaker") or state["voice"])
                == (prev.get("speaker") or state["voice"])
                and len(
                    neural.continuous_text(
                        [rows[j].get("spoken", rows[j]["text"]) for j in group + [i]]
                    )
                )
                <= 480
            ):
                group.append(i)
                continue
        groups.append([i])
    return groups


def work_units(text):
    # Approximate reading time, including non-Russian names and pauses.
    return neural.speech_limits(text, neural.prepare_take(text)[2])[0]


def static_groups(state, groups):
    if (
        settings.WINDOWS
        or state.get("_engine") != "sdpa-b2"
        or state.get("_takes", 1) != 1
    ):
        return groups
    rows = state["rows"]
    singles, paired = [], []
    for group in groups:
        voice = rows[group[0]].get("speaker") or state.get("voice", "")
        if len(group) == 1 and not voice_profiles.is_designed(voice):
            singles.append(group[0])
        else:
            paired.append(group)
    units = {i: work_units(rows[i].get("spoken", rows[i]["text"])) for i in singles}
    ordered = sorted(singles, key=units.get)
    while ordered:
        i = ordered.pop()
        if ordered and units[i] <= 1.5 * units[ordered[-1]]:
            paired.append((i, ordered.pop()))
        else:
            paired.append([i])
    # Tuples are independent jobs. Lists remain continuous narration groups.
    return sorted(paired, key=min)


def run_pair(folder, state, indices):
    key, token = folder.name, state["version"]
    rows = state["rows"]
    if not wait_ready(key, indices, token):
        return
    if any(voice_profiles.is_designed(rows[i].get("speaker") or state["voice"]) for i in indices):
        raise ValueError("Созданный голос нельзя отправить в пару CustomVoice.")
    pool = runtime.acquire("sdpa-b2")
    try:
        with runtime.lock:
            wait_ready(key, indices, token)
            active = [i for i in indices if live(key, i, token)]
            if not active:
                return
            runtime.progress[key].update(dict.fromkeys(active, "running"))
            notify_queue()
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            jobs = [
                (
                    rows[i].get("spoken", rows[i]["text"]),
                    Path(tmp) / f"{i + 1}.wav",
                    rows[i].get("speaker") or state["voice"],
                )
                for i in active
            ]
            log.info(
                "sdpa.batch id=%s size=%d fragments=%s chars=%s",
                key,
                len(active),
                [i + 1 for i in active],
                [len(j[0]) for j in jobs],
            )
            if len(active) == 2:
                stats = pool.submit(
                    neural.synthesize_pair, jobs, state["_profile"]
                ).result()
                errors = stats.pop("errors")
                with runtime.lock:
                    if stats["audio"]:
                        runtime.worker_stats[stats["gpu"]] = dict(
                            stats, completed=time.time()
                        )
            else:
                gpu_synthesis(pool, *jobs[0], state["_profile"])
                errors = [None]
            failures = []
            for i, (_, src, _), error in zip(active, jobs, errors):
                with runtime.lock:
                    if not live(key, i, token):
                        continue
                    if error:
                        failures.append(error)
                        continue
                    dest = recording(folder, i, rows[i])
                    src.replace(dest)
                    clear_audio(folder, rows[i].get("slot", i), keep=dest)
                    (folder / "chapter.wav").unlink(missing_ok=True)
                    runtime.progress[key][i] = "done"
                    runtime.completed(key, i, [dest])
                    notify_queue()
            if failures:
                raise RuntimeError("; ".join(failures))
    finally:
        runtime.release(pool)


def run_take(folder, state, indices, strict):
    try:
        if isinstance(indices, tuple):
            return run_pair(folder, state, indices)
        synthesize_group(folder, state, indices, strict)
    except Exception as exc:
        key = folder.name
        with runtime.lock:
            batch = runtime.batches[key]
            failures = batch.setdefault("failures", {})
            for i in indices:
                if batch["tokens"].get(i) == state["version"] and runtime.progress[key][
                    i
                ] not in ("done", "cancelled"):
                    runtime.progress[key][i] = "failed"
                    failures[i] = str(exc) or type(exc).__name__
            if failures:
                runtime.errors[key] = next(iter(failures.values()))
            notify_queue()
        raise
    finally:
        with runtime.lock:
            key = folder.name
            try:
                journal.checkpoint(folder, runtime.batches[key], runtime.progress[key])
            except OSError:
                log.exception("queue.checkpoint.failed id=%s", key)


def synthesize_group(folder, state, indices, strict):
    if len(indices) > 1:
        try:
            return continuous_take(folder, state, indices)
        except SplitError:
            if strict:
                raise
            log.debug("continuous.fallback id=%s fragments=%s", folder.name, indices)
    for i in indices:
        row = state["rows"][i]
        tracked(
            folder,
            row.get("speaker") or state["voice"],
            i,
            dict(row, **{k: v for k, v in state.items() if k.startswith("_")}),
            state["version"],
        )


class SplitError(ValueError):
    pass


def continuous_take(folder, state, indices):
    key, token = folder.name, state["version"]
    rows = state["rows"]
    voice = rows[indices[0]].get("speaker") or state["voice"]
    texts = [rows[i].get("spoken", rows[i]["text"]) for i in indices]
    if not wait_ready(key, indices, token):
        return
    pool = acquire_voice(voice, state)
    try:
        with runtime.lock:
            wait_ready(key, indices, token)
            if not all(live(key, i, token) for i in indices):
                return
            runtime.progress[key].update(dict.fromkeys(indices, "running"))
            notify_queue()
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            take = Path(tmp) / "take.wav"
            text = neural.continuous_text(texts)
            log.debug(
                "continuous.start id=%s fragments=%s voice=%s", key, indices, voice
            )
            if settings.WINDOWS:
                render([plain(text)], take, voice, 1)
            else:
                gpu_synthesis(pool, text, take, voice, state.get("_profile"))
            files = [recording(folder, i, rows[i]) for i in indices]
            staged = [Path(tmp) / path.name for path in files]
            try:
                neural.split_take(take, texts, staged)
            except ValueError as exc:
                raise SplitError(str(exc)) from exc
            with runtime.lock:
                if not all(live(key, i, token) for i in indices):
                    return
                backups = {}
                written = []
                try:
                    for part, dest in zip(staged, files):
                        if dest.exists():
                            backup = part.with_suffix(".bak")
                            shutil.copyfile(dest, backup)
                            backups[dest] = backup
                        part.replace(dest)
                        written.append(dest)
                except OSError:
                    for dest in written:
                        if dest in backups:
                            backups[dest].replace(dest)
                        else:
                            dest.unlink(missing_ok=True)
                    raise
                for i, dest in zip(indices, files):
                    clear_audio(folder, rows[i].get("slot", i), keep=dest)
                    runtime.progress[key][i] = "done"
                    runtime.completed(key, i, [dest])
                (folder / "chapter.wav").unlink(missing_ok=True)
                notify_queue()
    except SplitError:
        with runtime.lock:
            if not all(live(key, i, token) for i in indices):
                return
            runtime.progress[key].update(dict.fromkeys(indices, "queued"))
            notify_queue()
        raise
    except Exception:
        with runtime.lock:
            if not all(live(key, i, token) for i in indices):
                return
            runtime.progress[key].update(dict.fromkeys(indices, "failed"))
            notify_queue()
        raise
    finally:
        runtime.release(pool)
