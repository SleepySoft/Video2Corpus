from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
from threading import Event

from .progress import Measure
from .runtime import StudyError, command, digest, executable

DEMUXERS = "mov,matroska,webm,wav,mp3,flac,ogg,aac,mpegts,avi"
AUDIO_NAME = "audio.mp3"


class MediaTools:
    def __init__(self, bin_dir: Path | None, cancel: Event):
        self.ffmpeg = executable("ffmpeg", bin_dir)
        self.ffprobe = executable("ffprobe", bin_dir)
        self.cancel = cancel
        self.identity = [digest(Path(tool), cancel) for tool in (self.ffmpeg, self.ffprobe)]

    def probe(self, path: Path) -> dict:
        raw = command([
            self.ffprobe, "-v", "error", "-protocol_whitelist", "file",
            "-format_whitelist", DEMUXERS, "-select_streams", "a:0",
            "-show_entries", "format=start_time,duration:stream=start_time,duration",
            "-of", "json", str(path),
        ], self.cancel, "Could not probe audio")
        try:
            result = json.loads(raw)
            if not result["streams"]:
                raise StudyError("Media has no audio track")
            return result
        except (ValueError, KeyError) as error:
            raise StudyError("Invalid media probe result") from error

    def convert(self, source: Path, output: Path, progress: Measure | None = None) -> dict:
        info = self.probe(source)
        format_start = info["format"].get("start_time")
        audio_start = info["streams"][0].get("start_time")
        # If both are missing (e.g. PCM WAV), FFmpeg starts from zero.
        offset = None if (format_start is None) != (audio_start is None) else (
            to_ms(audio_start) - to_ms(format_start) if audio_start is not None else 0
        )
        duration_value = info["streams"][0].get("duration") or info["format"].get("duration")
        try:
            estimated = to_ms(duration_value)
        except StudyError:
            estimated = 0

        def report(line: bytes) -> None:
            _, _, value = line.partition(b"=")
            if progress is not None and line.startswith(b"out_time_us=") and value.lstrip(b"-").isdigit():
                progress(max(0, int(value) // 1000), estimated if estimated > 0 else None)

        command([
            self.ffmpeg, "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
            *([] if progress is None else ["-progress", "pipe:1", "-stats_period", "0.5"]),
            "-format_whitelist", DEMUXERS, "-i", str(source), "-map", "0:a:0", "-map_metadata", "-1",
            "-map_chapters", "-1", "-af", "asetpts=PTS-STARTPTS,aresample=async=1:first_pts=0",
            "-c:a", "libmp3lame", "-b:a", "128k", "-ar", "48000", "-ac", "2", str(output),
        ], self.cancel, "Could not generate playback audio", on_line=report if progress is not None else None)
        output_info = self.probe(output)
        duration_value = output_info["streams"][0].get("duration")
        if duration_value is None:
            duration_value = output_info["format"].get("duration")
        duration = to_ms(duration_value) - to_ms(output_info["streams"][0].get("start_time", "0"))
        if duration <= 0:
            raise StudyError("Playback audio has no measurable duration")
        return {"duration_ms": duration, "source_offset_ms": offset}


def to_ms(value: str | None) -> int:
    try:
        if value is not None:
            return round(Decimal(value) * 1000)
    except (InvalidOperation, ValueError, OverflowError) as error:
        raise StudyError("Invalid media timestamp") from error
    raise StudyError("Missing media timestamp")
