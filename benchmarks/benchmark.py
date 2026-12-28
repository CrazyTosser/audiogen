"""Sequential offline comparison of CustomVoice backends."""

import argparse
import html
import json
import os
import random
import subprocess
import sys
import time
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

DEFAULT = [
    "Утро",
    "Солнце едва поднялось над крышами, а на станции уже ждали поезд.",
    "— Вы уверены, что он сегодня приедет?",
    "— Из Кэмбриджа? Конечно. Он ведь обещал.",
    "Анна открыла замо́к и посмотрела на старый за́мок за рекой.",
    "На мгновение ей показалось, что где-то за поворотом стукнули колёса, "
    "но это всего лишь ветер качнул незапертую калитку.",
    "Она прислушалась.",
    "Тишина.",
    "Потом за деревьями показался первый вагон.",
    "— Наконец-то!",
    "Анна шагнула вперёд и тут же остановилась.",
    "На платформу один за другим выходили пассажиры с тяжёлыми чемоданами.",
    "Кого же она ждала?",
    "В кармане пальто шуршало письмо, полученное три дня назад.",
    "Она знала каждую строчку наизусть.",
    "И всё-таки развернула листок и прочла его ещё раз.",
]


MODES = {"eager": 1, "sdpa": 1, **{f"sdpa-b{n}": n for n in (2, 4, 8, 16)}, "faster": 1}


FLASH = {f"flash-b{n}": n for n in (1, 2, 4, 8, 16)}
PARALLEL = {"faster-2gpu-x1": 2, "faster-2gpu-x2": 4}


def book_input(path, count):
    from itertools import islice
    from neural import chapters, fragments, DEFAULTS, dictionary

    rules = dictionary(path.with_suffix(".json"))
    texts, sections = [], []
    for lines in islice(chapters(path), count):
        parts = [text for text, gap in fragments(lines, rules, DEFAULTS)]
        sections.append(
            dict(first=len(texts) + 1, title=str(lines[0])[:100], count=len(parts))
        )
        texts.extend(parts)
    if count < 1 or len(sections) != count:
        raise ValueError(f"Expected {count} chapters, found {len(sections)}")
    return texts, sections


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")


def summary(rows):
    elapsed = sum(r["seconds"] for r in rows)
    audio = sum(r["audio"] for r in rows)
    return dict(
        seconds=elapsed,
        audio=audio,
        rtf=elapsed / audio,
        fragments_per_hour=len(rows) * 3600 / elapsed,
    )


def worker(folder, engine, rank=0, barrier=None):
    import torch
    import soundfile as sf
    import neural

    config = json.loads((folder / "input.json").read_text(encoding="utf8"))
    workers = PARALLEL.get(engine, 1)
    gpu = rank % 2
    torch.cuda.set_device(gpu)
    torch.set_num_threads(2)
    torch.manual_seed(config["seed"])
    start = time.perf_counter()
    if engine.startswith("faster"):
        from faster_qwen3_tts import FasterQwen3TTS

        model = FasterQwen3TTS.from_pretrained(
            str(neural.WEIGHTS),
            device=f"cuda:{gpu}",
            dtype=torch.bfloat16,
            attn_implementation="sdpa",
            local_files_only=True,
        )
    else:
        os.environ["AUDIOGEN_ATTN"] = (
            "flash_attention_2" if engine in FLASH else engine.split("-")[0]
        )
        neural.initialize(0)
        model = neural.model
    torch.cuda.synchronize()
    loaded = time.perf_counter() - start
    omitted = (
        ["subtalker_temperature", "subtalker_top_p"]
        if engine.startswith("faster")
        else []
    )
    rows = []
    report = dict(
        engine=engine,
        gpu=torch.cuda.get_device_name(gpu),
        load_s=loaded,
        versions={
            p: version(p)
            for p in ("torch", "qwen-tts", "transformers", "faster-qwen3-tts")
        },
        sampling={k: v for k, v in neural.SAMPLING.items() if k not in omitted},
        omitted=omitted,
        rows=rows,
    )

    def generate(**kwargs):
        nonlocal attempts
        attempts += 1
        for key in omitted:
            kwargs.pop(key)
        return model.generate_custom_voice(**kwargs)

    size = MODES.get(engine, FLASH.get(engine, 1))
    texts = config["texts"] * config["repeat"]
    texts = texts[rank::workers]
    report.update(rank=rank, device=gpu)
    batches = []
    report.update(batch_size=size, batches=batches)
    with torch.inference_mode():
        for offset in range(-size, len(texts), size):
            warm = offset < 0
            group = (
                ["Сегодня тихая погода."] * size
                if warm
                else texts[offset : offset + size]
            )
            seed = config["seed"] + (0 if warm else offset * workers + rank + 1)
            torch.manual_seed(seed)
            random.seed(seed)
            torch.cuda.synchronize()
            if offset == 0:
                torch.cuda.reset_peak_memory_stats()
            start = time.perf_counter()
            takes = [None]
            if len(group) > 1:
                prompts = [neural.prepare_take(t) for t in group]
                waves, rate = model.generate_custom_voice(
                    text=[p[0] for p in prompts],
                    instruct=[p[1] for p in prompts],
                    language=["Russian"] * len(group),
                    speaker=[config["speaker"]] * len(group),
                    **neural.SAMPLING,
                )
                if len(waves) != len(group):
                    raise ValueError("Incomplete batch")
                takes = [(wave, rate) for wave in waves]
            outputs = []
            for text, take in zip(group, takes):
                attempts = int(take is not None)
                samples, rate = neural.render_qwen(
                    text, config["speaker"], generate=generate, first_take=take
                )
                if len(samples) < 2:
                    raise ValueError(f"{engine}: no speech tokens")
                outputs.append((samples, rate, attempts))
            torch.cuda.synchronize()
            elapsed = time.perf_counter() - start
            if warm:
                report["warmup_s"] = elapsed
                if barrier is not None:
                    barrier.wait(timeout=900)
                report["started"] = time.monotonic()
                continue
            batches.append(
                dict(
                    first=offset * workers + rank + 1,
                    count=len(group),
                    seconds=elapsed,
                    seed=seed,
                )
            )
            for i, (samples, rate, count) in enumerate(outputs, offset + 1):
                i = (i - 1) * workers + rank + 1
                name = f"{engine}-{i:04}.wav"
                sf.write(folder / name, samples, rate, subtype="PCM_16")
                rows.append(
                    dict(
                        index=i,
                        rank=rank,
                        file=name,
                        seed=seed,
                        attempts=count,
                        audio=len(samples) / rate,
                        batch=len(batches),
                        seconds=elapsed / len(group),
                    )
                )
            print(
                f"{engine} {len(rows)}/{len(texts)} batch={len(group)} {elapsed:.2f}s"
            )
    report["finished"] = time.monotonic()
    report.update(summary(rows), peak_mib=torch.cuda.max_memory_allocated() / 2**20)
    suffix = f"-worker{rank}" if workers > 1 else ""
    report["synthesis_s"] = report["seconds"]
    wall = report["finished"] - report["started"]
    report.update(
        seconds=wall,
        rtf=wall / report["audio"],
        fragments_per_hour=len(rows) * 3600 / wall,
    )
    save(folder / f"{engine}{suffix}.json", report)


def child(rank, folder, engine, barrier):
    worker(folder, engine, rank, barrier)


def combine(parts, total):
    rows = sorted(
        [row for p in parts for row in p.pop("rows")], key=lambda r: r["index"]
    )
    if [r["index"] for r in rows] != list(range(1, total + 1)):
        raise ValueError("Missing or duplicate fragments")
    elapsed = max(p["finished"] for p in parts) - min(p["started"] for p in parts)
    audio = sum(r["audio"] for r in rows)
    return dict(
        engine=parts[0]["engine"],
        gpu="2 × " + parts[0]["gpu"],
        workers=parts,
        rows=rows,
        batches=[b for p in parts for b in p["batches"]],
        seconds=elapsed,
        audio=audio,
        rtf=elapsed / audio,
        fragments_per_hour=3600 * total / elapsed,
        peak_mib=max(p["peak_mib"] for p in parts),
    )


def run_workers(folder, engine):
    if engine not in PARALLEL:
        return worker(folder, engine)
    import torch.multiprocessing as mp

    n = PARALLEL[engine]
    barrier = mp.get_context("spawn").Barrier(n)
    mp.spawn(child, args=(folder, engine, barrier), nprocs=n)
    parts = [
        json.loads((folder / f"{engine}-worker{i}.json").read_text()) for i in range(n)
    ]
    cfg = json.loads((folder / "input.json").read_text())
    save(folder / f"{engine}.json", combine(parts, len(cfg["texts"]) * cfg["repeat"]))


def compare(folder, config, engines, filename="index.html"):
    reports = [
        json.loads((folder / f"{e}.json").read_text(encoding="utf8")) for e in engines
    ]
    ratio = reports[0]["seconds"] / reports[1]["seconds"]
    print(f"{engines[1]} vs {engines[0]}: {ratio:.2f}x")
    page = [
        "<!doctype html><meta charset=utf-8><title>Сравнение озвучки</title>",
        "<style>body{max-width:850px;margin:auto;font:18px system-ui;padding:20px}"
        "audio{vertical-align:middle;margin:8px}article{border-top:1px solid #bbb;padding:12px}</style>",
        "<h1>Сравнение озвучки</h1>Оцените ударения, темп, паузы и естественность речи. "
        "Порядок A и B выбран случайно. Оценки действуют до перезагрузки страницы.",
    ]
    answers = []
    keys = []
    for i, text in enumerate(config["texts"] * config["repeat"]):
        pair = reports.copy()
        random.shuffle(pair)
        keys.append([r["engine"] for r in pair])
        page.append(f"<article><p>{i + 1}. {html.escape(text)}</p>")
        for label, result in zip("AB", pair):
            name = result["rows"][i]["file"]
            page.append(f'{label} <audio controls preload="none" src="{name}"></audio>')
        page.append(
            f'<p>Лучше <select id="v{i}"><option>—</option><option>A</option>'
            "<option>B</option><option>Равно</option></select></p></article>"
        )
        answers.append(f"{i + 1}. A = {pair[0]['engine']}, B = {pair[1]['engine']}")
    page.append(
        f"<details><summary>Открыть ответы и скорость (ускорение {engines[1]} ×{ratio:.2f})</summary>"
    )
    for result in reports:
        line = (
            f"{result['engine']} · {result['seconds']:.1f} с · "
            f"аудио {result['audio']:.1f} с · RTF {result['rtf']:.3f} · "
            f"{result['fragments_per_hour']:.1f} фр/ч · {result['peak_mib']:.0f} МиБ"
        )
        print(line)
        page.append(f"<p>{line}</p>")
    page.append('<p id="score"></p>' + "<br>".join(answers) + "</details>")
    page.append(
        """<script>
    const keys = """
        + json.dumps(keys)
        + """;
    function tally() {
      const votes = {};
      document.querySelectorAll('select').forEach(({value}, i) => {
        const winner = value === 'A' ? keys[i][0] : value === 'B' ? keys[i][1] : value;
        votes[winner] = (votes[winner] || 0) + 1;
      });
      document.getElementById('score').textContent = Object.entries(votes)
        .map(([key, count]) => key + ' — ' + count).join(' · ');
    }
    document.addEventListener('change', tally);
    tally();
    </script>"""
    )
    (folder / filename).write_text("\n".join(page), encoding="utf8")


def leaderboard(folder, config, engines, failures, final=True):
    results = []
    for engine in engines:
        path = folder / f"{engine}.json"
        if engine not in failures and path.exists():
            results.append(json.loads(path.read_text(encoding="utf8")))
    page = [
        "<!doctype html><meta charset=utf-8><title>Бенчмарк TTS</title>",
        "<style>body{font:17px system-ui;margin:3vw}td,th{padding:10px;border-bottom:1px solid #ddd}</style>",
        "<h1>Сравнение озвучки</h1>",
    ]
    if results:
        base = results[0]
        page.append(
            f"<p>База — {base['engine']}. Фрагментов — {len(base['rows'])}. "
            f"Карта — {html.escape(base['gpu'])}.</p>"
            "<table><tr><th>Режим</th><th>Макс. пакет</th><th>Время, с</th>"
            "<th>Ускорение</th><th>RTF</th><th>Мин. аудио/ч</th><th>Фр/ч</th>"
            "<th>PyTorch, МиБ/процесс</th><th>Прослушивание</th></tr>"
        )
        for r in sorted(results, key=lambda x: x["seconds"]):
            name = r["engine"]
            link = "База" if r is base else "…"
            if r is not base and final:
                filename = f"ab-{name}.html"
                compare(folder, config, [base["engine"], name], filename)
                link = f'<a href="{filename}">A/B с базой</a>'
            page.append(
                f"<tr><td>{name}</td><td>{max(b['count'] for b in r['batches'])}</td>"
                f"<td>{r['seconds']:.2f}</td><td>×{base['seconds'] / r['seconds']:.2f}</td>"
                f"<td>{r['rtf']:.3f}</td><td>{60 / r['rtf']:.1f}</td>"
                f"<td>{r['fragments_per_hour']:.1f}</td><td>{r['peak_mib']:.0f}</td>"
                f"<td>{link}</td></tr>"
            )
        page.append(
            "</table><h2>Ресурсы во время озвучки</h2><table><tr><th>Режим</th>"
            "<th>CPU %</th><th>RAM пик МиБ</th><th>GPU</th><th>GPU %</th>"
            "<th>VRAM пик МиБ</th><th>Вт</th><th>Пик °C</th></tr>"
        )
        for r in results:
            stats = r.get("resources", {})
            for gpu, values in (stats.get("gpu") or {"—": {}}).items():
                cells = [
                    r["engine"],
                    stats.get("cpu_avg", "—"),
                    stats.get("ram_peak_mib", "—"),
                    gpu,
                ]
                cells.extend(
                    values.get(k, {}).get(op, "—")
                    for k, op in (
                        ("util_pct", "avg"),
                        ("memory_mib", "peak"),
                        ("watts", "avg"),
                        ("temp_c", "peak"),
                    )
                )
                page.append(
                    "<tr>"
                    + "".join(f"<td>{html.escape(str(v))}</td>" for v in cells)
                    + "</tr>"
                )
        page.append("</table>")
    for name, reason in failures.items():
        page.append(f"<p>{name} — {html.escape(reason)}</p>")
    save(folder / "summary.json", dict(failures=failures, results=results))
    (folder / "index.html").write_text("\n".join(page), encoding="utf8")


def monitor(folder, engine, stop):
    import psutil

    psutil.cpu_percent()
    query = "index,utilization.gpu,memory.used,power.draw,temperature.gpu"
    with (folder / f"{engine}-resources.jsonl").open("w", encoding="utf8") as log:
        while not stop.wait(1):
            sample = dict(
                time=time.monotonic(),
                cpu_pct=psutil.cpu_percent(),
                ram_mib=round(psutil.virtual_memory().used / 2**20),
                gpu={},
            )
            try:
                raw = subprocess.check_output(
                    [
                        "nvidia-smi",
                        "--query-gpu=" + query,
                        "--format=csv,noheader,nounits",
                    ],
                    text=True,
                    timeout=5,
                )
                for line in raw.splitlines():
                    index, *values = line.split(",")
                    fields = ("util_pct", "memory_mib", "watts", "temp_c")
                    metrics = {}
                    for key, value in zip(fields, values):
                        try:
                            metrics[key] = float(value)
                        except ValueError:
                            pass
                    sample["gpu"][index.strip()] = metrics
            except (OSError, subprocess.SubprocessError) as exc:
                sample["error"] = str(exc)
            print(json.dumps(sample), file=log, flush=True)


def resources(folder, engine):
    from statistics import mean

    path = folder / f"{engine}.json"
    report = json.loads(path.read_text())
    parts = report.get("workers", [report])
    start = min(p["started"] for p in parts)
    end = max(p["finished"] for p in parts)
    samples = [
        json.loads(line)
        for line in (folder / f"{engine}-resources.jsonl").read_text().splitlines()
    ]
    samples = [x for x in samples if start <= x["time"] <= end]
    stats = dict(samples=len(samples), gpu={})
    if samples:
        stats.update(
            cpu_avg=round(mean(x["cpu_pct"] for x in samples), 1),
            ram_peak_mib=max(x["ram_mib"] for x in samples),
        )
    for gpu in sorted({i for x in samples for i in x["gpu"]}):
        stats["gpu"][gpu] = {}
        for key in ("util_pct", "memory_mib", "watts", "temp_c"):
            values = [
                x["gpu"][gpu][key] for x in samples if key in x["gpu"].get(gpu, {})
            ]
            if values:
                stats["gpu"][gpu][key] = dict(
                    avg=round(mean(values), 1), peak=max(values)
                )
    report["resources"] = stats
    save(path, report)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--speaker", default="Ryan")
    parser.add_argument("--baseline", choices=["eager", "sdpa"], default="eager")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--repeat", type=int, default=1)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--file", type=Path)
    source.add_argument("--book", type=Path)
    parser.add_argument("--chapters", type=int, default=3)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--extended", action="store_true")
    args = parser.parse_args()
    texts = DEFAULT
    sections = []
    if args.book:
        texts, sections = book_input(args.book, args.chapters)
        print(sections, len(texts), "fragments")
    if args.file:
        texts = [
            s.strip()
            for s in args.file.read_text(encoding="utf-8-sig").splitlines()
            if s.strip()
        ]
    if not texts or args.repeat < 1 or args.baseline not in ("eager", "sdpa"):
        parser.error("Expected non-empty input, positive repeat and eager or sdpa")
    folder = Path("/results") / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    config = dict(
        texts=texts,
        speaker=args.speaker,
        seed=args.seed,
        repeat=args.repeat,
        baseline=args.baseline,
        chapters=sections,
    )
    if not args.prepare_only and len(texts) * args.repeat < 16:
        parser.error("Use --repeat to provide at least 16 fragments for Batch 16")
    folder.mkdir(parents=True)
    print(folder)
    save(folder / "input.json", config)
    engines = [args.baseline] + [e for e in MODES if e != args.baseline]
    if args.prepare_only:
        return
    if args.extended:
        engines = [
            args.baseline,
            "faster",
            *PARALLEL,
            *[e for e in MODES if e not in (args.baseline, "faster")],
            *FLASH,
        ]
    failures = {}
    for engine in engines:
        print(f"Starting {engine}")
        import threading

        stop = threading.Event()
        sampler = threading.Thread(
            target=monitor, args=(folder, engine, stop), daemon=True
        )
        sampler.start()
        try:
            result = subprocess.run(
                [sys.executable, "-u", __file__, "_worker", str(folder), engine]
            )
        finally:
            stop.set()
            sampler.join()
        if not result.returncode:
            resources(folder, engine)
        if result.returncode:
            error = folder / f"{engine}.error.txt"
            failures[engine] = (
                error.read_text(encoding="utf8")
                if error.exists()
                else f"exit {result.returncode}"
            )
            print(engine, failures[engine])
        leaderboard(folder, config, engines, failures, final=engine == engines[-1])
    if failures:
        sys.exit("Incomplete benchmark; see index.html")


if __name__ == "__main__":
    if sys.argv[1:2] == ["_worker"]:
        try:
            run_workers(Path(sys.argv[2]), sys.argv[3])
        except Exception as exc:
            (Path(sys.argv[2]) / f"{sys.argv[3]}.error.txt").write_text(
                f"{type(exc).__name__}: {exc}", encoding="utf8"
            )
            raise
    else:
        main()
