import argparse
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unicodedata
import wave
import xml.etree.ElementTree as ET


class Title(str):
    pass


def plain(text):
    return text.replace("\u0301", "").replace("\u0341", "")


def compact(text):
    normalized = unicodedata.normalize("NFC", text)
    return "".join(
        c for c in normalized if not c.isspace() and c not in "\u00ad\u200b\ufeff"
    )


def is_scene(text):
    signs = compact(text)
    if not signs or signs.count(signs[0]) != len(signs):
        return False
    return signs[0] == "⁂" or (len(signs) >= 3 and signs[0] in "*∗⁎＊★☆•·◆◇-–—_=─═")


def chapters(book):
    root = ET.parse(book).getroot()
    for node in root.iter():
        node.tag = node.tag.split("}")[-1]
    if root.tag != "FictionBook":
        raise ValueError("Ожидается файл FB2")

    def blocks(node):
        if node.tag == "title":
            yield Title(" ".join(" ".join(node.itertext()).split()))
        elif node.tag in ("p", "v", "subtitle", "text-author", "td", "th", "date"):
            yield " ".join("".join(node.itertext()).split())
        elif node.tag != "image":
            for child in node:
                yield from blocks(child)

    def sections(node):
        lines = []
        for child in node:
            if child.tag == "section":
                if lines:
                    yield lines
                    lines = []
                yield from sections(child)
            else:
                lines.extend(filter(bool, blocks(child)))
        if lines:
            yield lines

    for body in root.findall("body"):
        if body.get("name", "").lower() not in ("notes", "comments"):
            yield from sections(body)


def render(lines, target, voice, rate):
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        tmp = Path(folder)
        chunks = textwrap.wrap("\n".join(lines), 2000, replace_whitespace=False)
        for i, chunk in enumerate(chunks):
            (tmp / f"{i:06}.txt").write_text(chunk, encoding="utf-8")
        subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(Path(__file__).with_name("speak.ps1")),
                folder,
                voice,
                str(rate),
            ],
            check=True,
        )
        with wave.open(str(tmp / "chapter.wav"), "wb") as out:
            for i in range(len(chunks)):
                with wave.open(str(tmp / f"{i:06}.txt.wav")) as part:
                    if i == 0:
                        out.setparams(part.getparams())
                    if not part.getnframes():
                        raise ValueError("Пустая запись")
                    out.writeframes(part.readframes(part.getnframes()))
        (tmp / "chapter.wav").rename(target)


def main():
    parser = argparse.ArgumentParser(description="Озвучка FB2 для Windows")
    parser.add_argument("book", nargs="?", type=Path)
    parser.add_argument("--voice", choices=["Irina", "Pavel"], default="Irina")
    parser.add_argument("--rate", type=float, default=1.0)
    args = parser.parse_args()
    if not 0.5 <= args.rate <= 2:
        parser.error("Скорость от 0.5 до 2")
    if not args.book:
        from tkinter.filedialog import askopenfilename

        name = askopenfilename(filetypes=[("FictionBook", "*.fb2")])
        if not name:
            return
        args.book = Path(name)
    parts = [
        [line for line in lines if compact(plain(line)) and not is_scene(plain(line))]
        for lines in chapters(args.book)
    ]
    if not any(parts):
        parser.error("В книге нет текста")
    base = args.book.with_name(f"{args.book.stem}_{args.voice}")
    dest = base
    index = 1
    while dest.exists():
        index += 1
        dest = base.with_name(f"{base.name}_{index}")
    dest.mkdir()
    print(dest.resolve())
    for i, lines in enumerate(parts, 1):
        if not lines:
            continue
        print(f"{i}/{len(parts)} {lines[0][:60]}", flush=True)
        render(lines, dest / f"{i:04}.wav", args.voice, args.rate)


if __name__ == "__main__":
    main()
