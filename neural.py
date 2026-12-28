import argparse
import logging
import os
import time

import re
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from contextlib import ExitStack
from hashlib import sha256
import multiprocessing
from pathlib import Path
from collections import deque
import sqlite3
from preparation import dictionary
from prosody import DEFAULTS, fragments, plain
from studio_app import store
import wave

from audiogen import chapters

log = logging.getLogger("audiogen")
if not log.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s pid=%(process)d %(threadName)s %(message)s"
        )
    )
    log.addHandler(handler)
    log.propagate = False
log.setLevel(os.getenv("AUDIOGEN_LOG_LEVEL", "DEBUG").upper())

MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
WEIGHTS = Path("/models/qwen")
MODELS = {
    "custom": MODEL,
    "design": "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
    "base": "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
}
STYLE = (
    "Continue reading the same Russian audiobook in a steady, neutral narrative voice. "
    "Maintain the same pitch range, timbre, volume and moderate speaking rate throughout. "
    "Use clear diction, restrained expression and natural sentence intonation. "
    "Keep vowels brief, including in short phrases. Do not dramatize or sing."
)
SAMPLING = dict(
    temperature=0.65,
    top_p=0.9,
    subtalker_temperature=0.7,
    subtalker_top_p=0.9,
    non_streaming_mode=True,
)


PROFILES = {
    "narrator": (
        0.5,
        0.9,
        "Use a calm conversational narrator's voice with natural pauses.",
    ),
    "stable": (0.3, 0.8, "Keep expression minimal and the pace even."),
    "expressive": (
        0.65,
        0.9,
        "Allow subtle natural breathing and emotion appropriate to the scene.",
    ),
}


def weights_path(kind="custom"):
    if kind not in MODELS:
        raise ValueError(f"Неизвестная модель Qwen: {kind}")
    return WEIGHTS if kind == "custom" else WEIGHTS.with_name(f"qwen-{kind}")


def model_revision(kind="custom"):
    return (weights_path(kind) / "revision.txt").read_text().strip()


def download_model(kind):
    from huggingface_hub import model_info, snapshot_download

    root = weights_path(kind)
    repo = MODELS[kind]
    revision = model_info(repo).sha
    marker = root / "revision.txt"
    marker.unlink(missing_ok=True)
    snapshot_download(repo, revision=revision, local_dir=root)
    marker.write_text(revision)


def check_weights(kind="custom"):
    root = weights_path(kind)
    required = ("config.json", "generation_config.json", "speech_tokenizer/config.json")
    missing = [name for name in required if not (root / name).is_file()]
    # Existing CustomVoice installations may predate revision markers.
    if kind != "custom" and (
        not (root / "revision.txt").is_file() or not model_revision(kind)
    ):
        missing.append("revision.txt")
    for folder in (root, root / "speech_tokenizer"):
        if not any(
            p.is_file() and p.stat().st_size
            for pattern in ("*.safetensors", "*.bin")
            for p in folder.glob(pattern)
        ):
            missing.append(str(folder / "*.safetensors"))
    if missing:
        command = "docker compose run --rm download"
        if kind != "custom":
            command += f" download --model {kind}"
        raise FileNotFoundError(
            f"Модель {MODELS[kind]} недоступна в {root}. Не найдены файлы: {', '.join(missing)}. "
            "Проверьте подключение /models в Docker Compose. AUDIOGEN_MODELS_DIR должен "
            f"указывать на папку, содержащую {root.name}. Если весов нет, выполните {command}."
        )


def initialize(index, attention=None, kind="custom"):
    global model, gpu_index
    check_weights(kind)
    gpu_index = index
    import torch
    from qwen_tts import Qwen3TTSModel

    if not torch.cuda.is_available() or torch.cuda.device_count() <= index:
        raise RuntimeError(
            f"CUDA worker {index} unavailable, visible GPUs: {torch.cuda.device_count()}"
        )
    torch.cuda.set_device(index)
    torch.set_num_threads(2)
    attention = attention or os.getenv("AUDIOGEN_ATTN", "sdpa")
    if attention not in ("sdpa", "eager", "flash_attention_2"):
        raise ValueError("AUDIOGEN_ATTN must be sdpa, eager or flash_attention_2")
    start = time.monotonic()
    log.debug("model.load gpu=%s device=%s kind=%s", index, torch.cuda.get_device_name(index), kind)
    model = Qwen3TTSModel.from_pretrained(
        str(weights_path(kind)),
        device_map=f"cuda:{index}",
        dtype=torch.bfloat16,
        attn_implementation=attention,
        local_files_only=True,
    )
    core = model.model
    core.eval()
    for name, module in (("generator", core), ("codec", core.speech_tokenizer.model)):
        devices = {str(param.device) for param in module.parameters()}
        if devices != {f"cuda:{index}"}:
            raise RuntimeError(f"{name} expected cuda:{index}, found {devices}")
        log.info(
            "model.device gpu=%d component=%s dtype=%s",
            index,
            name,
            next(module.parameters()).dtype,
        )
    log.info(
        "model.ready gpu=%s attention=%s allocated_mib=%.0f kind=%s elapsed=%.2f",
        index,
        attention,
        torch.cuda.memory_allocated(index) / 2**20,
        kind,
        time.monotonic() - start,
    )


def narration_prompt(text):
    # Accent marks are editor metadata, never part of the spoken input.
    hints = []
    for match in re.finditer(r"[а-яёА-ЯЁ\u0301\u0341]+", text):
        marked = match[0].replace("\u0341", "\u0301")
        word = plain(marked)
        if "\u0301" in marked:
            pos = marked.index("\u0301") - 1
        elif re.fullmatch(
            r"к[эе]мбридж(?:а|у|е|ем|ом|ский|ская|ское|ского|ском|ские|ских)?",
            word,
            re.I,
        ):
            pos = 1
        else:
            continue
        if pos < 0 or word[pos].lower() not in "аеёиоуыэюя":
            continue
        syllable = len(re.findall("[аеёиоуыэюя]", word[: pos + 1], re.I))
        if len(re.findall("[аеёиоуыэюя]", word, re.I)) > 1:
            hints.append(f"{word}: stress syllable {syllable}")
    style = STYLE
    if hints:
        style += (
            " Keep the same pace and vowel length. Russian word stress in reading order: "
            + "; ".join(hints)
            + "."
        )
    return plain(text).strip(), style


def prepare_take(text):
    text, style = narration_prompt(text)
    syllables = len(re.findall("[аеёиоуыэюя]", text, re.I))
    short = 1 <= syllables <= 4 and len(text.split()) <= 3 and len(text) <= 24
    if short and text[-1].isalnum():
        text += "."
    return text, style, syllables, short


def speech_limits(text, syllables):
    # Leave room for deliberate reading, pauses, and non-Cyrillic names.
    letters = sum(c.isalnum() for c in text)
    pauses = len(re.findall(r"[.,!?;:…—]+", text))
    seconds = max(4.5, 1.8 + 0.43 * max(syllables, letters / 3) + 0.4 * pauses)
    # 12.5 codec frames/s. A capped take should exceed the acceptance
    # threshold even after the decoder drops the last frame.
    return seconds, int((seconds + 1) * 12.5) + 1


def generation_options(text, profile, temperature, guard):
    text, style, syllables, short = prepare_take(text)
    limit, tokens = speech_limits(text, syllables)
    options = dict(SAMPLING)
    if profile:
        default_temp, top_p, instruction = PROFILES[profile]
        options.update(
            temperature=default_temp if temperature is None else temperature,
            top_p=top_p,
        )
        style += " " + instruction
    if guard:
        options["max_new_tokens"] = tokens
    return text, style, syllables, short, limit, options


def render_qwen(
    text,
    speaker,
    job="",
    *,
    generate=None,
    first_take=None,
    guard=False,
    profile=None,
    temperature=None,
    voice_options=None,
):
    import numpy as np

    if generate is None:
        generate = model.generate_custom_voice
    spoken, style, syllables, short, limit, options = generation_options(
        text, profile, temperature, guard
    )
    if voice_options is None:
        voice_options = dict(speaker=speaker, instruct=style)
    # The Design reference must correspond exactly to the saved transcript.
    if "speaker" in voice_options or "ref_audio" in voice_options:
        text = spoken
    target = 0.20 + 0.24 * syllables
    attempts = 3 if short or guard else 1
    best = None
    for attempt in range(attempts):
        log.debug("tts.attempt job=%s attempt=%d short=%s", job, attempt + 1, short)
        if attempt == 0 and first_take is not None:
            samples, rate = first_take
        else:
            audio, rate = generate(
                text=text,
                language="Russian",
                **voice_options,
                **options,
            )
            samples = audio[0]
        log.debug("tts.output job=%s samples=%d rate=%d", job, samples.size, rate)
        if rate <= 0 or not samples.size or not np.isfinite(samples).all():
            continue
        if guard and samples.size / rate > limit:
            log.warning(
                "tts.too_long job=%s attempt=%d/%d seconds=%.2f limit=%.2f tokens=%d",
                job,
                attempt + 1,
                attempts,
                samples.size / rate,
                limit,
                options["max_new_tokens"],
            )
            continue
        if not short:
            return samples, rate
        # Ignore silence at the edges when comparing takes. Keep a margin
        # for quiet consonants and never cut the voiced part to a time limit.
        magnitude = np.abs(samples)
        active = np.flatnonzero(magnitude > max(0.0001, magnitude.max() * 0.006))
        if not active.size:
            continue
        start, stop = int(active[0]), int(active[-1]) + 1
        duration = (stop - start) / rate
        if guard and duration > max(1.25, 2 * target):
            log.warning(
                "tts.short_stretched job=%s attempt=%d/%d seconds=%.2f",
                job,
                attempt + 1,
                attempts,
                duration,
            )
            continue
        if duration < 0.09 * syllables:
            continue
        log.debug("tts.duration job=%s seconds=%.3f target=%.3f", job, duration, target)
        score = abs(duration - target)
        if best is None or score < best[0]:
            best = score, samples[max(0, start - rate // 16) : stop + rate // 10], rate
        if target * 0.55 <= duration <= target * 1.35:
            break
    if best is None:
        if guard:
            raise ValueError(
                f"Нет подходящего дубля после {attempts} попыток (лимит {limit:.1f} с)"
            )
        raise ValueError("Invalid or empty speech")
    return best[1], best[2]


def synthesize_pair(jobs, profile, *, generate):
    import torch

    start = time.monotonic()
    torch.cuda.reset_peak_memory_stats(gpu_index)
    prompts = [generation_options(text, profile, None, True) for text, _, _ in jobs]
    options = prompts[0][-1].copy()
    options["max_new_tokens"] = max(p[-1]["max_new_tokens"] for p in prompts)
    first = [None, None]
    with torch.inference_mode():
        try:
            waves, rate = generate(
                text=[p[0] for p in prompts],
                language=["Russian"] * 2,
                speaker=[j[2] for j in jobs],
                instruct=[p[1] for p in prompts],
                **options,
            )
            if len(waves) != 2:
                raise ValueError("Incomplete SDPA batch")
            first = [(samples, rate) for samples in waves]
        except torch.cuda.OutOfMemoryError:
            log.warning("sdpa.oom gpu=%d retry=single", gpu_index)
        if first[0] is None:
            torch.cuda.empty_cache()
        audio, errors = [], []
        for args, take in zip(jobs, first):
            try:
                result = synthesize(
                    *args,
                    profile,
                    generate=generate,
                    first_take=take,
                    batch_start=start,
                )
                audio.append(result["audio"])
                errors.append(None)
            except Exception as exc:
                log.exception("sdpa.item_failed path=%s", args[1])
                errors.append(str(exc) or type(exc).__name__)
    elapsed = time.monotonic() - start
    total = sum(audio)
    log.info("sdpa.saved gpu=%d audio=%.2f elapsed=%.2f", gpu_index, total, elapsed)
    return dict(
        gpu=gpu_index,
        pid=os.getpid(),
        audio=round(total, 2),
        elapsed=round(elapsed, 2),
        peak=round(torch.cuda.max_memory_allocated(gpu_index) / 2**20),
        rtf=round(elapsed / total, 3) if total else None,
        errors=errors,
    )


def synthesize_design(text, path, description, *, generate=None):
    return synthesize(
        text,
        path,
        "design",
        generate=generate if generate is not None else model.generate_voice_design,
        voice_options=dict(instruct=description),
    )


def synthesize_clone(
    text, path, ref_audio, ref_text, profile=None, temperature=None, *, generate=None
):
    return synthesize(
        text,
        path,
        "base",
        profile,
        temperature,
        generate=generate if generate is not None else model.generate_voice_clone,
        voice_options=dict(ref_audio=str(ref_audio), ref_text=ref_text),
    )


def synthesize(
    text,
    path,
    speaker,
    profile=None,
    temperature=None,
    *,
    generate=None,
    first_take=None,
    batch_start=None,
    voice_options=None,
):
    import soundfile as sf

    start = time.monotonic()
    log.debug("tts.start path=%s voice=%s chars=%d", path, speaker, len(text))
    import torch

    if batch_start is None:
        torch.cuda.reset_peak_memory_stats(gpu_index)
    else:
        start = batch_start
    with torch.inference_mode():
        samples, rate = render_qwen(
            text,
            speaker,
            path.name,
            guard=True,
            generate=generate,
            profile=profile,
            temperature=temperature,
            first_take=first_take,
            voice_options=voice_options,
        )
    temp = path.with_suffix(".tmp.wav")
    sf.write(temp, samples, rate, subtype="PCM_16")
    temp.replace(path)
    elapsed = time.monotonic() - start
    duration = len(samples) / rate
    log.info(
        "tts.saved path=%s duration=%.3f elapsed=%.3f gpu=%d rtf=%.2f peak_mib=%.0f",
        path,
        duration,
        elapsed,
        gpu_index,
        elapsed / duration,
        torch.cuda.max_memory_allocated(gpu_index) / 2**20,
    )
    return dict(
        gpu=gpu_index,
        pid=os.getpid(),
        audio=round(duration, 2),
        elapsed=round(elapsed, 2),
        peak=round(torch.cuda.max_memory_allocated(gpu_index) / 2**20),
        rtf=round(elapsed / duration, 2),
    )


def join(parts, target, gaps=None):
    log.debug("join.start target=%s parts=%d", target, len(parts))
    temp = target.with_suffix(".tmp.wav")
    with wave.open(str(temp), "wb") as out:
        for i, path in enumerate(parts):
            log.debug("join.part file=%s gap_ms=%d", path.name, gaps[i] if gaps else 0)
            with wave.open(str(path)) as src:
                if i == 0:
                    out.setparams(src.getparams())
                if src.getparams()[:3] != out.getparams()[:3] or not src.getnframes():
                    raise ValueError(path)
                remaining = src.getnframes()
                frame_size = src.getnchannels() * src.getsampwidth()
                while remaining:
                    chunk = src.readframes(min(remaining, 16384))
                    if not chunk or len(chunk) % frame_size:
                        raise ValueError(f"Truncated WAV: {path}")
                    out.writeframesraw(chunk)
                    remaining -= len(chunk) // frame_size
                if gaps and i + 1 < len(parts):
                    frames = round(src.getframerate() * gaps[i] / 1000)
                    out.writeframes(
                        bytes(frames * src.getnchannels() * src.getsampwidth())
                    )
    temp.replace(target)
    log.debug("join.done target=%s", target)


def dispatch(tasks, pools, db):
    pending = deque((task, 1) for task in tasks)
    idle = list(pools)
    running = {}
    finished = 0
    failed = []
    while pending or running:
        while idle and pending:
            pool = idle.pop()
            task, attempt = pending.popleft()
            db.execute(
                "UPDATE fragments SET status='running', attempts=?, error=NULL WHERE name=?",
                (attempt, task[1].name),
            )
            db.commit()
            log.debug("dispatch.start file=%s attempt=%d", task[1].name, attempt)
            running[pool.submit(synthesize, *task)] = pool, task, attempt
        for future in wait(running, return_when=FIRST_COMPLETED).done:
            pool, task, attempt = running.pop(future)
            idle.append(pool)
            name = task[1].name
            error = future.exception()
            if error is None:
                status = "done"
                finished += 1
                print(f"{finished}/{len(tasks)}")
            elif attempt < 3:
                status = "pending"
                pending.append((task, attempt + 1))
            else:
                status = "failed"
                failed.append(name)
            log.debug("dispatch.result file=%s status=%s error=%r", name, status, error)
            db.execute(
                "UPDATE fragments SET status=?, error=? WHERE name=?",
                (status, repr(error) if error else None, name),
            )
            db.commit()
    if failed:
        raise RuntimeError(f"Ошибки синтеза {failed}, см. queue.sqlite")


def run(book, speaker, output, pauses=None):
    root = output / "studio"
    rules = dictionary(book.with_suffix(".json"), root=root)
    revision = (WEIGHTS / "revision.txt").read_text().strip()
    version = b"".join(
        Path(__file__).with_name(f).read_bytes()
        for f in ("audiogen.py", "preparation.py", "prosody.py", "neural.py")
    )
    key = sha256(
        book.read_bytes()
        + version
        + repr((revision, speaker, STYLE, SAMPLING, rules)).encode()
    ).hexdigest()[:12]
    dest = output / f"{book.stem}_{speaker}_{key}"
    cache = dest / "parts"
    cache.mkdir(parents=True, exist_ok=True)
    print(dest)
    has_text = False
    plan = {}
    tasks = []
    for n, lines in enumerate(chapters(book), 1):
        target = dest / f"{n:04}.wav"
        items = list(fragments(lines, rules, pauses))
        log.debug("normalize.done chapter=%d rows=%d", n, len(items))
        if not items:
            continue
        has_text = True
        marker = cache / f"{n}.json"
        manifest = [list(item) for item in items]
        if target.exists() and store.get(marker, root=root) == manifest:
            continue
        parts = []
        plan[target] = (parts, [gap for _, gap in items], marker, manifest)
        for j, (text, _) in enumerate(items):
            path = cache / f"{n}-{j}.wav"
            parts.append(path)
            if not path.exists():
                tasks.append((text, path, speaker))
    if not has_text:
        raise ValueError("Нет текста FB2")
    with ExitStack() as stack:
        db = sqlite3.connect(dest / "queue.sqlite")
        stack.callback(db.close)
        db.execute("""CREATE TABLE IF NOT EXISTS fragments (
            name TEXT PRIMARY KEY, text TEXT, status TEXT, attempts INTEGER, error TEXT)""")
        db.execute("UPDATE fragments SET status='done', error=NULL")
        db.executemany(
            "INSERT OR REPLACE INTO fragments VALUES (?, ?, 'pending', 0, NULL)",
            [(path.name, text) for text, path, _ in tasks],
        )
        db.commit()
        pools = [
            stack.enter_context(
                ProcessPoolExecutor(
                    1,
                    mp_context=multiprocessing.get_context("spawn"),
                    initializer=initialize,
                    initargs=(i,),
                )
            )
            for i in range(min(2, len(tasks)))
        ]
        dispatch(tasks, pools, db)
    for target, (parts, gaps, marker, manifest) in plan.items():
        store.delete(marker, root=root)
        join(parts, target, gaps)
        store.put(marker, manifest, root=root)


def continuous_text(texts):
    parts = []
    for text in texts:
        part = text.strip()
        if part[-1].isalnum():
            part += "."
        parts.append(part)
    return "\n".join(parts)


def split_take(source, texts, destinations):
    """Match phrase breaks by voiced time. Reject uncertain cuts before writing."""
    from array import array
    from itertools import groupby

    with wave.open(str(source)) as src:
        params = src.getparams()
        if params.nchannels != 1 or params.sampwidth != 2:
            raise ValueError("Для разделения нужен монофонический PCM16.")
        raw = src.readframes(params.nframes)
    samples = array("h", raw)
    step = params.framerate // 100
    levels = [
        max(map(abs, samples[i : i + step])) for i in range(0, len(samples), step)
    ]
    threshold = max(12, max(levels, default=0) * 0.012)
    pauses, voiced = [], 0
    for quiet, group in groupby(range(len(levels)), lambda i: levels[i] <= threshold):
        frames = list(group)
        if not quiet:
            voiced += len(frames)
        elif len(frames) >= 12 and frames[0] and frames[-1] + 1 < len(levels):
            pauses.append((voiced, frames[0], frames[-1] + 1))

    weights = [max(1, len(re.findall("[аеёиоуыэюяa-z]", text, re.I))) for text in texts]
    total = sum(weights)
    error = "Не удалось уверенно разделить дубль. Выберите меньше строк или поставьте точку на границе."
    if voiced < 7 * total or voiced > 65 * total:
        raise ValueError(error)
    spans = []
    start = elapsed = last = 0
    for i, weight in enumerate(weights[:-1]):
        elapsed += weight
        expected = voiced * elapsed / total
        tolerance = min(
            90,
            max(17, voiced * 0.08),
            0.45 * voiced * min(elapsed, total - elapsed) / total,
        )
        candidates = [
            (v, a, b)
            for v, a, b in pauses
            if a > start and abs(v - expected) <= tolerance
        ]
        if len(candidates) != 1:
            raise ValueError(error)
        v, a, b = candidates[0]
        if not 0.48 <= (v - last) * total / (weight * voiced) <= 1.85:
            raise ValueError(error)
        # Keep 40 ms on each side. The editor adds the configured gap at join.
        spans.append((start, a + 4))
        start, last = b - 4, v
    if not 0.48 <= (voiced - last) * total / (weights[-1] * voiced) <= 1.85:
        raise ValueError(error)
    spans.append((start, len(levels)))
    log.debug("continuous.split frames_10ms=%s", spans)
    for path, (a, b) in zip(destinations, spans, strict=True):
        with wave.open(str(path), "wb") as out:
            out.setparams(params)
            out.writeframes(raw[a * step * 2 : b * step * 2])


def build_parser():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["download", "check", "read", "preview"])
    parser.add_argument("book", nargs="?", type=Path, default=Path("/demo.fb2"))
    parser.add_argument("--model", choices=MODELS, help="Модель для загрузки")
    voices = list(store.catalog("qwen", readonly=True))
    parser.add_argument("--speaker", choices=voices, default=voices[0])
    parser.add_argument("--no-stress", action="store_true", help=argparse.SUPPRESS)
    for kind, ms in DEFAULTS.items():
        parser.add_argument("--pause-" + kind, type=int, default=ms, metavar="MS")
    return parser


if __name__ == "__main__":
    parser = build_parser()
    args = parser.parse_args()
    pauses = {k: getattr(args, "pause_" + k) for k in DEFAULTS}
    if not all(0 <= ms <= 10000 for ms in pauses.values()):
        parser.error("Допустимая пауза от 0 до 10000 мс")
    if args.model is not None and args.action != "download":
        parser.error("--model доступен только для загрузки весов")
    if args.action == "download":
        download_model(args.model or "custom")
    elif args.action == "preview":
        rules = dictionary(args.book.with_suffix(".json"), readonly=True)
        for n, lines in enumerate(chapters(args.book), 1):
            for j, (text, ms) in enumerate(fragments(lines, rules, pauses)):
                print(f"[{n}-{j}] {text}  [{ms} мс]")
    elif args.action == "check":
        import torch

        if torch.cuda.device_count() != 2:
            raise RuntimeError(f"Expected 2 GPUs, got {torch.cuda.device_count()}")
        for i in range(2):
            print(torch.cuda.get_device_properties(i))
            torch.ones(1, device=f"cuda:{i}").cpu()
    else:
        run(args.book, args.speaker, Path("/output"), pauses)
