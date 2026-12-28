"""Run in the existing benchmark-full container with /results mounted."""

import html
import json
from datetime import datetime
from pathlib import Path


def source(root):
    for path in sorted(root.glob("*/input.json"), reverse=True):
        data = json.loads(path.read_text(encoding="utf8"))
        for i, text in enumerate(data["texts"], 1):
            if "тот самый мюнхгаузен" in text.lower():
                return text, data["speaker"], data["seed"] + i, path.parent.name, i
    return "Тот самый Мюнхгаузен", "Ryan", 43, "пример", 1


def variants(text):
    import neural

    original, style, *_ = neural.prepare_take(text)
    phrase = "Тот самый Мюнхгаузен"
    line = original if original.rstrip(".").lower() == phrase.lower() else phrase
    yield "Исходный фрагмент", original, style
    yield "Отдельная фраза без точки", line.rstrip("."), style
    yield "С точкой", line.rstrip(".") + ".", style
    yield "Без инструкции", line.rstrip(".") + ".", ""
    yield (
        "Краткая инструкция",
        line.rstrip(".") + ".",
        "Read naturally in Russian at a normal conversational pace.",
    )
    yield "В контексте", "Это был тот самый Мюнхгаузен, о котором мы говорили.", style
    yield "Пробное произношение", "Тот самый Мюнхгаузэн.", style


def main():
    import neural
    import soundfile as sf
    import torch
    from faster_qwen3_tts import FasterQwen3TTS

    root = Path("/results")
    text, voice, seed, run, index = source(root)
    print(run, index, voice, repr(text))
    folder = root / datetime.now().strftime("phrase-%Y%m%d-%H%M%S")
    folder.mkdir()
    torch.cuda.set_device(0)
    torch.set_num_threads(2)
    model = FasterQwen3TTS.from_pretrained(
        str(neural.WEIGHTS),
        device="cuda:0",
        dtype=torch.bfloat16,
        attn_implementation="sdpa",
        local_files_only=True,
    )
    options = {
        k: v for k, v in neural.SAMPLING.items() if not k.startswith("subtalker_")
    }
    page = [
        "<!doctype html><meta charset=utf-8><title>Мюнхгаузен</title>",
        "<style>body{font:18px system-ui;margin:3vw}audio{margin:8px}</style>",
        f"<h1>{html.escape(run)} · №{index} · {html.escape(voice)}</h1>",
    ]
    seen = set()
    with torch.inference_mode():
        for n, (label, line, style) in enumerate(variants(text)):
            if (line, style) in seen:
                continue
            seen.add((line, style))
            page.append(f"<h3>{label}</h3><p>{html.escape(line)}</p>")
            for key in (seed, seed + 1, seed + 2):
                torch.manual_seed(key)
                waves, rate = model.generate_custom_voice(
                    text=line,
                    speaker=voice,
                    language="Russian",
                    instruct=style,
                    max_new_tokens=512,
                    **options,
                )
                name = f"{n}-{key}.wav"
                sf.write(folder / name, waves[0], rate)
                page.append(f'<audio controls src="{name}"></audio>')
                print(name, round(len(waves[0]) / rate, 2))
            (folder / "index.html").write_text("\n".join(page), encoding="utf8")
    print(folder)


if __name__ == "__main__":
    main()
