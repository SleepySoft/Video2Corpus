import json
from pathlib import Path
import sys
from threading import Event

from .progress import Measure, emit, parse_measure
from .runtime import StudyError, command, digest


def model_files(model: Path, cancel: Event) -> dict[str, str]:
    if not (model / "model.bin").is_file() or not (model / "tokenizer.json").is_file():
        raise StudyError("Choose a local faster-whisper model directory with model.bin and tokenizer.json.")
    return {path.relative_to(model).as_posix(): digest(path, cancel)
            for path in sorted(model.rglob("*")) if path.is_file()}


def transcribe(audio: Path, model: Path, language: str, output: Path, cancel: Event,
               progress: Measure | None = None) -> dict:
    args = [sys.executable]
    if not getattr(sys, "frozen", False):
        args += ["-m", "video2corpus"]
    command([*args, "_asr", str(audio), str(model), language, str(output)], cancel, "ASR failed",
            on_line=parse_measure(progress))
    return json.loads(output.read_bytes())


def worker(audio: str, model: str, language: str, output: str) -> None:
    from .runtime import json_bytes
    try:
        from faster_whisper import WhisperModel
    except ImportError as error:
        raise StudyError("Install Video2Corpus with the [asr] extra to enable transcription.") from error
    engine = WhisperModel(model, device="cpu", compute_type="int8", local_files_only=True)
    segments, info = engine.transcribe(audio, language=None if language == "auto" else language.split("-")[0])
    cues = []
    duration = round(info.duration * 1000)
    emit(0, duration)
    for segment in segments:
        end = round(segment.end * 1000)
        emit(end, duration)
        if segment.text.strip() and segment.end > segment.start:
            cues.append({"id": str(segment.id), "start_ms": round(segment.start * 1000),
                         "end_ms": end, "text": segment.text.strip()})
    Path(output).write_bytes(json_bytes({"language": info.language, "cues": cues}))
