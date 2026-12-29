import io
import re
import tempfile
import time
import zipfile
import zlib
from hashlib import sha256
from pathlib import Path
from xml.etree.ElementTree import ParseError

from . import runtime
from . import settings, store
from audiogen import chapters
from neural import log
from preparation import dictionary
from prosody import rows as speech_rows


SCENE_TITLE = "Разделитель сцен"


def hidden_file(name):
    return settings.OUT / "hidden" / (sha256(name.encode()).hexdigest() + ".json")


def hidden_match(path, raw):
    digest = store.get(hidden_file(path.name), readonly=True)
    return bool(digest and digest == sha256(raw).hexdigest() and path.is_file()
                and sha256(path.read_bytes()).hexdigest() == digest)


def existing_book(name):
    if name.casefold() == "demo.fb2" and Path("demo.fb2").is_file():
        return Path("demo.fb2")
    return settings.ROOT / "books" / name


def books():
    hidden = store.documents(settings.OUT / "hidden", "*", readonly=True)
    result = {}
    for path in [Path("demo.fb2"), *sorted((settings.ROOT / "books").glob("*.fb2"))]:
        if not path.is_file():
            continue
        digest = hidden.get(hidden_file(path.name))
        if not digest or sha256(path.read_bytes()).hexdigest() != digest:
            result[path.name] = path
    return result


MAX_BOOK = 64 * 1024 * 1024


def fresh_rows(lines, rules, **callbacks):
    blocks = []
    rows = list(speech_rows(lines, rules, on_block=blocks.append, **callbacks))
    return rows, blocks


def source_info(lines, blocks, cache):
    source = [(type(line).__name__, str(line)) for line in lines]
    return dict(ranges=blocks, source=sha256(repr(source).encode()).hexdigest(),
                preparation=cache.name)


def prepared(raw, rules):
    version = b"".join(
        (Path(__file__).resolve().parents[1] / f).read_bytes()
        for f in ("audiogen.py", "preparation.py", "prosody.py")
    )
    return (
        settings.OUT
        / "prepared"
        / sha256(raw + version + repr(rules).encode()).hexdigest()
    )


def unpack_fb2(raw):
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = [
                item
                for item in archive.infolist()
                if item.filename.lower().endswith(".fb2")
                and not item.filename.startswith("__MACOSX/")
                and not item.filename.split("/")[-1].startswith("._")
            ]
            if len(entries) != 1:
                raise ValueError("В архиве должен быть ровно один файл FB2.")
            item = entries[0]
            if item.flag_bits & 1:
                raise ValueError("Архив с паролем не поддерживается.")
            if not 0 < item.file_size <= MAX_BOOK:
                raise ValueError(
                    "Распакованный FB2 должен быть непустым и не больше 64 МБ."
                )
            # Never materialize paths supplied by the archive.
            with archive.open(item) as stream:
                book = stream.read(MAX_BOOK + 1)
            if len(book) != item.file_size:
                raise ValueError("Не удалось прочитать книгу целиком.")
            log.debug("import.unpacked bytes=%d", len(book))
            return book
    except (
        zipfile.BadZipFile,
        EOFError,
        zlib.error,
        NotImplementedError,
        OSError,
    ) as exc:
        raise ValueError(
            "Архив повреждён или использует неподдерживаемое сжатие."
        ) from exc


def validate_name(name):
    if (
        not re.fullmatch(r'[^<>:"/\\|?*\x00-\x1f]+[.]fb2', name, re.I)
        or name.startswith(".")
        or len(name.encode()) > 220
        or re.match(r"^(con|prn|aux|nul|com\d|lpt\d)\s*\.", name, re.I)
    ):
        raise ValueError("Выберите файл .fb2 или .fb2.zip с допустимым именем.")
    return name[:-4] + ".fb2"


def import_book(name, raw, emit):
    zipped = name.lower().endswith(".fb2.zip")
    if zipped:
        name = name[:-4]
    name = validate_name(name)
    if not 0 < len(raw) <= MAX_BOOK:
        raise ValueError("Допустим непустой FB2 до 64 МБ.")
    log.debug("import.start book=%s bytes=%d", name, len(raw))
    if zipped:
        emit(dict(stage="Распаковка FB2.ZIP"))
        raw = unpack_fb2(raw)
    emit(dict(stage="Проверка FB2"))
    if b"<!ENTITY" in raw.replace(b"\x00", b""):
        raise ValueError("XML с объявлениями сущностей не поддерживается.")
    try:
        sections = list(chapters(io.BytesIO(raw)))
    except (ParseError, LookupError) as exc:
        raise ValueError("Не удалось прочитать XML книги.") from exc
    if not sections:
        raise ValueError("В книге нет текста для озвучки")
    library = settings.ROOT / "books"
    library.mkdir(parents=True, exist_ok=True)
    name = name[:-4] + ".fb2"
    target = existing_book(name)

    def check_name():
        if (target.exists() and not hidden_match(target, raw)) or name.casefold() in {b.casefold() for b in books()}:
            raise ValueError(
                "Книга с таким именем уже есть. Выберите её в списке или переименуйте файл."
            )

    check_name()
    rules = dictionary(target.with_suffix(".json"))
    cache = prepared(raw, rules)
    total = sum(map(len, sections))
    done = 0
    last = 0

    def tick():
        nonlocal done, last
        done += 1
        if done == total or time.monotonic() - last >= 0.15:
            emit(
                dict(
                    stage="Нормализация",
                    chapter=n,
                    chapters=len(sections),
                    done=done,
                    total=total,
                )
            )
            last = time.monotonic()

    titles = []
    has_text = False
    entries = {}
    for n, lines in enumerate(sections, 1):
        title = []
        rows, blocks = fresh_rows(lines, rules, on_line=tick, on_title=title.append)
        entries[cache / f"{n}.source"] = source_info(lines, blocks, cache)
        titles.append(title[0][:70] if title else SCENE_TITLE)
        has_text |= bool(rows)
        log.debug(
            "normalize.done book=%s chapter=%d fragments=%d", name, n, len(rows)
        )
        entries[cache / f"{n}.json"] = rows
    if not has_text:
        raise ValueError("В книге нет текста для озвучки")
    with runtime.lock:
        check_name()
        if hidden_match(target, raw):
            store.put_many(entries, remove=[hidden_file(name)])
            return dict(name=name, titles=titles)
        store.put_many(entries, remove=[hidden_file(name)])
        with tempfile.NamedTemporaryFile(dir=library, delete=False) as tmp:
            tmp.write(raw)
        try:
            Path(tmp.name).replace(target)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    log.debug("import.done book=%s chapters=%d", name, len(sections))
    return dict(name=name, titles=titles)


def normalized_rows(book, raw, rules, n, *, cache=None, lines=None, metadata=None):
    if cache is None:
        cache = prepared(raw, rules)
    cached = cache / f"{n}.json"
    rows = store.get(cached)
    if rows is not None:
        log.debug("normalize.cache_hit chapter=%d", n)
        if metadata is not None:
            metadata.update(store.get(cache / f"{n}.source", {}))
        return rows
    if lines is None:
        sections = chapters(io.BytesIO(raw))
        lines = next(lines for i, lines in enumerate(sections, 1) if i == n)
    log.debug("normalize.start book=%s chapter=%d blocks=%d", book.name, n, len(lines))
    rows, blocks = fresh_rows(lines, rules)
    if metadata is not None:
        metadata.update(source_info(lines, blocks, cache))
    log.debug("normalize.done chapter=%d fragments=%d", n, len(rows))
    return rows
