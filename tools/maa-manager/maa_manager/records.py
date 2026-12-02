"""Persistent Box and depot records with timestamped history.

Each scan writes the current record (``box.json`` / ``depot.json``) and appends a compact
snapshot to ``history/<name>.jsonl`` so the assistant can tell what changed between scans:
resources gained or spent, promotions, level-ups and new operators.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import gamedata

HISTORY_LIMIT = 60
_BOX_FIELDS = ("elite", "level", "potential")


def _dir() -> Path:
    return gamedata.state_dir()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _compact(name: str, data: dict) -> dict:
    if name == "box":
        return {op: [record.get(k) for k in _BOX_FIELDS] for op, record in data.items()}
    return data


def save(name: str, data: dict, history: bool = True) -> None:
    """Store the current record; scans (history=True) also append a snapshot."""
    _write(_dir() / f"{name}.json", json.dumps(data, ensure_ascii=False, indent=1))
    if not history:
        return
    path = _dir() / "history" / f"{name}.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    lines.append(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "data": _compact(name, data)},
                            ensure_ascii=False))
    _write(path, "\n".join(lines[-HISTORY_LIMIT:]) + "\n")


def snapshots(name: str, limit: int = HISTORY_LIMIT) -> list[dict]:
    path = _dir() / "history" / f"{name}.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()[-limit:] if line]


def scanned_at(name: str) -> str | None:
    latest = snapshots(name, 1)
    if latest:
        return latest[0]["at"]
    path = _dir() / f"{name}.json"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(path.stat().st_mtime)) if path.is_file() else None


def age_hours(name: str) -> float | None:
    stamp = scanned_at(name)
    if not stamp:
        return None
    return round((time.time() - time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))) / 3600, 1)


def depot_changes(old: dict, new: dict) -> dict[str, int]:
    keys = set(old) | set(new)
    return {k: new.get(k, 0) - old.get(k, 0) for k in keys if new.get(k, 0) != old.get(k, 0)}


def box_changes(old: dict, new: dict) -> list[dict]:
    """Compare compact Box snapshots (name -> [elite, level, potential])."""
    changes = []
    for name, now in new.items():
        before = old.get(name)
        if before is None:
            changes.append({"operator": name, "change": "new", "now": dict(zip(_BOX_FIELDS, now, strict=True))})
            continue
        diff = {k: [b, n] for k, b, n in zip(_BOX_FIELDS, before, now, strict=True) if b != n}
        if diff:
            changes.append({"operator": name, "change": "trained", "fields": diff})
    return changes


def last_change(name: str) -> dict | None:
    """Difference between the two most recent snapshots."""
    pair = snapshots(name, 2)
    if len(pair) < 2:
        return None
    old, new = pair[0], pair[1]
    diff = box_changes(old["data"], new["data"]) if name == "box" else depot_changes(old["data"], new["data"])
    return {"from": old["at"], "to": new["at"], "changes": diff}


def trend(name: str, key: str, limit: int = 20) -> list[dict]:
    """One depot item (or one operator) across snapshots."""
    return [{"at": s["at"], "value": s["data"].get(key)} for s in snapshots(name, limit)]
