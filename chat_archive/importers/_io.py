import json
import shutil
import sqlite3
import tempfile
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path


def load_json_from(path: Path, names: tuple[str, ...]):
    """Load the first JSON member with one of these names from a zip, or the file itself."""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            members = [m for m in z.namelist() if Path(m).name in names]
            if not members:
                raise ValueError(f"{path.name}: none of {names} in the archive")
            with z.open(sorted(members, key=len)[0]) as f:
                return json.load(f)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_json_members(path: Path, pattern: str) -> list:
    """Load every JSON member whose file name matches the regex, in name order, from a zip; or the file itself."""
    import re
    rx = re.compile(pattern)
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            members = sorted(m for m in z.namelist() if rx.fullmatch(Path(m).name))
            if not members:
                raise ValueError(f"{path.name}: no member matching {pattern} in the archive")
            out = []
            for m in members:
                with z.open(m) as f:
                    out.append(json.load(f))
            return out
    with open(path, encoding="utf-8") as f:
        return [json.load(f)]


def files_for(path: Path, pattern: str) -> list[Path]:
    return [path] if path.is_file() else sorted(p for p in path.rglob(pattern) if p.is_file())


@contextmanager
def sqlite_snapshot(path: Path, attempts: int = 3):
    """A consistent, single-file copy of a live SQLite database (WAL mode), for reading only.

    The original is never opened: the database and its WAL are copied to a private temp dir, the copy is
    checked, then consolidated with SQLite's backup API. A copy taken mid-checkpoint fails the check and is
    retried. The temp dir is removed afterwards.
    """
    path = Path(path)
    for attempt in range(attempts):
        tmp = Path(tempfile.mkdtemp(prefix="chat-archive-snap-"))
        try:
            copy = tmp / "copy.sqlite"
            shutil.copyfile(path, copy)
            wal = path.with_name(path.name + "-wal")
            if wal.exists():
                shutil.copyfile(wal, tmp / "copy.sqlite-wal")
            try:
                src = sqlite3.connect(copy)
                ok = src.execute("PRAGMA quick_check").fetchone()[0] == "ok"
                if ok:
                    out = tmp / path.name
                    dst = sqlite3.connect(out)
                    src.backup(dst)
                    dst.close()
                src.close()
            except sqlite3.DatabaseError:
                ok = False
            if ok:
                for f in tmp.glob("copy.sqlite*"):
                    f.unlink()
                yield out
                return
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        time.sleep(1 + attempt)
    raise RuntimeError(f"{path.name}: no consistent snapshot after {attempts} attempts")


def read_only(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
