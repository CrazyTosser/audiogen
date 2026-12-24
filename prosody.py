from audiogen import Title
from preparation import split

DEFAULTS = dict(title=850, paragraph=450, dialogue=280, sentence=220, clause=100)


def plain(text):
    return text.replace("\u0301", "").replace("\u0341", "")


def fragments(lines, rules, pauses=None, on_line=None):
    timings = DEFAULTS | (pauses or {})
    previous = None
    for line in lines:
        kind = (
            "title"
            if isinstance(line, Title)
            else "dialogue"
            if line.startswith(("—", "–", "- "))
            else "paragraph"
        )
        for index, text in enumerate(split([plain(line)], rules)):
            if previous:
                last, role = previous
                if index:
                    gap = (
                        "sentence"
                        if last.rstrip('»”")').endswith((".", "!", "?", "…"))
                        else "clause"
                    )
                elif "title" in (role, kind):
                    gap = "title"
                elif "dialogue" in (role, kind):
                    gap = "dialogue"
                else:
                    gap = "paragraph"
                yield last, timings[gap]
            previous = text, kind
        if on_line:
            on_line()
    if previous:
        yield previous[0], 0
