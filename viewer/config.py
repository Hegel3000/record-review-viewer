"""Where the record review archive lives.

The configuration is a JSON file, either one entry like config.example.json or a list under
"collections" in which the entry of type "gramophone" is used. Paths are relative to that file.
"""
import json
from pathlib import Path

from gramophone_archive import GramophoneArchive

FILES = ("metadata", "works", "bodies")


def revision(info):
    return f"{info.st_dev:x}-{info.st_ino:x}-{info.st_size:x}-{info.st_mtime_ns:x}"


def load_archive(config_path):
    """Return (archive, title) for the record reviews named in the configuration file."""
    config_path = Path(config_path).expanduser().resolve()
    entry = json.loads(config_path.read_text(encoding="utf-8"))
    if "collections" in entry:
        entry = next(c for c in entry["collections"] if c["type"] == "gramophone")
    folder = config_path.parent

    def paths(item):
        return {key: (folder / Path(item[key]).expanduser()).resolve() for key in FILES}

    main = paths(entry)
    images = entry.get("images")
    images = (folder / Path(images).expanduser()).resolve() if images else main["metadata"].parent / "images"
    sources = [(source["name"], paths(source)) for source in entry.get("sources", [])]
    archive = GramophoneArchive(main, revision, images, sources, entry.get("main_source", "Gramophone"))
    return archive, entry.get("title", "Record reviews")
