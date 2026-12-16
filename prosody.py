import re
from functools import lru_cache

from audiogen import Title
from preparation import split

DEFAULTS = dict(title=850, paragraph=450, dialogue=280, sentence=220, clause=100)
VOWELS = "аеёиоуыэюя"
ACUTE = "\u0301"


@lru_cache
def engine():
    from ruaccent import RUAccent
    model = RUAccent()
    model.load(omograph_model_size="turbo3.1", use_dictionary=True,
               device="CPU", workdir="/models/ruaccent")
    return model


def stress(text):
    # Project only stress positions onto the original spelling and punctuation.
    words = list(re.finditer(r"[а-яёА-ЯЁ́]+", text))
    if not words:
        return text
    predicted = engine().process_all(text.replace(ACUTE, ""))
    marked = re.findall(r"[+а-яёА-ЯЁ]+", predicted)
    marked = [w for w in marked if w.strip("+")]
    if len(words) != len(marked):
        return text
    for match, word in reversed(list(zip(words, marked))):
        original = match[0]
        if ACUTE in original or "ё" in original.lower():
            continue
        if original.lower() != word.lower().replace("+", "").replace("ё", "е"):
            continue
        pos = word.find("+")
        if pos < 0:
            pos = word.lower().find("ё")
        if 0 <= pos < len(original) and original[pos].lower() in VOWELS:
            end = match.start() + pos + 1
            text = text[:end] + ACUTE + text[end:]
    return text


def fragments(lines, rules, auto=True, pauses=None):
    timings = DEFAULTS | (pauses or {})
    previous = None
    for line in lines:
        kind = "title" if isinstance(line, Title) else "dialogue" if line.startswith(("—", "–", "- ")) else "paragraph"
        for index, text in enumerate(split([line], rules, accent=stress if auto else None)):
            if previous:
                last, role = previous
                if index:
                    gap = "sentence" if last.rstrip('»”")').endswith((".", "!", "?", "…")) else "clause"
                elif "title" in (role, kind):
                    gap = "title"
                elif "dialogue" in (role, kind):
                    gap = "dialogue"
                else:
                    gap = "paragraph"
                yield last, timings[gap]
            previous = text, kind
    if previous:
        yield previous[0], 0
