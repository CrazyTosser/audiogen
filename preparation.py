import json
import re
import unicodedata
from datetime import date
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from num2words import num2words
from pymorphy3 import MorphAnalyzer
from razdel import sentenize

from audiogen import Title, compact, is_scene, plain
from studio_app import settings, store

FRAGMENT_LIMIT = 240
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
UNITS = dict(
    zip(
        "кг км см мм м % ₽ мин ч л".split(),
        "килограмм километр сантиметр миллиметр метр процент рубль минута час литр".split(),
    )
)
CASES = {
    "до": "g",
    "от": "g",
    "около": "g",
    "без": "g",
    "после": "g",
    "к": "d",
    "между": "i",
    "перед": "i",
    "при": "p",
}
TAGS = dict(n="nomn", g="gent", d="datv", i="ablt", p="loct")


@lru_cache
def morph():
    return MorphAnalyzer()


@lru_cache(maxsize=50000)
def restore(word):
    variants = {p.word for p in morph().parse(word) if p.is_known}
    if len(variants) == 1:
        fixed = variants.pop()
        if "ё" in fixed and fixed.replace("ё", "е") == word.lower():
            return (
                fixed.upper()
                if word.isupper()
                else fixed.capitalize()
                if word.istitle()
                else fixed
            )
    return word


def say(n, case="n", gender="m", ordinal=False):
    return num2words(
        n.replace(",", ".") if isinstance(n, str) else n,
        lang="ru",
        case=case,
        gender=gender,
        to="ordinal" if ordinal else "cardinal",
    )


def measure(value, unit, case="n"):
    noun = next(
        p for p in morph().parse(unit) if p.tag.POS == "NOUN" and p.normal_form == unit
    )
    gender = "f" if noun.tag.gender == "femn" else "m"
    if "," in str(value) or "." in str(value):
        tags = {"gent", "sing"}
    elif case == "n":
        n = int(value)
        if n % 10 == 1 and n % 100 != 11:
            return say(n, gender=gender) + " " + unit
        if n % 10 in (2, 3, 4) and not 12 <= n % 100 <= 14:
            tags = {"gent", "sing"}
        else:
            tags = {"gent", "plur"}
    else:
        n = int(value)
        tags = {TAGS[case], "sing" if n % 10 == 1 and n % 100 != 11 else "plur"}
    word = noun.inflect(tags).word
    if tags == {"gent", "plur"} and unit == "килограмм":
        word = "килограммов"
    return say(value, case, gender) + " " + word


def calendar(m):
    d, month, year = map(int, m.group(1, 2, 3))
    try:
        date(year, month, d)
    except ValueError:
        return m[0]
    return f"{say(d, 'g', ordinal=True)} {MONTHS[month - 1]} {say(year, 'g', ordinal=True)} года"


def clock(m):
    h, minute = map(int, m.groups())
    return measure(h, "час") + (" " + measure(minute, "минута") if minute else "")


def context(m):
    prev = re.search(r"(\w+) $", m.string[: m.start()])
    return prev[1].lower() if prev else ""


def quantity(m):
    value, unit = m.groups()
    case = CASES.get(context(m), "n")
    if unit in ("м²", "м³"):
        phrase = measure(value, "метр", case)
        prefix, noun = phrase.rsplit(" ", 1)
        adjective = "квадратный" if unit == "м²" else "кубический"
        tags = (
            {"gent", "plur"}
            if noun in ("метра", "метров")
            else {
                TAGS[case],
                "sing" if noun in ("метр", "метру", "метром", "метре") else "plur",
                "masc",
            }
        )
        if "plur" in tags:
            tags.discard("masc")
        if "." in value or "," in value:
            tags = {"gent", "sing", "masc"}
        return (
            prefix + " " + morph().parse(adjective)[0].inflect(tags).word + " " + noun
        )
    if unit:
        return measure(value, UNITS[unit], case)
    if value.startswith("0") and len(value) > 1 and value[1].isdigit():
        return " ".join(say(int(x)) for x in value if x.isdigit())
    following = re.match(r" ([а-яё]+)", m.string[m.end() :], re.I)
    gender = "m"
    if following:
        noun = morph().parse(following[1])[0]
        if noun.tag.POS == "NOUN":
            gender = {"femn": "f", "neut": "n"}.get(noun.tag.gender, "m")
    return say(value, case, gender)


def roman(numeral):
    if numeral.isdigit():
        n = int(numeral)
    else:
        if not re.fullmatch(
            r"L?X{0,3}(?:IX|IV|V?I{0,3})|XL(?:IX|IV|V?I{0,3})", numeral
        ):
            return None
        n = (
            sum({"I": 1, "V": 5, "X": 10, "L": 50}[c] for c in numeral)
            - 2 * len(re.findall("I[VX]", numeral))
            - 20 * numeral.count("XL")
        )
    return n


def heading(m):
    name, numeral = m.groups()
    n = roman(numeral)
    if not n:
        return m[0]
    return (
        name
        + " "
        + say(n, gender="m" if name.lower() in ("том", "раздел") else "f", ordinal=True)
    )


def normalize(line):
    s = unicodedata.normalize("NFC", line).replace("\u00ad", "").replace("\u200b", "")
    s = " ".join(s.split()).replace("...", "…")
    for pattern, replacement in [
        (r"т\.\s*е\.", "то есть"),
        (r"т\.\s*к\.", "так как"),
        (r"и т\.\s*д\.", "и так далее"),
        (r"и т\.\s*п\.", "и тому подобное"),
        (r"т\.\s*н\.", "так называемый"),
        (r"напр\.", "например"),
    ]:
        s = re.sub(
            r"\b" + pattern,
            lambda m: replacement + ("." if m.end() == len(s) else ""),
            s,
            flags=re.I,
        )
    s = re.sub(r"№\s*(?=\d)", "номер ", s)
    s = re.sub(
        r"\b((?i:глава|часть|том|раздел|книга)) ([IVXL]+|[1-9]\d{0,3})\b(?!-)",
        heading,
        s,
    )
    s = re.sub(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b(?: г\.)?", calendar, s)
    s = re.sub(r"\b([01]?\d|2[0-3]):([0-5]\d)\b(?!:)", clock, s)
    s = re.sub(
        r"\b(0?[1-9]|[12]\d|3[01]) (?=" + "|".join(MONTHS) + r")",
        lambda m: say(int(m[1]), "g", ordinal=True) + " ",
        s,
    )
    s = re.sub(
        r"\b([IVXL]+) (век|века|веке|веку|веком)\b",
        lambda m: (
            say(
                roman(m[1]),
                {"век": "n", "века": "g", "веке": "p", "веку": "d", "веком": "i"}[m[2]],
                ordinal=True,
            )
            + " "
            + m[2]
            if roman(m[1])
            else m[0]
        ),
        s,
    )
    s = re.sub(
        r"\b(\d{1,6})[-–](\d{1,6})\s*(кг|км|см|мм|м|%|₽|мин|ч|л)(?!\w)",
        lambda m: (
            "от " + say(int(m[1]), "g") + " до " + measure(m[2], UNITS[m[3]], "g")
        ),
        s,
    )
    s = re.sub(
        r"(?<=\d)\s*руб\.", lambda m: " ₽" + ("." if m.end() == len(s) else ""), s
    )
    s = re.sub(
        r"\b([1-9]\d{3}) (году|года|год|г\.(?!\w))",
        lambda m: (
            say(
                int(m[1]),
                {"году": "p", "года": "g", "год": "n"}.get(
                    m[2], "p" if context(m) == "в" else "n"
                ),
                ordinal=True,
            )
            + " "
            + ("году" if context(m) == "в" else "год" if m[2] == "г." else m[2])
        ),
        s,
    )
    s = re.sub(
        r"\b([1-9]\d{0,5})-(го|му|й|я|е|м)\b",
        lambda m: say(
            int(m[1]),
            {"го": "g", "му": "d", "м": "p"}.get(m[2], "n"),
            {"я": "f", "е": "n"}.get(m[2], "m"),
            True,
        ),
        s,
    )
    s = re.sub(
        r"(?<!\w)([1-9]\d{0,2}(?: \d{3})+)\b", lambda m: m[0].replace(" ", ""), s
    )
    s = re.sub(r"(?<!\w)[−-](?=\d)", "минус ", s)
    s = re.sub(
        r"(?<!\w)(?<!\d[.,:/–-])(?<!-)(\d{1,12}(?:[.,]\d{1,6})?)(?:\s*("
        + "м²|м³|"
        + "|".join(UNITS)
        + r"))?(?![\w-]|[.,:/–]\d)",
        quantity,
        s,
    )
    return re.sub(
        r"[А-Яа-яЁё]+", lambda m: restore(m[0]) if "е" in m[0].lower() else m[0], s
    )


def dictionary(path, *, root=None, readonly=False):
    root = settings.OUT if root is None else root
    source = Path(path).resolve()
    if source.parent == (settings.ROOT / "books").resolve():
        key = source.name
    else:
        key = sha256(str(source).encode()).hexdigest() + ".json"
    record = root / "rules" / key
    imported = source.is_file()
    if imported:
        data = json.loads(source.read_text(encoding="utf-8-sig"))
    else:
        data = store.get(record, {}, root=root, readonly=readonly)
    if not isinstance(data, dict) or not all(
        k.strip() and isinstance(v, str) and v.strip() for k, v in data.items()
    ):
        raise ValueError(f"Нужен словарь непустых строк в {path}")
    if imported and not readonly and store.get(record, root=root) != data:
        store.put(record, data, root=root)
    return data


def _replace(line, rules):
    pattern = (
        re.compile(
            r"(?<!\w)(?:"
            + "|".join(map(re.escape, sorted(rules, key=len, reverse=True)))
            + r")(?!\w)"
        )
        if rules
        else None
    )
    return pattern.sub(lambda m: rules[m[0]], line) if pattern else line


def content(text, rules):
    """Return None for a scene, an empty string for a blank, or the replaced text."""
    line = _replace(plain(text), rules)
    if is_scene(line):
        return None
    return line if compact(line) else ""


def _speech_parts(text):
    """Отделить ремарки внутри абзаца, сохранив тире перед репликами."""
    if not text.startswith(("—", "–", "- ")):
        yield text, False
        return

    start = 0
    speech = True
    for match in re.finditer(r" [—–-] (?=.)", text):
        end = match.start()
        before, after = text[end - 1], text[match.end()]
        if speech:
            if before not in ",?!…" or not after.islower():
                continue
        elif before not in ",.:?!…" or not after.isalpha():
            continue
        part = text[start:end]
        if not any(c.isalnum() for c in part):
            continue
        yield part, speech
        start = match.end() if speech else end + 1
        speech = not speech
    yield text[start:], speech


def _chunks(line, limit, *, dialogue=False):
    text = normalize(line)
    if dialogue:
        for part, speech in _speech_parts(text):
            yield from _chunk_part(part, limit, speech)
    else:
        yield from _chunk_part(text, limit, False)


def _chunk_part(part, limit, speech):
    current = ""
    for sentence in sentenize(part):
        text = sentence.text
        if current and len(current) + len(text) + 1 > limit:
            yield current
            current = ""
        while len(text) > limit:
            window = text[: limit + 1]
            breaks = [
                m.start()
                for m in re.finditer(r"(?<=[,;:—])\s|\s(?=— )", window)
                if m.start() >= limit // 3 and not (speech and m.start() == 1)
            ]
            cut = breaks[-1] if breaks else window.rfind(" ")
            # Оставляем отдельное тире вместе со следующим словом.
            if speech and cut > 0 and text[cut - 1] in "—–-":
                if cut == 1:
                    raise ValueError(f"Начало реплики длиннее лимита {limit}: {text[:40]}")
                if text[cut - 2] == " ":
                    cut -= 2
            if cut < 1:
                raise ValueError(f"Слишком длинное слово: {text[:40]}")
            yield text[:cut]
            text = text[cut:].lstrip()
        current = (current + " " + text).strip()
    if current:
        yield current


def first_content(lines, rules):
    for line in lines:
        block = content(line, rules)
        if not block:
            continue
        # A long pattern can split into several different, silent ornaments.
        if len(block) > FRAGMENT_LIMIT and not any(c.isalnum() for c in block):
            if all(is_scene(chunk) for chunk in _chunks(block, FRAGMENT_LIMIT)):
                continue
        return block
    return ""


def events(line, rules, limit=FRAGMENT_LIMIT, on_title=None):
    """Yield spoken chunks or None for a scene boundary."""
    block = content(line, rules)
    if block is None:
        yield None
    elif block:
        for chunk in _chunks(block, limit, dialogue=not isinstance(line, Title)):
            if is_scene(chunk):
                yield None
            else:
                if on_title:
                    on_title(block)
                    on_title = None
                yield chunk


def split(lines, rules=None, limit=FRAGMENT_LIMIT):
    for line in lines:
        for text in events(line, rules, limit):
            if text is not None:
                yield text
