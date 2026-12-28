"""Ephemeral VoiceDesign jobs. Only explicitly saved samples enter the catalogue."""

import re
import secrets
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import neural
from . import runtime, settings, voice_profiles

executor = ThreadPoolExecutor(2, thread_name_prefix="voice-design")
lock = threading.RLock()
drafts = {}
expiry_timer = None
ID = re.compile("[0-9a-f]{32}")


def token():
    return secrets.token_hex(16)


def capabilities():
    result = {"enabled": not settings.WINDOWS}
    for kind in ("design", "base"):
        result[kind] = False
        if not settings.WINDOWS:
            try:
                neural.check_weights(kind)
                result[kind] = True
            except OSError:
                pass
    return result


def field(data, key, low, high):
    value = data.get(key)
    if not isinstance(value, str) or not low <= len(value.strip()) <= high:
        raise ValueError(f"Допустимая длина поля — от {low} до {high} символов.")
    return value.strip()


def identifier(data, key):
    value = data.get(key)
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("Неизвестный идентификатор образца.")
    return value


def folder(draft):
    return settings.OUT / "voice-drafts" / draft["draftId"]


def records(draft):
    return draft["variants"] + draft["previous"] + (
        [draft["preview"]] if draft["preview"] else []
    )


def snapshot(draft):
    return dict(
        draftId=draft["draftId"],
        runId=draft["runId"],
        variants=[dict(v) for v in draft["variants"]],
        previous=[dict(v) for v in draft["previous"]],
        preview=dict(draft["preview"]) if draft["preview"] else None,
    )


def discard(draft):
    drafts.pop(draft["draftId"], None)
    if not draft["active"]:
        shutil.rmtree(folder(draft), ignore_errors=True)


def cleanup():
    """Run before serving requests. Temporary jobs never survive a restart."""
    for path in (settings.OUT / "voice-drafts").glob("*"):
        if ID.fullmatch(path.name) and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)


def expire():
    global expiry_timer
    with lock:
        expiry_timer = None
        now = time.monotonic()
        for draft in list(drafts.values()):
            if not draft["active"] and now - draft["touched"] > 3600:
                discard(draft)
        if drafts:
            schedule_expiry()


def schedule_expiry():
    global expiry_timer
    if expiry_timer is None:
        expiry_timer = threading.Timer(600, expire)
        expiry_timer.daemon = True
        expiry_timer.start()


def audio(draft_id, audio_id):
    with lock:
        draft = drafts.get(draft_id)
        if draft and any(
            item["status"] == "ready"
            and (item.get("previewId") or item["variantId"]) == audio_id
            for item in records(draft)
        ):
            try:
                return (folder(draft) / f"{audio_id}.wav").read_bytes()
            except FileNotFoundError:
                pass
    return None


def current(draft):
    with lock:
        return drafts.get(draft["draftId"]) is draft


def generate(draft, item, ref=None):
    kind = "base" if ref else "design"
    uid = item.get("previewId") or item["variantId"]
    path = folder(draft) / f"{uid}.wav"
    while current(draft):
        with runtime.queue_changed:
            if runtime.paused:
                runtime.queue_changed.wait(timeout=1)
                continue
        pool = runtime.acquire("sdpa", kind)
        try:
            with runtime.lock:
                if runtime.paused:
                    continue
            with lock:
                if not current(draft):
                    return
                item["status"] = "running"
            if ref:
                source = folder(draft) / (ref["variantId"] + ".wav")
                pool.submit(
                    neural.synthesize_clone, item["text"], path, source, ref["text"],
                    "narrator", None,
                ).result()
            else:
                pool.submit(
                    neural.synthesize_design, item["text"], path, item["description"]
                ).result()
            with lock:
                if not current(draft):
                    return
                if not ref:
                    for old in draft["previous"]:
                        (folder(draft) / (old["variantId"] + ".wav")).unlink(missing_ok=True)
                    draft["previous"] = []
                item.update(status="ready", url=f"/voice-design/{draft['draftId']}/{uid}.wav")
            return
        finally:
            runtime.release(pool)


def run(draft, items, ref=None):
    try:
        for item in items:
            if not current(draft):
                break
            try:
                generate(draft, item, ref)
            except Exception as exc:
                neural.log.exception("voice.design.failed")
                reason = str(exc)
                if "out of memory" in reason.lower():
                    reason = "Недостаточно видеопамяти. Повторите после освобождения GPU."
                with lock:
                    item.update(status="error", error=reason or "Ошибка синтеза.")
    finally:
        with lock:
            draft["active"] = False
            if not current(draft):
                shutil.rmtree(folder(draft), ignore_errors=True)


def dispatch(action, data):
    if settings.WINDOWS:
        raise ValueError("Создание голосов доступно только в студии Qwen.")
    with lock:
        draft = None
        if action != "voice-design-start" or data.get("draftId") is not None:
            key = identifier(data, "draftId")
            draft = drafts.get(key)
            if action == "voice-design-cancel":
                if draft:
                    discard(draft)
                return {}
            if action == "voice-design-save":
                existing = voice_profiles.saved(key, identifier(data, "variantId"))
                if existing:
                    return existing
            if not draft:
                raise ValueError("Черновик недоступен. Создайте варианты заново.")
            draft["touched"] = time.monotonic()
            if action == "voice-design-status":
                return snapshot(draft)
            if draft["active"]:
                raise ValueError("Дождитесь окончания генерации.")

        ref = None
        if action == "voice-design-start":
            description = field(data, "description", 1, 500)
            text = field(data, "text", 40, 240)
            for kind in ("design", "base"):
                neural.check_weights(kind)
            if not draft:
                draft = dict(draftId=token(), variants=[], previous=[], preview=None)
                folder(draft).mkdir(parents=True)
                if not drafts:
                    schedule_expiry()
                drafts[draft["draftId"]] = draft
            draft["previous"] = [
                v for v in draft["variants"] if v["status"] == "ready"
            ] or draft["previous"]
            items = [
                dict(variantId=token(), status="queued", text=text,
                     description=description, url=None, error=None,
                     revision=neural.model_revision("design"))
                for _ in range(3)
            ]
            draft.update(runId=token(), variants=items)
        elif action in ("voice-design-preview", "voice-design-save"):
            variant = identifier(data, "variantId")
            ref = next((v for v in draft["variants"] + draft["previous"]
                        if v["variantId"] == variant and v["status"] == "ready"), None)
            if not ref:
                raise ValueError("Выберите готовый вариант этого черновика.")
            if action == "voice-design-save":
                result = voice_profiles.save(
                    key, variant, field(data, "name", 1, 60), ref["description"],
                    ref["text"], folder(draft) / (variant + ".wav"), ref["revision"],
                    neural.model_revision("base"),
                )
                discard(draft)
                return result
            neural.check_weights("base")
            items = [dict(previewId=token(), variantId=variant, status="queued",
                          text=field(data, "text", 1, 240), url=None, error=None)]
        else:
            raise ValueError("Неизвестная операция с голосом.")
        if draft["preview"]:
            (folder(draft) / (draft["preview"]["previewId"] + ".wav")).unlink(missing_ok=True)
        draft.update(preview=items[0] if ref else None, active=True, touched=time.monotonic())
        executor.submit(run, draft, items, ref)
        return snapshot(draft)
