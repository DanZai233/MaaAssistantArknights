"""Find full PRTS Plus battle scripts using the installed MaaCore tile index."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

_API = "https://prts.maa.plus/copilot"
_MAX_BYTES = 4 * 1024 * 1024
_RAID_SUFFIX = "#f#"


@dataclass(frozen=True)
class Stage:
    stage_id: str
    code: str
    is_raid: bool
    aliases: frozenset[str]

    def accepts(self, script: dict) -> bool:
        name = script.get("stage_name")
        if not isinstance(name, str) or name.casefold() not in self.aliases:
            return False
        difficulty = script.get("difficulty", 0)
        if type(difficulty) is not int:
            return False
        if self.is_raid:
            # Old scripts sometimes encode difficulty only in the tile ID.
            return difficulty in (2, 3) or (
                difficulty == 0 and name.casefold().endswith(_RAID_SUFFIX)
            )
        return difficulty in (0, 1, 3) and not name.casefold().endswith(_RAID_SUFFIX)


def resolve_stage(stage: str, resource_dir: Path) -> Stage:
    """Resolve exact code, name, level ID or stage ID. '@raid' selects challenge mode."""
    if not isinstance(stage, str) or not stage.strip():
        raise ValueError("Enter a stage code, name or ID")
    term = stage.strip().casefold()
    raid = term.endswith(("@raid", _RAID_SUFFIX))
    term = term.removesuffix("@raid").removesuffix(_RAID_SUFFIX).strip()
    index_path = Path(resource_dir) / "Arknights-Tile-Pos" / "overview.json"
    with index_path.open(encoding="utf-8") as handle:
        index = json.load(handle)
    if not isinstance(index, dict):
        raise ValueError(f"Invalid MaaCore tile index: {index_path}")

    # Names and codes can repeat across different events and maps. Identify the
    # underlying map before accepting any of its public aliases from the API.
    families: dict[str, set[str]] = {}
    rows = {}
    for row in index.values():
        if not isinstance(row, dict) or not isinstance(row.get("stageId"), str):
            continue
        identifier = row["stageId"].casefold()
        base = identifier.removesuffix(_RAID_SUFFIX)
        rows[identifier] = row
        for alias in (row.get("code"), row.get("name"), row.get("levelId"), identifier):
            if isinstance(alias, str) and alias.strip():
                families.setdefault(alias.casefold(), set()).add(base)

    matches = {term} if term in rows else families.get(term, set())
    if not matches:
        raise ValueError(f"Unknown stage {stage!r} in {index_path}")
    if len(matches) != 1:
        choices = ", ".join(sorted(matches))
        raise ValueError(f"Ambiguous stage {stage!r}; choose a stage ID: {choices}")
    base = next(iter(matches))
    target = base + _RAID_SUFFIX if raid else base
    if target not in rows:
        raise ValueError(f"No tile entry for the requested stage difficulty: {stage}")

    aliases = frozenset(alias for alias, ids in families.items() if ids == {base})
    row = rows[target]
    return Stage(row["stageId"], row["code"], raid, aliases)


def _get(path: str, deadline: float) -> dict:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Timed out searching PRTS Plus")
    request = Request(f"{_API}/{path}", headers={"Accept": "application/json"})
    with urlopen(request, timeout=min(8, remaining)) as response:
        body = response.read(_MAX_BYTES + 1)
    if len(body) > _MAX_BYTES:
        raise ValueError("PRTS Plus response exceeded the size limit")
    payload = json.loads(body)
    if not isinstance(payload, dict) or payload.get("status_code") != 200:
        status = payload.get("status_code") if isinstance(payload, dict) else None
        if status == 404:
            raise FileNotFoundError("PRTS Plus record no longer exists")
        raise ValueError(f"PRTS Plus returned status {status}")
    if not isinstance(payload.get("data"), dict):
        raise ValueError("Invalid PRTS Plus data")
    return payload["data"]


def _script(record: dict, stage: Stage) -> dict | None:
    if record.get("available") is False or record.get("type") != "PRTS":
        return None
    content = record.get("content")
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError:
            return None
    if isinstance(content, dict) and stage.accepts(content):
        return content
    return None


def search(stage: str, resource_dir: Path, limit: int = 10) -> list[dict]:
    """Return up to 20 ready-to-parse scripts with PRTS metadata for one stage."""
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit must be an integer from 1 to 20")
    target = resolve_stage(stage, resource_dir)
    deadline = monotonic() + 60
    results = []
    seen = set()
    for page in range(1, 4):
        query = urlencode(
            {
                "page": page,
                "limit": 20,
                "desc": "true",
                "orderBy": "views",
                "levelKeyword": target.stage_id,
            }
        )
        listing = _get(f"query?{query}", deadline)
        records = listing.get("data")
        if not isinstance(records, list):
            raise ValueError("Invalid PRTS Plus listing")
        for summary in records:
            if not isinstance(summary, dict) or _script(summary, target) is None:
                continue
            code = summary.get("id")
            if type(code) is not int or code <= 0 or code in seen:
                continue
            seen.add(code)
            try:
                detail = _get(f"get/{code}", deadline)
            except FileNotFoundError:
                continue
            except HTTPError as error:
                if error.code == 404:
                    continue
                raise
            content = _script(detail, target)
            if detail.get("id") != code or content is None:
                continue
            actions = content.get("actions")
            if not isinstance(actions, list) or not actions:
                continue
            if any(not isinstance(action, dict) for action in actions):
                continue
            metadata = {
                key: detail[key]
                for key in ("rating_level", "rating_ratio", "views", "uploader")
                if key in detail
            }
            results.append(
                {
                    **metadata,
                    "id": code,
                    "stage_id": target.stage_id,
                    "stage_code": target.code,
                    "is_raid": target.is_raid,
                    "content": content,
                }
            )
            if len(results) == limit:
                return results
        if not listing.get("has_next"):
            break
    return results
