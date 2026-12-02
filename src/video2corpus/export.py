from html import escape
from importlib.resources import files
from pathlib import Path
import re
from shutil import copyfile

from .runtime import json_bytes


def timestamp(ms: int) -> str:
    seconds, fraction = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{fraction:03}"


def srt(rows: list[tuple[int, int, str]]) -> str:
    return "".join(f"{i}\n{timestamp(start)} --> {timestamp(end)}\n{text}\n\n"
                   for i, (start, end, text) in enumerate(rows, 1))


def publish_files(directory: Path, corpus: dict, audio: Path) -> None:
    copyfile(audio, directory / audio.name)
    (directory / "corpus.json").write_bytes(json_bytes(corpus))
    source, target, cards = [], [], []
    for unit in corpus["segments"]:
        start, end = unit["start_ms"], unit["end_ms"]
        translation = unit["translation"]
        source.append((start, end, unit["source_text"]))
        if translation["status"] == "available":
            target.append((start, end, " ".join(translation["text"].splitlines())))
        cards.append(
            f'<li id="seg-{unit["segment_id"]}">'
            f'<button type="button" class="listen" data-start="{start}" data-end="{end}" '
            f'aria-label="Play sentence {unit["sequence"]}">Play {timestamp(start)[:-4]}</button>'
            f'<div><p>{escape(unit["source_text"])}</p>'
            f'<p class="translation">{escape(translation["text"] or "Translation unavailable")}</p>'
            '</div></li>'
        )
    (directory / "source.srt").write_text(srt(source), encoding="utf-8", newline="\n")
    if target:
        path = directory / f'translation.{corpus["target_language"]}.srt'
        path.write_text(srt(target), encoding="utf-8", newline="\n")
    template = files("video2corpus").joinpath("study.html").read_text(encoding="utf-8")
    fields = {
        "TITLE": escape(corpus["title"]),
        "AUDIO": escape(audio.name),
        "CARDS": "".join(cards),
        "SUMMARY": f'{len(cards)} units · {len(target)} translated · {escape(corpus["source_language"])}',
        "WARNINGS": "".join(f"<li>{escape(text)}</li>" for text in corpus["warnings"]),
    }
    html = re.sub(r"@@([A-Z]+)@@", lambda match: fields[match[1]], template)
    (directory / "study.html").write_text(html, encoding="utf-8", newline="\n")
