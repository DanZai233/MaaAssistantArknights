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
_ID = re.compile(r"^(main|sub|tough|hard|st)_(\d+)-(\d+(?:-\d+)?)(#f#|#s)?$")
KIND_LABEL = {"main": "主线", "raid": "突袭", "sub": "支线", "tough": "磨难/险地", "hard": "磨难/险地",
              "story": "剧情"}


def _path():
    return gamedata.state_dir() / "progress.json"


def load() -> dict:
    path = _path()
    data = json.loads(path.read_bytes()) if path.is_file() else {}
    data.setdefault("cleared", {})
    data.setdefault("passed", {})
    data.setdefault("failed", {})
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
    if family == "st":
        return "story" if stage.get("isStoryOnly") else None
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
    """Every navigable stage whose first three-star clear grants Originite Prime, plus the story
    stages (ST) that grant it or gate one of those stages."""
    stages = gamedata.table("stage_table")["stages"]
    result = {}
    gates = set()
    for stage_id, stage in stages.items():
        kind = _kind(stage_id, stage)
        if kind is None or (stage.get("isStoryOnly") and kind != "story"):
            continue
        rewards = (stage.get("stageDropInfo") or {}).get("displayDetailRewards") or []
        if not any(r.get("id") == ORIGINITE and r.get("dropType") == "COMPLETE" for r in rewards):
            if kind == "story":
                continue
            continue
        gates.update(c["stageId"] for c in stage.get("unlockCondition") or [] if c["stageId"].startswith("st_"))
        match = _ID.match(stage_id)
        result[stage_id] = {
            "stage_id": stage_id, "code": stage["code"], "kind": kind, "nav": nav_name(stage, kind),
            "sanity": stage.get("apCost"), "name": stage.get("name"),
            "order": (int(match.group(2)), {"main": 0, "sub": 1, "raid": 2}.get(kind, 3),
                      tuple(int(n) for n in match.group(3).split("-"))),
            "requires": [(c["stageId"], c.get("completeState", "PASS"))
                         for c in stage.get("unlockCondition") or []],
            "originite": True,
        }
    for stage_id in gates - set(result):
        stage = stages.get(stage_id)
        match = _ID.match(stage_id)
        if stage and match and _kind(stage_id, stage) == "story":
            result[stage_id] = {
                "stage_id": stage_id, "code": stage["code"], "kind": "story", "nav": stage["code"], "sanity": 0,
                "name": stage.get("name"), "order": (int(match.group(2)), 0, (int(match.group(3)),)),
                "requires": [(c["stageId"], c.get("completeState", "PASS"))
                             for c in stage.get("unlockCondition") or []],
                "originite": False,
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
    # Story stages of earlier chapters were read on the way to the current one.
    reached = _reached_chapter(known, stages)
    known.update(sid for sid, s in stages.items() if s["kind"] == "story" and s["order"][0] < reached)
    # A story stage that a cleared stage depends on must already have been read.
    frontier = list(known)
    while frontier:
        stage = stages.get(frontier.pop())
        for required, _ in (stage or {}).get("requires", []):
            if required in stages and stages[required]["kind"] == "story" and required not in known:
                known.add(required)
                frontier.append(required)
    return known


def _reached_chapter(known, stages) -> int:
    chapters = [stages[sid]["order"][0] for sid in known if sid in stages and stages[sid]["kind"] == "main"]
    return max(chapters, default=0)


def _chapter_open(stage, known, stages) -> bool:
    """Chapter openers have no unlock condition in the data; the next chapter opens only
    after every main stage of the furthest reached chapter is cleared."""
    reached = _reached_chapter(known, stages)
    chapter = stage["order"][0]
    if chapter <= reached:
        return True
    if chapter > reached + 1:
        return False
    return all(sid in known for sid, s in stages.items() if s["kind"] == "main" and s["order"][0] == reached)


def _unlocked(stage, known, stages, passed=frozenset()) -> bool:
    """PASS prerequisites only need a clear; COMPLETE ones need three stars. Prerequisites
    outside this list (tutorials) are assumed done."""
    return _chapter_open(stage, known, stages) and all(
        required not in stages or required in known or (state != "COMPLETE" and required in passed)
        for required, state in stage["requires"])


def pending(limit: int = 20, kinds: tuple[str, ...] = ("main", "raid", "sub", "story")) -> dict:
    """Stages still granting Originite Prime, in story order, with the ones playable now first."""
    stages = universe()
    data = load()
    known = _known(data, stages)
    passed = set(data["passed"])
    todo = sorted((s for sid, s in stages.items() if sid not in known and s["kind"] in kinds),
                  key=lambda s: s["order"])
    rows = [{k: s[k] for k in ("stage_id", "code", "kind", "name", "sanity")}
            | {"kind_label": KIND_LABEL[s["kind"]], "unlocked": _unlocked(s, known, stages, passed)}
            for s in todo]
    rows.sort(key=lambda r: not r["unlocked"])
    totals = {}
    for s in todo:
        totals[KIND_LABEL[s["kind"]]] = totals.get(KIND_LABEL[s["kind"]], 0) + 1
    return {"originite_available": sum(1 for s in todo if s.get("originite", True)), "by_kind": totals,
            "declared": data["declared"],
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
    """three_stars marks the stage done; a clear below three stars still unlocks PASS gates."""
    data = load()
    if outcome == "three_stars":
        data["cleared"][stage_id] = time.strftime("%Y-%m-%d %H:%M")
        _store(data)
    elif outcome == "not_three_stars":
        data["passed"][stage_id] = time.strftime("%Y-%m-%d %H:%M")
        _store(data)


RETRY_AFTER_HOURS = 12


def note_failure(stage_id: str) -> None:
    """Remember that every playable script failed, so the next runs try other stages first."""
    data = load()
    data["failed"][stage_id] = time.time()
    _store(data)


def recently_failed() -> set[str]:
    cutoff = time.time() - RETRY_AFTER_HOURS * 3600
    return {sid for sid, at in load()["failed"].items() if at >= cutoff}


def next_stage(skip: set[str] = frozenset(), kinds=("main", "raid", "sub", "story"),
               retry_failed: bool = False) -> dict | None:
    stages = universe()
    skip = set(skip) | (set() if retry_failed else recently_failed())
    data = load()
    known = _known(data, stages)
    passed = set(data["passed"])
    # Every normal stage first, then the hard modes (磨难 / 险地), each in story order.
    for stage in sorted(stages.values(), key=lambda s: (s["kind"] in ("tough", "hard"), s["order"])):
        if (stage["stage_id"] not in known and stage["stage_id"] not in skip and stage["kind"] in kinds
                and _unlocked(stage, known, stages, passed)):
            return stage
    return None
