"""Long-term memory of the Doctor: profile, goals, preferences, consents and a short log."""

from __future__ import annotations

import json
import time

from . import gamedata

SECTIONS = ("profile", "goals", "preferences", "consents", "notes")
_LOG_LIMIT = 40


def _path():
    return gamedata.state_dir() / "memory.json"


def load() -> dict:
    path = _path()
    data = json.loads(path.read_bytes()) if path.is_file() else {}
    for section in SECTIONS:
        data.setdefault(section, {})
    data.setdefault("log", [])
    return data


def _store(data: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def remember(section: str, key: str, value: str) -> dict:
    if section not in SECTIONS:
        raise ValueError(f"section must be one of {SECTIONS}")
    if not key.strip() or len(key) > 80 or len(value) > 2000:
        raise ValueError("key must be 1-80 characters and value at most 2000")
    data = load()
    data[section][key.strip()] = {"value": value, "updated": time.strftime("%Y-%m-%d %H:%M")}
    _store(data)
    return {section: data[section]}


def forget(section: str, key: str) -> dict:
    data = load()
    removed = data.get(section, {}).pop(key, None)
    _store(data)
    return {"removed": removed is not None}


def log(event: str) -> None:
    data = load()
    data["log"] = (data["log"] + [{"at": time.strftime("%Y-%m-%d %H:%M"), "event": event[:500]}])[-_LOG_LIMIT:]
    _store(data)


def recall() -> dict:
    data = load()
    data["log"] = data["log"][-15:]
    return data


def consented(key: str) -> bool:
    entry = load()["consents"].get(key)
    return bool(entry) and str(entry["value"]).strip().lower() in ("yes", "true", "同意", "允许", "1")
