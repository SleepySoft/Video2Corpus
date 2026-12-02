from collections.abc import Callable
from dataclasses import dataclass

Measure = Callable[[int, int | None], None]


@dataclass(frozen=True)
class Progress:
    stage: str
    done: int = 0
    total: int | None = None


Report = Callable[[Progress], None]


def measure(report: Report | None, stage: str) -> Measure | None:
    if report is None:
        return None
    report(Progress(stage))
    return lambda done, total: report(Progress(stage, done, total))


def parse_measure(callback: Measure | None) -> Callable[[bytes], None] | None:
    if callback is None:
        return None

    def line(data: bytes) -> None:
        if data.startswith(b"V2C_PROGRESS "):
            _, done, total = data.split()
            callback(int(done), int(total) or None)
    return line


def emit(done: int, total: int | None) -> None:
    print(f"V2C_PROGRESS {done} {total or 0}", flush=True)
