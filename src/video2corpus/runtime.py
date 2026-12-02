from collections.abc import Callable
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from typing import BinaryIO


class StudyError(Exception):
    pass


class Cancelled(StudyError):
    pass


def check_cancel(cancel: Event) -> None:
    if cancel.is_set():
        raise Cancelled("Processing cancelled")


def digest(path: Path, cancel: Event) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            check_cancel(cancel)
            value.update(chunk)
    return value.hexdigest()


def json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")


def key(*values: object) -> str:
    return hashlib.sha256(json_bytes(values)).hexdigest()


def app_home() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "Video2Corpus"


def executable(name: str, bin_dir: Path | None) -> str:
    filename = name + (".exe" if os.name == "nt" else "")
    bundled = Path(sys.executable).parent / "runtime"
    if bin_dir is not None or getattr(sys, "frozen", False):
        candidate = (bin_dir or bundled).resolve() / filename
        if candidate.is_file():
            return str(candidate)
    else:
        found = shutil.which(filename)
        if found:
            return str(Path(found).resolve())
    raise StudyError(f"{filename} not found; supply the FFmpeg binary directory.")


def command(args: list[str], cancel: Event, label: str, *, on_line: Callable[[bytes], None] | None = None) -> bytes:
    check_cancel(cancel)
    with ExitStack() as stack:
        stdout: int | BinaryIO = subprocess.PIPE
        read_output = None
        if on_line is not None:
            path = Path(stack.enter_context(TemporaryDirectory(prefix="videostudy-progress-"))) / "stdout"
            stdout = stack.enter_context(path.open("wb"))
            read_output = stack.enter_context(path.open("rb"))

        def drain() -> None:
            if read_output is None or on_line is None:
                return
            while True:
                position = read_output.tell()
                line = read_output.readline()
                if not line.endswith(b"\n"):
                    read_output.seek(position)
                    return
                on_line(line.rstrip())

        process = stack.enter_context(subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=stdout, env=dict(os.environ, PYTHONIOENCODING="utf-8"),
            stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ))
        try:
            while True:
                check_cancel(cancel)
                try:
                    output, errors = process.communicate(timeout=0.15)
                    break
                except subprocess.TimeoutExpired:
                    drain()
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        if process.returncode:
            detail = errors.decode("utf-8", "replace").strip().splitlines()
            message = detail[-1][:300] if detail else f"exit status {process.returncode}"
            raise StudyError(f"{label}: {message}")
        drain()
    return output or b""
