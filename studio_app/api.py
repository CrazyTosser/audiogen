import io
from hashlib import sha256

import neural
from . import history, projects, queue_store, runtime, structure
from . import settings, store, voice_design
from .lexicon import apply_accents, edit_accent
from .library import SCENE_TITLE, books, normalized_rows, prepared
from .projects import (
    EmptyChapter,
    alternatives,
    chapter_state,
    clear_audio,
    load,
    open_chapter,
    project_key,
    recording,
    save,
    view,
)
from .queue_manager import cancel, process_chapter, queue_assembly, queue_fragments
from .runtime import notify_queue
from audiogen import chapters
from neural import log
from preparation import dictionary, first_content
from prosody import plain


def options(data):
    engine = data.get("engine", "sdpa-b2")
    profile = data.get("profile", "narrator")
    if engine not in ("sdpa-b2", "faster") or profile not in neural.PROFILES:
        raise ValueError("Неизвестный движок или профиль.")
    return dict(engine=engine, profile=profile)


def enqueue_book(data):
    book = books()[data["book"]]
    voice = data["voice"]
    if voice not in settings.VOICES:
        raise ValueError("Неизвестный голос.")
    raw = book.read_bytes()
    sections = list(chapters(io.BytesIO(raw)))
    chosen = data["chapters"]
    if chosen == "all":
        chosen = list(range(1, len(sections) + 1))
    if (
        not isinstance(chosen, list)
        or not chosen
        or not all(type(n) is int and 1 <= n <= len(sections) for n in chosen)
    ):
        raise ValueError("Выберите главы из этой книги.")
    digest = sha256(raw)
    rules = dictionary(book.with_suffix(".json"))
    cache = prepared(raw, rules)
    result = dict(queued=[], ready=[], active=[], skipped=[], failed={})
    for n in sorted(set(chosen)):
        try:

            metadata = {}

            def prepare():
                return normalized_rows(
                    book, raw, rules, n, cache=cache, lines=sections[n - 1], metadata=metadata
                )

            with runtime.lock:
                current = chapter_state(book, voice, n, rules, digest, prepare, metadata)
                if current["active"]:
                    result["active"].append(n)
                elif current["compiled"]:
                    result["ready"].append(n)
                else:
                    dispatch(
                        "enqueue",
                        dict(
                            id=current["id"],
                            version=current["version"],
                            continuous=data.get("continuous", False),
                            **options(data),
                        ),
                    )
                    result["queued"].append(n)
        except EmptyChapter:
            result["skipped"].append(n)
        except Exception as exc:
            log.exception("batch.failed book=%s chapter=%d", book.name, n)
            result["failed"][n] = str(exc) or type(exc).__name__
    log.debug(
        "batch.result book=%s voice=%s counts=%s",
        book.name,
        voice,
        {k: len(v) for k, v in result.items()},
    )
    return result


def chapter_list(book, voice):
    if voice is not None and voice not in settings.VOICES:
        raise ValueError("Неизвестный голос.")
    raw = book.read_bytes()
    digest = sha256(raw)
    rules = dictionary(book.with_suffix(".json"))
    titles = []
    disabled = []
    for n, lines in enumerate(chapters(io.BytesIO(raw)), 1):
        title = first_content(lines, rules)
        if not title and voice is not None:
            with runtime.lock:
                folder = settings.OUT / project_key(book, voice, n, rules, digest)
                if store.exists(folder / "state.json"):
                    saved = load(folder)["rows"]
                    if saved:
                        title = saved[0]["text"]
            if not title:
                disabled.append(n)
        titles.append(title[:70] or SCENE_TITLE)
    return titles if voice is None else dict(titles=titles, disabled=disabled)


def _checkpoint(state):
    state["checkpoint"] = state["rows"]
    state["_checkpoint_base"] = state.get("normalization")
    state["_checkpoint_layout"] = _layout(state)


def _layout(state):
    return {k: state[k] for k in ("deletedOrigins", "_manual_layout") if k in state}


def _reset_history(folder, state):
    store.put_many({folder / "state.json": state}, remove=[folder / "history.json"])
    history.collect()


def _structure(folder, state, command, allow_loss, checkpoint=False):
    proposed = structure.edit_state(state, command)
    after = projects.audio_impact(folder, state, proposed, structural=True)["state"]
    if checkpoint:
        _checkpoint(after)
    result = history.commit(folder, state, after, allow_loss=allow_loss)
    runtime.errors.pop(folder.name, None)
    return view(folder, result)


def dispatch(action, data):
    if action.startswith("project-"):
        from . import transfer_api
        return transfer_api.dispatch(action, data)
    if action.startswith("renorm-"):
        from .renormalization import dispatch as renormalize

        return renormalize(action, data)
    if action == "enqueue-book":
        return enqueue_book(data)
    if action == "queue-pause":
        return runtime.set_paused(data.get("paused"))
    if action == "runtime":
        with runtime.lock:
            return dict(
                engine="Windows Speech" if settings.WINDOWS else "Qwen3-TTS",
                started=runtime.started,
                paused=runtime.paused,
                workers=list(runtime.worker_stats.values()),
                chapters=len(runtime.busy),
                **runtime.metrics(),
            )
    if action.startswith("voice-design-"):
        return voice_design.dispatch(action, data)
    if action == "library":
        return dict(
            books=list(books()), **settings.voice_catalog(),
            voiceDesign=voice_design.capabilities(),
        )
    if action == "chapters":
        return chapter_list(books()[data["book"]], data.get("voice"))
    if action == "open":
        return open_chapter(data)
    key = data["id"]
    if len(key) != 24 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("Неизвестный проект")
    folder = settings.OUT / key
    with runtime.lock:
        if action == "cancel":
            return cancel(key, data)
        history.finish_pending(folder)
        state = load(folder)
        structural = action in ("structure", "undo", "redo") or (action == "save" and "merge" in data)
        reset = action in ("restore", "switch", "clear-audio")
        allow_loss = data.get("allowLoss") is True
        if structural or reset:
            if (key in runtime.busy or key in runtime.pending_runs or key in runtime.batches
                    or ((settings.OUT / "queue.sqlite").is_file()
                        and folder in queue_store.folders(settings.OUT))):
                raise ValueError("Глава в очереди, озвучивается или собирается.")
            if type(data.get("version")) is not int or data["version"] != state["version"]:
                raise ValueError("Глава изменена. Обновите страницу.")
            if reset and not allow_loss:
                depths = history.summary(folder)
                if depths["undoDepth"] or depths["redoDepth"]:
                    raise ValueError("Будет удалена история правок главы. Продолжить?")
        if action in ("undo", "redo"):
            result = history.move(folder, action, data["version"],
                                  confirmed=data.get("confirmed") is True, allow_loss=allow_loss)
            runtime.errors.pop(key, None)
            return view(folder, result)
        if action == "structure":
            return _structure(folder, state, data.get("command"), allow_loss)
        if (
            key in runtime.busy
            and (not runtime.pending_runs[key] or runtime.batches[key]["cancelled"])
        ) or data["version"] != state["version"]:
            raise ValueError("Глава занята или изменена. Обновите страницу.")
        rows = state["rows"]
        if action == "accent":
            if runtime.batches and data.get("scope") == "global":
                raise ValueError(
                    "Дождитесь окончания озвучки перед изменением общего словаря."
                )
            if any(
                batch["book"] == state["book"] for batch in runtime.batches.values()
            ):
                raise ValueError("Дождитесь окончания озвучки этой книги.")
            edit_accent(state, data)
            if apply_accents(state):
                (folder / "chapter.wav").unlink(missing_ok=True)
            state["version"] += 1
            save(folder, state)
            return view(folder, state)
        if action == "clear-audio":
            if key in runtime.busy:
                raise ValueError("Дождитесь окончания озвучки главы.")
            clear_audio(folder)
            runtime.errors.pop(key, None)
            state["version"] += 1
            _reset_history(folder, state)
            return view(folder, state)
        if action in ("restore", "switch", "checkpoint"):
            if action == "checkpoint":
                _checkpoint(state)
            else:
                if key in runtime.busy:
                    raise ValueError(
                        "Этот голос сейчас озвучивает главу. Дождитесь завершения."
                    )
                layout = {}
                if action == "restore":
                    layout = state.get("_checkpoint_layout", {})
                    if "checkpoint" not in state:
                        raise ValueError("Нет сохранённой копии.")
                    replacement = state["checkpoint"]
                    base = state.get("_checkpoint_base")
                else:
                    book = books()[state["book"]]
                    raw = book.read_bytes()
                    rules = dictionary(book.with_suffix(".json"))
                    n = state["chapter"]

                    def project(voice):
                        return project_key(book, voice, n, rules, sha256(raw))

                    if (
                        project(state["voice"]) != key
                        or data["sourceVoice"] not in settings.VOICES
                    ):
                        raise ValueError(
                            "Книга или словарь изменены. Откройте главу заново."
                        )
                    if data["mode"] == "keep":
                        source = load(settings.OUT / project(data["sourceVoice"]))
                        if source["version"] != data["sourceVersion"]:
                            raise ValueError(
                                "Исходная глава изменилась. Откройте её заново."
                            )
                        layout = _layout(source)
                        replacement = source["rows"]
                        base = source.get("normalization")
                    elif data["mode"] == "reset":
                        base = {}
                        replacement = normalized_rows(book, raw, rules, n, metadata=base)
                        base["rows"] = [row.copy() for row in replacement]
                        if not replacement:
                            raise ValueError("В главе нет текста для озвучки")
                    else:
                        raise ValueError("Неизвестный режим смены голоса.")
                if replacement != rows:
                    if action == "switch":
                        if "checkpoint" not in state:
                            _checkpoint(state)
                    state["rows"] = replacement
                    apply_accents(state)
                    (folder / "chapter.wav").unlink(missing_ok=True)
                    runtime.errors.pop(key, None)
                for field in ("deletedOrigins", "_manual_layout"):
                    state.pop(field, None)
                state.update(layout)
                if base:
                    state["normalization"] = base
                else:
                    state.pop("normalization", None)
            state["version"] += 1
            if key in runtime.busy:
                runtime.batches[key]["version"] = state["version"]
                notify_queue()
            if reset:
                _reset_history(folder, state)
            else:
                save(folder, state)
            return view(folder, state)
        occupied = {
            i
            for i, job in runtime.progress.get(key, {}).items()
            if job in ("queued", "running")
        }
        index = data.get("index")
        if action == "choose-take":
            if (
                key in runtime.busy
                or type(index) is not int
                or not 0 <= index < len(rows)
            ):
                raise ValueError("Дождитесь завершения озвучки главы.")
            row = rows[index]
            dest = recording(folder, index, row)
            name = data.get("take")
            if (
                name not in alternatives(dest)
                or not isinstance(name, str)
                or name != folder.joinpath(name).name
            ):
                raise ValueError("Дубль устарел.")
            (folder / name).replace(dest)
            clear_audio(folder, row.get("slot", index), keep=dest)
            (folder / "chapter.wav").unlink(missing_ok=True)
            state["version"] += 1
            save(folder, state)
            queue_assembly(folder, state)
            return view(folder, state)
        accents_changed = (
            action in ("generate", "enqueue")
            and key not in runtime.busy
            and apply_accents(state)
        )
        group = data.get("group") if action in ("generate", "enqueue") else None
        if group is not None:
            if (
                index is not None
                or not isinstance(group, list)
                or not 2 <= len(group) <= 4
                or not all(type(i) is int and 0 <= i < len(rows) for i in group)
                or any(b != a + 1 for a, b in zip(group, group[1:]))
            ):
                raise ValueError("Выберите от двух до четырёх соседних строк.")
            if len({rows[i].get("speaker") or state["voice"] for i in group}) != 1:
                raise ValueError("Выберите фрагменты с одним голосом.")
            if (
                len(
                    neural.continuous_text(
                        [rows[i].get("spoken", rows[i]["text"]) for i in group]
                    )
                )
                > 480
            ):
                raise ValueError("Для одного дубля выберите до 480 символов.")
        if action in ("generate", "enqueue"):
            if key in runtime.busy and any(
                index in g for g in runtime.batches[key]["groups"]
            ):
                raise ValueError("Дождитесь окончания общего дубля.")
            if index is not None and (
                type(index) is not int or not 0 <= index < len(rows)
            ):
                raise ValueError("Неверный номер фрагмента.")
            config = options(data)
            takes = data.get("takes", 1)
            mixed = data.get("mixed", False)
            if type(mixed) is not bool or (mixed and takes == 1):
                raise ValueError("Смешанный режим доступен для нескольких дублей.")
            if (
                type(takes) is not int
                or not 1 <= takes <= 5
                or (takes > 1 and index is None)
            ):
                raise ValueError(
                    "Для дублей выберите один фрагмент и до пяти вариантов."
                )
            if index in occupied or (index is None and key in runtime.busy):
                raise ValueError("Задание уже в очереди.")
        if action == "save":
            new = data["rows"]
            if len(new) != len(rows) or not all(
                isinstance(r["text"], str)
                and plain(r["text"]).strip()
                and len(r["text"]) <= 240
                and type(r["gap"]) is int
                and 0 <= r["gap"] <= 10000
                for r in new
            ):
                raise ValueError(
                    "Введите от 1 до 240 символов и паузу от 0 до 10000 мс."
                )
            new[-1]["gap"] = 0
            if any(r.get("speaker", "") not in ["", *settings.VOICES] for r in new):
                raise ValueError("Неизвестный голос фрагмента.")
            updated = [
                dict(
                    text=r["text"],
                    gap=r["gap"],
                    slot=rows[i].get("slot", i),
                    speaker=r.get("speaker", ""),
                )
                for i, r in enumerate(new)
            ]
            for original, row in zip(rows, updated):
                for field in ("origin", "between"):
                    if field in original:
                        row[field] = original[field]
                if original.get("scene_after"):
                    row["scene_after"] = True
            if occupied and (
                "merge" in data
                or len(occupied) == len(rows)
                or any(
                    updated[i]["speaker"] != rows[i].get("speaker", "")
                    or updated[i]["text"] != rows[i]["text"]
                    or updated[i]["gap"] != rows[i]["gap"]
                    for i in occupied
                )
            ):
                raise ValueError(
                    "Нельзя менять занятые фрагменты или объединять строки во время озвучки."
                )
            state["rows"] = updated
            if "merge" in data:
                apply_accents(state)
                return _structure(folder, state, dict(kind="merge", indices=data["merge"]),
                                  allow_loss, data.get("checkpoint"))
            apply_accents(state)
            if data.get("checkpoint"):
                _checkpoint(state)
        elif action not in ("generate", "enqueue"):
            raise ValueError("Неизвестное действие")
        if key not in runtime.busy:
            runtime.errors.pop(key, None)
        if action == "save" or accents_changed:
            (folder / "chapter.wav").unlink(missing_ok=True)
        state["version"] += 1
        save(folder, state)
        if key in runtime.busy:
            runtime.batches[key]["version"] = state["version"]
        if action == "save":
            if key in runtime.busy:
                notify_queue()
            return view(folder, state)
        state.update(
            _engine=config["engine"],
            _profile=config["profile"],
            _takes=takes,
            _mixed=mixed,
        )
        groups = queue_fragments(folder, state, index, group, data.get("continuous"))
        if not groups:
            assembly = queue_assembly(folder, state)
        if action == "enqueue":
            if groups:
                runtime.background.submit(
                    process_chapter, folder, state, groups, bool(group)
                )
            return view(folder, state)
    if groups:
        assembly = process_chapter(folder, state, groups, bool(group))
    if assembly is not None:
        assembly.result()
    with runtime.lock:
        return view(folder, load(folder))
