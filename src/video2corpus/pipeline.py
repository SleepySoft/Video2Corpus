from collections.abc import Callable
from dataclasses import asdict, dataclass, fields, replace
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from importlib.resources import files
import json
from pathlib import Path
from shutil import disk_usage
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4
import re
import sqlite3

from . import asr, bundled, export, subtitles, translation
from .media import AUDIO_NAME, MediaTools
from .progress import Measure, Report, measure
from .runtime import Cancelled, StudyError, check_cancel, digest, json_bytes, key
from .workspace import Workspace

LANGUAGE = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")
PATH_FIELDS = {"input", "output", "subtitle", "target_subtitle", "asr_model", "ffmpeg_bin"}
SCHEMA_VERSION = 1


@dataclass(frozen=True)
class Options:
    input: Path
    output: Path
    subtitle: Path | None = None
    target_subtitle: Path | None = None
    source_language: str = "auto"
    target_language: str = "zh-Hans"
    asr_model: Path | None = None
    ffmpeg_bin: Path | None = None
    ollama_model: str | None = None
    display_title: str | None = None
    queue_number: int | None = None

    def absolute(self) -> "Options":
        return replace(self, **{name: value.resolve() for name, value in asdict(self).items()
                                if name in PATH_FIELDS and value is not None})

    def record(self) -> bytes:
        return json_bytes({name: str(value) if isinstance(value, Path) else value
                           for name, value in asdict(self).items()})


@dataclass(frozen=True)
class Result:
    run_id: str
    directory: Path
    status: str
    translated: int
    total: int
    warnings: tuple[str, ...]


def load_run(workspace: Workspace, run_id: str | None) -> tuple[str, Options]:
    if run_id is None:
        row = workspace.database.execute("SELECT id, options FROM runs ORDER BY rowid DESC LIMIT 1").fetchone()
    else:
        row = workspace.database.execute("SELECT id, options FROM runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise StudyError("Run not found in this workspace")
    values = json.loads(row[1])
    return row[0], Options(**{field.name: (Path(values[field.name]) if field.name in PATH_FIELDS
                                         and values[field.name] is not None else values[field.name])
                              for field in fields(Options) if field.name in values})


def valid_options(options: Options) -> None:
    if not options.input.is_file():
        raise StudyError("Choose an existing local audio or video file")
    if options.source_language != "auto" and not LANGUAGE.fullmatch(options.source_language):
        raise StudyError("Invalid source language tag")
    if options.target_language.lower() in {"auto", "und"} or not LANGUAGE.fullmatch(options.target_language):
        raise StudyError("Invalid target language tag")
    for path in (options.subtitle, options.target_subtitle):
        if path is not None and (not path.is_file() or path.suffix.lower() not in {".srt", ".vtt"}):
            raise StudyError(f"Choose an existing SRT or WebVTT subtitle: {path.name}")
    if options.ollama_model and (not translation.LOCAL_MODEL.fullmatch(options.ollama_model)
                                 or "cloud" in options.ollama_model.lower()):
        raise StudyError("Use a local Ollama model name, not a remote or cloud model.")


def read_track(workspace: Workspace, path: Path, role: str, media: dict) -> tuple[list, dict, list[str]]:
    raw = path.read_bytes()
    identity = key("subtitle-v1", sha256(raw).hexdigest(), path.suffix.lower(), role)
    workspace.stage(identity, ("subtitle.raw",), lambda folder: (folder / "subtitle.raw").write_bytes(raw))
    cues = []
    try:
        original, warnings = subtitles.parse(raw.decode("utf-8-sig"), vtt=path.suffix.lower() == ".vtt")
        offset = media["source_offset_ms"]
        if offset is None:
            warnings.append("Cannot map subtitles to playback audio; the input timeline is ambiguous")
        else:
            cues, mapping_warnings = subtitles.on_audio_axis(original, offset, media["duration_ms"])
            warnings.extend(mapping_warnings)
    except ValueError as error:
        warnings = [f"Could not read {role} subtitle: {error}"]
    return cues, {"id": identity, "type": "sidecar", "file": path.name}, warnings


def publish(workspace: Workspace, output: Path, corpus: dict, audio: Path,
            audio_signature: str, progress: Measure | None = None, *, queue_number: int | None = None) -> Path:
    plan = key("export-v1", corpus, audio_signature,
               files("video2corpus").joinpath("study.html").read_text(encoding="utf-8"))
    label = None
    if queue_number is not None:
        title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", corpus["title"]).strip()
        title = title[:80].rstrip(" .") or "Untitled"
        label = f"{queue_number:03d} - {title}"
        plan = key(plan, label)
    project = corpus["project_id"]
    output.mkdir(parents=True, exist_ok=True)
    for path, hashes in workspace.database.execute(
        "SELECT path, manifest FROM releases WHERE project=? AND plan=? ORDER BY rowid DESC", (project, plan)
    ):
        existing = Path(path)
        if existing.parent == output and workspace.valid(existing, json.loads(hashes)):
            if progress is not None:
                progress(1, 1)
            return existing
    if disk_usage(output).free < audio.stat().st_size + 1024 * 1024:
        raise StudyError("Not enough disk space to publish a new learning package")
    with TemporaryDirectory(prefix=".video2corpus-", dir=output) as temp:
        staging = Path(temp)
        export.publish_files(staging, corpus, audio)
        artifacts = list(staging.iterdir())
        total = len(artifacts) + 1
        hashes = {}
        if progress is not None:
            progress(0, total)
        for path in artifacts:
            hashes[path.name] = digest(path, workspace.cancel)
            if progress is not None:
                progress(len(hashes), total)
        (staging / "manifest.json").write_bytes(json_bytes({
            "schema_version": SCHEMA_VERSION, "project_id": project, "duration_ms": corpus["duration_ms"],
            "status": corpus["status"], "files": hashes,
        }))
        hashes["manifest.json"] = digest(staging / "manifest.json", workspace.cancel)
        check_cancel(workspace.cancel)
        if label is None:
            directory = output / f"{project[:12]}-{uuid4().hex[:12]}"
            staging.rename(directory)
        else:
            revision = 1
            while True:
                directory = output / (label if revision == 1 else f"{label} ({revision})")
                if not directory.exists() and not directory.is_symlink():
                    try:
                        staging.rename(directory)
                    except FileExistsError:
                        pass
                    else:
                        break
                revision += 1
        with workspace.database:
            workspace.database.execute("INSERT INTO releases VALUES (?,?,?,?)",
                                       (str(directory), project, plan, json_bytes(hashes)))
        if progress is not None:
            progress(total, total)
    return directory


def run(options: Options | None, root: Path, cancel: Event, progress: Callable[[str], None],
        *, previous: str | None = None, ollama_override: str | None = None,
        queue_output: tuple[Path, int] | None = None, report: Report | None = None) -> Result:
    with Workspace.open(root.resolve(), cancel) as workspace:
        if options is None:
            _, options = load_run(workspace, previous)
            if ollama_override is not None:
                options = replace(options, ollama_model=ollama_override or None)
            if queue_output is not None:
                output, number = queue_output
                options = replace(options, output=output.resolve(), queue_number=number)
        else:
            options = options.absolute()
        valid_options(options)
        run_id = uuid4().hex
        with workspace.database:
            workspace.database.execute("INSERT INTO runs VALUES (?,?,?)", (run_id, options.record(), "running"))
        progress(f"Run ID: {run_id}")
        state = "failed"
        try:
            result = execute(options, workspace, run_id, progress, report)
            state = result.status
            return result
        except Cancelled:
            state = "cancelled"
            raise
        finally:
            with workspace.database:
                workspace.database.execute("UPDATE runs SET state=? WHERE id=?", (state, run_id))


def execute(options: Options, workspace: Workspace, run_id: str, progress: Callable[[str], None],
            report: Report | None = None) -> Result:
    cancel = workspace.cancel
    progress("Checking media and available tools")
    measure(report, "prepare")
    project = digest(options.input, cancel)
    tools = MediaTools(options.ffmpeg_bin, cancel)

    def convert(folder: Path) -> None:
        info = tools.convert(options.input, folder / AUDIO_NAME, measure(report, "audio"))
        if digest(options.input, cancel) != project:
            raise StudyError("The input changed during processing; try again")
        (folder / "media.json").write_bytes(json_bytes(info))

    progress("Preparing playback audio")
    audio_dir, hashes = workspace.stage(key("audio-v2", project, tools.identity), (AUDIO_NAME, "media.json"), convert)
    media = json.loads((audio_dir / "media.json").read_bytes())
    audio = audio_dir / AUDIO_NAME
    warnings: list[str] = []
    cues = []
    evidence = {}
    source_language = options.source_language
    progress("Checking source subtitles")
    measure(report, "source")
    if options.subtitle is not None:
        cues, evidence, warnings = read_track(workspace, options.subtitle, "source", media)
        if cues and source_language == "auto":
            source_language = "und"
            warnings.append("Source subtitle language was not specified")
    if not cues:
        asr_model = options.asr_model or bundled.model(bundled.ASR)
        if asr_model is None:
            detail = f" ({'; '.join(warnings)})" if warnings else ""
            raise StudyError(f"No usable source subtitle{detail}; choose subtitles or a local ASR model")
        progress("Transcribing with local CPU ASR")
        try:
            dependencies = {library: version(library) for library in ("faster-whisper", "ctranslate2", "av")}
        except PackageNotFoundError as error:
            raise StudyError("Install Video2Corpus with the [asr] extra to enable transcription.") from error
        model = asr.model_files(asr_model, cancel)
        identity = key("asr-v1", hashes[AUDIO_NAME], model, dependencies, source_language)
        folder, _ = workspace.stage(identity, ("asr.json",),
                                    lambda folder: asr.transcribe(audio, asr_model, source_language,
                                                                  folder / "asr.json", cancel,
                                                                  measure(report, "asr")))
        raw = json.loads((folder / "asr.json").read_bytes())
        source_language = raw["language"]
        evidence = {"id": identity, "type": "asr", "versions": dependencies, "model_digest": key(model)}
        cues, asr_warnings = subtitles.on_audio_axis([subtitles.Cue(**cue) for cue in raw["cues"]],
                                                    0, media["duration_ms"])
        warnings.extend(asr_warnings)
    if not cues:
        raise StudyError("There is no usable source text in the media")
    progress("Aligning and translating subtitles")
    measure(report, "align")
    target_cues, target_evidence = [], None
    if options.target_subtitle is not None:
        target_cues, target_evidence, target_warnings = read_track(workspace, options.target_subtitle,
                                                                "target", media)
        warnings.extend(target_warnings)
    units = subtitles.segments(cues, evidence["id"], source_language, target_cues=target_cues)
    translated = subtitles.align(units, target_cues)
    embedded_mt = bundled.model(bundled.MT)
    if options.ollama_model:
        warnings.extend(translation.supplement(workspace, project, units, translated, source_language,
                                               options.target_language, options.ollama_model, cancel,
                                               measure(report, "ollama")))
    if embedded_mt is not None:
        warnings.extend(bundled.supplement(workspace, units, translated, source_language,
                                          options.target_language, embedded_mt, cancel,
                                          measure(report, "translate") if any(
                                              value["status"] != "available" for value in translated) else None))
    available = sum(value["status"] == "available" for value in translated)
    status = "bilingual" if available == len(units) else "partial_bilingual" if available else "source_only"
    if available != len(units):
        warnings.append(f"{len(units) - available} of {len(units)} units lack a usable translation")
        if options.target_subtitle is None and not options.ollama_model and embedded_mt is None:
            warnings.append("No target subtitle or local translation model was selected")
    for unit, value in zip(units, translated, strict=True):
        unit["translation"] = value
    corpus = {
        "schema_version": SCHEMA_VERSION, "project_id": project, "title": options.display_title or options.input.stem,
        **media, "source_language": source_language, "target_language": options.target_language,
        "source_evidence": evidence, "target_evidence": target_evidence,
        "status": status, "warnings": warnings, "segments": units,
    }
    progress("Publishing offline learning package")
    directory = publish(workspace, options.output, corpus, audio, hashes[AUDIO_NAME], measure(report, "publish"),
                        queue_number=options.queue_number)
    return Result(run_id, directory, status, available, len(units), tuple(warnings))


PROCESS_ERRORS = (StudyError, OSError, sqlite3.Error)
