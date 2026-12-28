"""Isolated GPU acceptance run in audiogen:qwen, with a scratch DATA_DIR."""

import argparse
import hashlib
import time
import wave
from pathlib import Path

import neural
from studio_app import api, runtime, settings, synthesis, voice_design, voice_profiles

SAMPLE = "К вечеру ветер стих. За рекой зажглись первые огни, и мы увидели дорогу домой."
DESCRIPTIONS = (
    "Мужчина лет пятидесяти. Низкий тёплый голос, неторопливый, спокойный рассказчик.",
    "Женщина с высоким звонким голосом. Говорит энергично и радостно, с живой интонацией.",
)
PHRASES = (
    "Зачем вы оставили окно открытым?",
    "На берегу уже собрались все наши друзья.",
    "Стойте! — крикнул я. — Мы забыли ключи.",
)


def check(path):
    with wave.open(str(path)) as stream:
        samples = stream.readframes(stream.getnframes())
        assert stream.getframerate() > 0 and any(samples), path
        print(path.name, round(stream.getnframes() / stream.getframerate(), 2), "с")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wait(draft_id):
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        status = api.dispatch("voice-design-status", dict(draftId=draft_id))
        results = status["variants"] + ([status["preview"]] if status["preview"] else [])
        if all(r["status"] in ("ready", "error") for r in results):
            for result in results:
                if result["status"] == "error":
                    raise RuntimeError(result["error"])
            return status
        time.sleep(0.5)
    api.dispatch("voice-design-cancel", dict(draftId=draft_id))
    raise TimeoutError("Не удалось дождаться записи")


def create():
    for index, description in enumerate(DESCRIPTIONS):
        draft = api.dispatch(
            "voice-design-start", dict(description=description, text=SAMPLE)
        )["draftId"]
        variants = wait(draft)["variants"]
        hashes = []
        for n, variant in enumerate(variants):
            path = settings.ROOT / f"sample-{index}-{n}.wav"
            path.write_bytes(voice_design.audio(draft, variant["variantId"]))
            hashes.append(check(path))
        assert len(set(hashes)) == 3
        choice = dict(draftId=draft, variantId=variants[1]["variantId"])
        api.dispatch("voice-design-preview", dict(choice, text="Когда прибудет поезд?"))
        preview = wait(draft)["preview"]
        path = settings.ROOT / f"preview-{index}.wav"
        path.write_bytes(voice_design.audio(draft, preview["previewId"]))
        check(path)
        result = api.dispatch("voice-design-save", dict(choice, name=f"Диктор {index}"))
        assert check(voice_profiles.resolve(result["id"])[0]) == hashes[1]


def read():
    voices = [v for v in settings.VOICES if voice_profiles.is_designed(v)]
    assert len(voices) == 2
    for index, voice in enumerate(voices):
        reference, text = voice_profiles.resolve(voice)
        assert text == SAMPLE
        assert check(reference) == check(settings.ROOT / f"sample-{index}-1.wav")
        for i, phrase in enumerate(PHRASES):
            target = settings.ROOT / f"reading-{index}-{i}.wav"
            pool = synthesis.acquire_voice(voice, {})
            try:
                synthesis.gpu_synthesis(pool, phrase, target, voice, "narrator")
            finally:
                runtime.release(pool)
            check(target)
    state = api.dispatch("open", dict(book="demo.fb2", voice=voices[0], chapter=1))
    state["rows"][0]["speaker"] = "Ryan"
    state = api.dispatch("generate", api.dispatch("save", state))
    assert state["compiled"], state["error"]
    check(settings.OUT / state["id"] / "chapter.wav")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["create", "read"])
    phase = parser.parse_args().phase
    if settings.ROOT != Path("/voice-check"):
        raise SystemExit("Требуется отдельный DATA_DIR=/voice-check")
    if phase == "create" and settings.OUT.exists():
        raise SystemExit("Для создания нужен новый каталог")
    settings.load_voices()
    runtime.devices.cards = runtime.devices.cards[:1]
    for kind in (("design", "base") if phase == "create" else ("base", "custom")):
        neural.check_weights(kind)
        print(kind, neural.model_revision(kind))
    (create if phase == "create" else read)()
    print("OK", phase)
