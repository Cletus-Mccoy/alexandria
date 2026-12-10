import json
import zipfile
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


def files_for(path: Path, pattern: str) -> list[Path]:
    return [path] if path.is_file() else sorted(p for p in path.rglob(pattern) if p.is_file())
