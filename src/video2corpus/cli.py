import argparse
from collections.abc import Sequence
from pathlib import Path
import signal
import sys
from threading import Event

from .asr import worker as transcribe
from .pipeline import Options, PROCESS_ERRORS, run
from .runtime import Cancelled, app_home


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "_bundled_translate":
        from .bundled import worker as translate
        if len(args) != 6:
            return 2
        try:
            translate(*args[1:])
        except (*PROCESS_ERRORS, RuntimeError) as error:
            print(error, file=sys.stderr)
            return 1
        return 0
    if args and args[0] == "_online":
        from .online import worker
        try:
            worker(*args[1:])
        except PROCESS_ERRORS as error:
            print(error, file=sys.stderr)
            return 1
        return 0
    if args and args[0] == "_asr":
        if len(args) != 5:
            return 2
        try:
            transcribe(args[1], args[2], args[3], args[4])
        except PROCESS_ERRORS as error:
            print(error, file=sys.stderr)
            return 1
        return 0

    parser = argparse.ArgumentParser(prog="video2corpus", description="Build an offline language-learning package.")
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("run", help="Process local media")
    start.add_argument("input", type=Path)
    start.add_argument("--output", type=Path, required=True)
    start.add_argument("--subtitle", type=Path, help="UTF-8 source SRT or VTT")
    start.add_argument("--target-subtitle", type=Path)
    start.add_argument("--source-language", default="auto")
    start.add_argument("--target-language", default="zh-Hans")
    start.add_argument("--asr-model", type=Path, help="Local faster-whisper model directory")
    start.add_argument("--ffmpeg-bin", type=Path, help="Directory containing FFmpeg and ffprobe")
    start.add_argument("--ollama-model", help="Opt-in installed local Ollama model")
    resume = commands.add_parser("resume", help="Reuse checkpoints from a previous run")
    retry = commands.add_parser("retry-translation", help="Retry failed translations and republish")
    retry.add_argument("--ollama-model", help="Optionally change the local model")
    for subcommand in (resume, retry):
        subcommand.add_argument("run_id", nargs="?", help="Defaults to most recent run")
    for subcommand in (start, resume, retry):
        subcommand.add_argument("--workspace", type=Path, default=app_home(), help="Application state directory")
    values = vars(parser.parse_args(args))
    root, name = values.pop("workspace"), values.pop("command")
    cancel = Event()
    previous_handler = signal.signal(signal.SIGINT, lambda _sig, _frame: cancel.set())
    try:
        report = lambda message: print(message, file=sys.stderr, flush=True)
        if name == "run":
            result = run(Options(**values), root, cancel, report)
        else:
            result = run(None, root, cancel, report, previous=values["run_id"],
                         ollama_override=values.get("ollama_model"))
    except Cancelled as error:
        print(error, file=sys.stderr)
        return 130
    except PROCESS_ERRORS as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGINT, previous_handler)
    for warning in result.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    print(result.directory / "study.html")
    return 0
