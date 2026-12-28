from audiogen import Title, plain as plain
from preparation import events

DEFAULTS = dict(
    scene=850, title=850, paragraph=450, dialogue=280, sentence=220, clause=100
)


def rows(lines, rules, pauses=None, on_line=None, on_title=None, on_block=None):
    timings = DEFAULTS | (pauses or {})
    previous = None
    scene = False
    for number, line in enumerate(lines):
        kind = (
            "title"
            if isinstance(line, Title)
            else "dialogue"
            if line.startswith(("—", "–", "- "))
            else "paragraph"
        )
        for text in events(line, rules, on_title=on_title):
            if text is None:
                scene = previous is not None
                continue
            on_title = None
            if previous:
                last, role, block = previous
                if block == number:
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
                row = {"text": last, "gap": timings[gap]}
                if scene:
                    row["gap"] = max(row["gap"], timings["scene"])
                    row["scene_after"] = True
                if on_block:
                    on_block(block)
                yield row
            previous = text, kind, number
            scene = False
        if on_line:
            on_line()
    if previous:
        if on_block:
            on_block(previous[2])
        yield {"text": previous[0], "gap": 0}


def fragments(lines, rules, pauses=None, on_line=None):
    for row in rows(lines, rules, pauses, on_line):
        yield row["text"], row["gap"]
