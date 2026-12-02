from collections.abc import Iterator
from contextlib import contextmanager, closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4

from .runtime import StudyError, check_cancel, digest, json_bytes


@contextmanager
def locked(root: Path) -> Iterator[None]:
    root.mkdir(parents=True, exist_ok=True)
    with (root / "workspace.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            def acquire() -> None:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            def acquire() -> None:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            acquire()
        except OSError as error:
            raise StudyError("Could not lock workspace; another task may be running.") from error
        yield


class Workspace:
    @classmethod
    @contextmanager
    def open(cls, root: Path, cancel: Event) -> Iterator["Workspace"]:
        with locked(root), closing(sqlite3.connect(root / "state.sqlite3")) as database:
            database.executescript("""
                CREATE TABLE IF NOT EXISTS stages (
                    key TEXT PRIMARY KEY, folder TEXT NOT NULL, files TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS releases (
                    path TEXT PRIMARY KEY, project TEXT NOT NULL, plan TEXT NOT NULL,
                    manifest TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS translations (
                    key TEXT PRIMARY KEY, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, options TEXT NOT NULL, state TEXT NOT NULL
                );
            """)
            yield cls(root, database, cancel)

    def __init__(self, root: Path, database: sqlite3.Connection, cancel: Event):
        self.root, self.database, self.cancel = root, database, cancel
        self.objects = self.root / "objects"
        self.objects.mkdir(exist_ok=True)

    def stage(self, stage_key: str, filenames: tuple[str, ...], build) -> tuple[Path, dict[str, str]]:
        import json

        row = self.database.execute("SELECT folder, files FROM stages WHERE key=?", (stage_key,)).fetchone()
        if row:
            folder, files = self.objects / row[0], json.loads(row[1])
            if set(files) == set(filenames) and self.valid(folder, files):
                return folder, files
        with TemporaryDirectory(prefix=".staging-", dir=self.objects) as temporary:
            source = Path(temporary)
            build(source)
            files = {name: digest(source / name, self.cancel) for name in filenames}
            check_cancel(self.cancel)
            folder = self.objects / uuid4().hex
            source.rename(folder)
            with self.database:
                self.database.execute("INSERT OR REPLACE INTO stages VALUES (?, ?, ?)",
                                      (stage_key, folder.name, json_bytes(files)))
        return folder, files

    def valid(self, directory: Path, files: dict[str, str]) -> bool:
        try:
            return all(digest(directory / name, self.cancel) == signature for name, signature in files.items())
        except OSError:
            return False
