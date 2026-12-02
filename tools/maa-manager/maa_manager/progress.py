"""Story progress: which stages still grant Originite Prime for a first three-star clear.

Stage data comes from the official stage_table. A stage is worth pushing when its
``COMPLETE`` (three-star) reward contains Originite Prime (item 4002) and MaaCore can
navigate to it. Progress is what the player declares plus every three-star clear this
tool observes; unlock conditions decide which pending stage can be attempted next.
"""

from __future__ import annotations

import json
import re
import time

from . import gamedata

ORIGINITE = "4002"
_ID = re.compile(r"^(main|sub|tough|hard)_(\d+)-(\d+(?:-\d+)?)(#f#|#s)?$")
KIND_LABEL = {"main": "主线", "raid": "突袭", "sub": "支线", "tough": "磨难/险地", "hard": "磨难/险地"}


def _path():
    return gamedata.state_dir() / "progress.json"


def load() -> dict:
    path = _path()
    data = json.loads(path.read_bytes()) if path.is_file() else {}
    data.setdefault("cleared", {})
    data.setdefault("declared", {})
    return data


def _store(data):
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _kind(stage_id: str, stage: dict) -> str | None:
    match = _ID.match(stage_id)
    if not match:
        return None
    family = match.group(1)
    if family == "main":
        # #f# is 突袭 (chapters 0-9); #s is 险地, the hard mode of chapter 15 onwards.
        return {"#f#": "raid", "#s": "hard"}.get(match.group(4), "main")
    if family == "hard" and stage["code"].startswith("H"):
        return "main"  # H5-1 style story stages share the normal map
    return family


def nav_name(stage: dict, kind: str) -> str:
    """Name for MaaCore Fight navigation: hard-mode maps need the -HARD suffix."""
    return f"{stage['code']}-HARD" if kind in ("tough", "hard") else stage["code"]


def universe() -> dict[str, dict]:
    """Every navigable stage whose first three-star clear grants Originite Prime."""
    result = {}
    for stage_id, stage in gamedata.table("stage_table")["stages"].items():
        kind = _kind(stage_id, stage)
        if kind is None or stage.get("isStoryOnly"):
            continue
        rewards = (stage.get("stageDropInfo") or {}).get("displayDetailRewards") or []
        if not any(r.get("id") == ORIGINITE and r.get("dropType") == "COMPLETE" for r in rewards):
            continue
        match = _ID.match(stage_id)
        result[stage_id] = {
            "stage_id": stage_id, "code": stage["code"], "kind": kind, "nav": nav_name(stage, kind),
            "sanity": stage.get("apCost"), "name": stage.get("name"),
            "order": (int(match.group(2)), {"main": 0, "sub": 1, "raid": 2}.get(kind, 3),
                      tuple(int(n) for n in match.group(3).split("-"))),
            "requires": [(c["stageId"], c.get("completeState", "PASS"))
                         for c in stage.get("unlockCondition") or []],
        }
    return result


def _known(data, stages) -> set[str]:
    """Stages known to have three stars: observed clears and declared ranges."""
    known = set(data["cleared"])
    for kind, upto in data["declared"].items():
        limit = stages.get(upto)
        if not limit:
            continue
        known.update(sid for sid, s in stages.items()
                     if s["kind"] == kind and s["order"] <= limit["order"])
    return known


def _unlocked(stage, known, stages) -> bool:
    # Prerequisites outside this list (tutorials, story-only nodes) are assumed done.
    return all(required not in stages or required in known for required, _ in stage["requires"])


def pending(limit: int = 20, kinds: tuple[str, ...] = ("main", "raid", "sub")) -> dict:
    """Stages still granting Originite Prime, in story order, with the ones playable now first."""
    stages = universe()
    data = load()
    known = _known(data, stages)
    todo = sorted((s for sid, s in stages.items() if sid not in known and s["kind"] in kinds),
                  key=lambda s: s["order"])
    rows = [{k: s[k] for k in ("stage_id", "code", "kind", "name", "sanity")}
            | {"kind_label": KIND_LABEL[s["kind"]], "unlocked": _unlocked(s, known, stages)} for s in todo]
    rows.sort(key=lambda r: not r["unlocked"])
    totals = {}
    for s in todo:
        totals[KIND_LABEL[s["kind"]]] = totals.get(KIND_LABEL[s["kind"]], 0) + 1
    return {"originite_available": len(todo), "by_kind": totals, "declared": data["declared"],
            "observed_clears": len(data["cleared"]), "next": rows[:limit],
            "note": "每关首次三星奖励源石；未声明进度时，已三星的关卡也会出现在列表中"}


def declare(upto: dict[str, str]) -> dict:
    """Record 'three stars up to X' per kind (main / raid / sub / tough / hard)."""
    stages = universe()
    by_code = {}
    for sid, s in stages.items():
        by_code.setdefault((s["kind"], s["code"].casefold()), sid)
    data = load()
    for kind, stage in upto.items():
        if kind not in ("main", "raid", "sub", "tough", "hard"):
            raise ValueError(f"unknown kind {kind}")
        if not stage:
            data["declared"].pop(kind, None)
            continue
        sid = stage if stage in stages else by_code.get((kind, stage.casefold()))
        if not sid or stages[sid]["kind"] != kind:
            raise ValueError(f"找不到 {KIND_LABEL[kind]} 关卡 {stage}")
        data["declared"][kind] = sid
    _store(data)
    return pending(10)


def record(stage_id: str, outcome: str) -> None:
    data = load()
    if outcome == "three_stars":
        data["cleared"][stage_id] = time.strftime("%Y-%m-%d %H:%M")
        _store(data)


def next_stage(skip: set[str] = frozenset(), kinds=("main", "raid", "sub")) -> dict | None:
    stages = universe()
    known = _known(load(), stages)
    for stage in sorted(stages.values(), key=lambda s: s["order"]):
        if (stage["stage_id"] not in known and stage["stage_id"] not in skip and stage["kind"] in kinds
                and _unlocked(stage, known, stages)):
            return stage
    return None
