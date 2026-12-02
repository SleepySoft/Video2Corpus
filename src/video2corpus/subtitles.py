import re
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from html import unescape

TIMING = re.compile(
    r"(?P<start>(?:[0-9]{2,6}:)?[0-9]{2}:[0-9]{2}[,.][0-9]{3})"
    r"\s+-->\s+"
    r"(?P<end>(?:[0-9]{2,6}:)?[0-9]{2}:[0-9]{2}[,.][0-9]{3})(?:\s+.*)?"
)
TERMINAL = re.compile(r"""[.!?。！？…]['"”’」』）)]*$""")
DIALOGUE = re.compile(r"^(?:[-–—]\s+|<v(?:\s|>))", re.IGNORECASE)
VTT_VOICE = re.compile(r"<v(?:\.[^\s.<>]+)*(?:[ \t][^<>]*)?>")
VTT_MARKUP = re.compile(
    r"</(?:c|i|b|u|ruby|rt|v|lang)>"
    r"|<(?:c|i|b|u|ruby|rt)(?:\.[^\s.<>]+)*>"
    r"|<(?:v|lang)(?:\.[^\s.<>]+)*(?:[ \t][^<>]*)?>"
    r"|<(?:[0-9]{2,6}:)?[0-9]{2}:[0-9]{2}\.[0-9]{3}>"
)


@dataclass(frozen=True)
class Cue:
    id: str
    start_ms: int
    end_ms: int
    text: str
    has_voice: bool = False


def milliseconds(value: str) -> int:
    clock, fraction = re.split("[,.]", value)
    parts = [int(part) for part in clock.split(":")]
    if parts[-1] >= 60 or parts[-2] >= 60:
        raise ValueError(f"Invalid timestamp: {value}")
    hours, minutes, seconds = ([0] + parts if len(parts) == 2 else parts)
    return (hours * 3600 + minutes * 60 + seconds) * 1000 + int(fraction)


def parse(text: str, *, vtt: bool) -> tuple[list[Cue], list[str]]:
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n[ \t]*\n", text.strip())
    if vtt:
        if not re.fullmatch(r"WEBVTT(?:[ \t].*)?", blocks[0].split("\n", 1)[0]):
            raise ValueError("Invalid WebVTT header")
        if "X-TIMESTAMP-MAP" in text:
            raise ValueError("WebVTT timestamp maps are not supported")
        blocks = blocks[1:]
    cues = []
    ignored = 0
    for index, block in enumerate(blocks, 1):
        lines = block.splitlines()
        if vtt and lines and re.match(r"^(NOTE(?:[ \t]|$)|STYLE$|REGION$)", lines[0]):
            continue
        timing_index = next((i for i in range(min(2, len(lines)))
                             if TIMING.fullmatch(lines[i].strip())), None)
        if timing_index is not None:
            match = TIMING.fullmatch(lines[timing_index].strip())
            assert match is not None
            try:
                start = milliseconds(match["start"])
                end = milliseconds(match["end"])
            except ValueError:
                ignored += 1
                continue
            payload = " ".join(line.strip() for line in lines[timing_index + 1:] if line.strip())
            has_voice = vtt and VTT_VOICE.search(payload) is not None
            if vtt:
                payload = unescape(VTT_MARKUP.sub("", payload)).strip()
            if end > start and payload:
                cues.append(Cue(str(index), start, end, payload, has_voice))
                continue
        ignored += 1
    return cues, [f"{ignored} malformed or empty subtitle blocks ignored"] if ignored else []


def on_audio_axis(cues: list[Cue], offset: int, duration: int) -> tuple[list[Cue], list[str]]:
    mapped = []
    discarded = 0
    invalid = 0
    clipped = 0
    for cue in cues:
        if cue.end_ms <= cue.start_ms:
            invalid += 1
            continue
        start, end = cue.start_ms - offset, cue.end_ms - offset
        if end <= 0 or start >= duration:
            discarded += 1
            continue
        if start < 0 or end > duration:
            clipped += 1
        mapped.append(replace(cue, start_ms=max(0, start), end_ms=min(duration, end)))
    warnings = []
    if invalid:
        warnings.append(f"{invalid} subtitle cues have no positive duration")
    if discarded:
        warnings.append(f"{discarded} subtitle cues outside the audio timeline")
    if clipped:
        warnings.append(f"{clipped} subtitle cues clipped at an audio boundary")
    return sorted(mapped, key=lambda cue: (cue.start_ms, cue.end_ms)), warnings


def segments(cues: list[Cue], evidence: str, language: str, *, target_cues: list[Cue] | None = None) -> list[dict]:
    protected: set[int] = set()
    if target_cues:
        aligned = align([{"start_ms": cue.start_ms, "end_ms": cue.end_ms} for cue in cues], target_cues)
        protected = {i for i, match in enumerate(aligned) if match["status"] == "available"}
    groups: list[list[Cue]] = []
    for i, cue in enumerate(cues):
        if groups:
            previous = groups[-1][-1]
            first = groups[-1][0]
            gap = cue.start_ms - previous.end_ms
            if (0 <= gap <= 500 and cue.end_ms - first.start_ms <= 12_000
                    and i not in protected and i - 1 not in protected
                    and not previous.has_voice and not cue.has_voice
                    and not TERMINAL.search(previous.text)
                    and not DIALOGUE.match(previous.text) and not DIALOGUE.match(cue.text)):
                groups[-1].append(cue)
                continue
        groups.append([cue])

    result: list[dict] = []
    separator = "" if language.split("-")[0] in {"ja", "zh"} else " "
    max_end = 0
    max_index = 0
    for group in groups:
        start, end = group[0].start_ms, group[-1].end_ms
        refs = [cue.id for cue in group]
        identity = sha256(f"{evidence}:{language}:{','.join(refs)}".encode()).hexdigest()[:24]
        warnings = ["long_unit_without_internal_timing"] if end - start > 12_000 else []
        if start < max_end:
            warnings.append("overlapping_unit")
            other = result[max_index]["warnings"]
            if "overlapping_unit" not in other:
                other.append("overlapping_unit")
        if end > max_end:
            max_end, max_index = end, len(result)
        result.append({
            "segment_id": identity, "sequence": len(result) + 1, "start_ms": start, "end_ms": end,
            "source_text": separator.join(cue.text for cue in group), "timing_precision": "cue",
            "evidence_refs": refs, "warnings": warnings,
        })
    return result


def align(units: list[dict], cues: list[Cue]) -> list[dict]:
    if not cues:
        return [{"status": "missing", "text": None} for _ in units]
    matches: list[list[int]] = [[] for _ in units]
    competing: list[int] = [0 for _ in cues]
    first = 0
    for i, unit in enumerate(units):
        start, end = unit["start_ms"], unit["end_ms"]
        while first < len(cues) and cues[first].end_ms <= start:
            first += 1
        for j in range(first, len(cues)):
            cue = cues[j]
            if cue.start_ms >= end:
                break
            overlap = min(end, cue.end_ms) - max(start, cue.start_ms)
            if overlap >= min(100, (min(end - start, cue.end_ms - cue.start_ms) + 1) // 2):
                matches[i].append(j)
                competing[j] += 1
    result = []
    for unit, candidates in zip(units, matches, strict=True):
        if len(candidates) == 1 and competing[candidates[0]] == 1:
            cue = cues[candidates[0]]
            overlap = min(unit["end_ms"], cue.end_ms) - max(unit["start_ms"], cue.start_ms)
            longest = max(unit["end_ms"] - unit["start_ms"], cue.end_ms - cue.start_ms)
            if 5 * overlap >= 4 * longest:
                result.append({"status": "available", "text": cue.text, "source": "subtitle",
                               "evidence_ref": cue.id})
                continue
        result.append({"status": "low_confidence" if candidates else "missing", "text": None})
    return result


def cue_dicts(cues: list[Cue]) -> list[dict]:
    return [asdict(cue) for cue in cues]
