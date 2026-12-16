import argparse
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from contextlib import ExitStack
from hashlib import sha256
import multiprocessing
from pathlib import Path
from collections import deque
import sqlite3
from preparation import dictionary
from prosody import DEFAULTS, fragments, engine
import json
import wave

from audiogen import chapters

MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
WEIGHTS = Path("/models/qwen")
STYLE = "Read as a calm audiobook narrator, with clear diction and natural pauses."


def initialize(index):
    global model
    import torch
    from qwen_tts import Qwen3TTSModel
    torch.cuda.set_device(index)
    print(index, torch.cuda.get_device_name(index))
    model = Qwen3TTSModel.from_pretrained(
        str(WEIGHTS), device_map=f"cuda:{index}", dtype=torch.bfloat16,
        attn_implementation="eager")


def synthesize(text, path, speaker):
    import soundfile as sf
    import numpy as np
    audio, rate = model.generate_custom_voice(
        text=text, language="Russian", speaker=speaker, instruct=STYLE)
    if not audio[0].size or not np.isfinite(audio[0]).all():
        raise ValueError("Invalid audio")
    temp = path.with_suffix(".tmp.wav")
    sf.write(temp, audio[0], rate, subtype="PCM_16")
    temp.replace(path)


def join(parts, target, gaps=None):
    temp = target.with_suffix(".tmp.wav")
    with wave.open(str(temp), "wb") as out:
        for i, path in enumerate(parts):
            with wave.open(str(path)) as src:
                if i == 0:
                    out.setparams(src.getparams())
                if src.getparams()[:3] != out.getparams()[:3] or not src.getnframes():
                    raise ValueError(path)
                out.writeframes(src.readframes(src.getnframes()))
                if gaps and i + 1 < len(parts):
                    frames = round(src.getframerate() * gaps[i] / 1000)
                    out.writeframes(bytes(frames * src.getnchannels() * src.getsampwidth()))
    temp.replace(target)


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
            db.execute("UPDATE fragments SET status='running', attempts=?, error=NULL WHERE name=?",
                       (attempt, task[1].name))
            db.commit()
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
            db.execute("UPDATE fragments SET status=?, error=? WHERE name=?",
                       (status, repr(error) if error else None, name))
            db.commit()
    if failed:
        raise RuntimeError(f"Ошибки синтеза {failed}, см. queue.sqlite")


def run(book, speaker, output, auto=False, pauses=None):
    rules = dictionary(book.with_suffix(".json"))
    revision = (WEIGHTS / "revision.txt").read_text().strip()
    version = b"".join(Path(__file__).with_name(f).read_bytes()
                       for f in ("audiogen.py", "preparation.py", "prosody.py"))
    key = sha256(book.read_bytes() + version + repr((revision, speaker, STYLE, rules, auto)).encode()).hexdigest()[:12]
    dest = output / f"{book.stem}_{speaker}_{key}"
    cache = dest / "parts"
    cache.mkdir(parents=True, exist_ok=True)
    print(dest)
    plan = {}
    tasks = []
    for n, lines in enumerate(chapters(book), 1):
        target = dest / f"{n:04}.wav"
        items = list(fragments(lines, rules, auto, pauses))
        if not items:
            continue
        marker = cache / f"{n}.json"
        manifest = json.dumps(items, ensure_ascii=False)
        if target.exists() and marker.exists() and marker.read_text(encoding="utf8") == manifest:
            continue
        parts = []
        plan[target] = (parts, [gap for _, gap in items], marker, manifest)
        for j, (text, _) in enumerate(items):
            path = cache / f"{n}-{j}.wav"
            parts.append(path)
            if not path.exists():
                tasks.append((text, path, speaker))
    if not n_chapters_present(plan, dest):
        raise ValueError("Нет текста FB2")
    with ExitStack() as stack:
        db = sqlite3.connect(dest / "queue.sqlite")
        stack.callback(db.close)
        db.execute("""CREATE TABLE IF NOT EXISTS fragments (
            name TEXT PRIMARY KEY, text TEXT, status TEXT, attempts INTEGER, error TEXT)""")
        db.execute("UPDATE fragments SET status='done', error=NULL")
        db.executemany("INSERT OR REPLACE INTO fragments VALUES (?, ?, 'pending', 0, NULL)",
                       [(path.name, text) for text, path, _ in tasks])
        db.commit()
        pools = [stack.enter_context(ProcessPoolExecutor(
            1, mp_context=multiprocessing.get_context("spawn"),
            initializer=initialize, initargs=(i,))) for i in range(min(2, len(tasks)))]
        dispatch(tasks, pools, db)
    for target, (parts, gaps, marker, manifest) in plan.items():
        marker.unlink(missing_ok=True)
        join(parts, target, gaps)
        marker.write_text(manifest, encoding="utf8")


def n_chapters_present(plan, dest):
    return plan or (dest / "0001.wav").exists()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["download", "check", "read", "preview"])
    parser.add_argument("book", nargs="?", type=Path, default=Path("/demo.fb2"))
    parser.add_argument("--speaker", choices=["Ryan", "Vivian", "Aiden", "Serena"], default="Ryan")
    parser.add_argument("--no-stress", action="store_true")
    for kind, ms in DEFAULTS.items():
        parser.add_argument("--pause-" + kind, type=int, default=ms, metavar="MS")
    args = parser.parse_args()
    pauses = {k: getattr(args, "pause_" + k) for k in DEFAULTS}
    if not all(0 <= ms <= 10000 for ms in pauses.values()):
        parser.error("Допустимая пауза от 0 до 10000 мс")
    if args.action == "download":
        from huggingface_hub import model_info, snapshot_download
        revision = model_info(MODEL).sha
        marker = WEIGHTS / "revision.txt"
        marker.unlink(missing_ok=True)
        snapshot_download(MODEL, revision=revision, local_dir=WEIGHTS)
        marker.write_text(revision)
        engine()
    elif args.action == "preview":
        rules = dictionary(args.book.with_suffix(".json"))
        for n, lines in enumerate(chapters(args.book), 1):
            for j, (text, ms) in enumerate(fragments(lines, rules, not args.no_stress, pauses)):
                print(f"[{n}-{j}] {text}  [{ms} мс]")
    elif args.action == "check":
        import torch
        if torch.cuda.device_count() != 2:
            raise RuntimeError(f"Expected 2 GPUs, got {torch.cuda.device_count()}")
        for i in range(2):
            print(torch.cuda.get_device_properties(i))
            torch.ones(1, device=f"cuda:{i}").cpu()
    else:
        run(args.book, args.speaker, Path("/output"), not args.no_stress, pauses)
