"""Orchestration shared by the CLI and the stdio MCP server."""
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from filelock import FileLock

from . import copilots, cultivation, gamedata, native, planner, selector
from .gamedata import ROLE

FARM_BATCH = 5
CATALYST = "32001"  # 芯片助剂, bought with purchase certificates


def _cache(name):
    return gamedata.state_dir() / f"{name}.json"


def _save(name, data):
    path = _cache(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _local_json(env, default, cache=None):
    path = os.environ.get(env)
    if path:
        return json.loads(Path(path).expanduser().read_bytes())
    if cache and _cache(cache).is_file():
        return json.loads(_cache(cache).read_bytes())
    return default


def scan_box():
    records = native.run_task("OperBox", {})["data"]
    result = {}
    for record in records:
        name = record["name"]
        # Alternate forms share one name; keep the better trained record.
        rank = (record.get("elite", 0), record.get("level", 0))
        if name in result and (result[name].get("elite", 0), result[name].get("level", 0)) >= rank:
            continue
        result[name] = record.copy()
    _save("box", result)
    return result


def scan_depot():
    depot = native.run_task("Depot", {})["data"]
    _save("depot", depot)
    return depot


def _roster(box, live=False):
    file = _local_json("MAA_BOX_FILE", {}, "box")
    if live or (box is None and not file):
        saved = file
        roster = scan_box()
        # OperBox lacks skills and modules; restore them only for the same operator ID.
        for name, record in roster.items():
            old = saved.get(name, {})
            if old.get("id") and old["id"] != record.get("id"):
                continue
            record.update({k: old[k] for k in ("skills", "skill_level", "modules") if k in old})
    else:
        roster = {k: v.copy() for k, v in (file if box is None else box).items()}
    chars = json.loads((gamedata.resource_dir() / "battle_data.json").read_bytes())["chars"]
    for record in roster.values():
        res = chars.get(record.get("id"), {})
        if role := ROLE.get(res.get("profession")):
            record.setdefault("role", role)
    return roster


def _depot(depot):
    if depot is not None:
        return depot
    return _local_json("MAA_DEPOT_FILE", None, "depot") or scan_depot()


def _public(candidate):
    return {k: v for k, v in candidate.items() if k not in ("content", "script")}


TIERS = ("ready", "support", "trainable", "needs_manual_level", "blocked")


def _tokens():
    chars = json.loads((gamedata.resource_dir() / "battle_data.json").read_bytes())["chars"]
    return frozenset(v["name"] for k, v in chars.items() if k.startswith("token_") and v.get("name"))


def _evaluate(records, box, infer, support=False):
    rules = _local_json("MAA_SUBSTITUTIONS_FILE", [])
    tokens = _tokens()
    result, errors = [], []
    chars = skills = None
    if infer:
        from .alternatives import automatic_rules

        chars = gamedata.table("character_table")
        skills = gamedata.table("skill_table")
    for record in records:
        try:
            content = record["content"]
            extra = automatic_rules(content, box, gamedata.resource_dir(), chars, skills) if infer else []
            plan = planner.plan_candidate(content, box, rules + extra, tokens)
            applied = [(a["original"], a["name"]) for a in plan["assignments"] if a["source"] == "substitution"]
            proposed = [r for r in extra if (r["source"], r["replacement"]["name"]) in applied]
            result.append({**record, **plan, "inferred": proposed, "action_count": len(content["actions"]),
                           "views": record.get("views", 0), "rating_ratio": record.get("rating_ratio")})
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            errors.append({"id": record["id"], "reason": str(exc)})
    for candidate in result:
        candidate["tier"] = TIERS[_tier(candidate, support)]
    result.sort(key=lambda c: (_tier(c, support), len(c["inferred"]), len(c["gaps"]),
                               sum(a["source"] == "substitution" for a in c["assignments"]),
                               -(c["rating_ratio"] or 0), c["action_count"]))
    return result, errors


def _tier(candidate, support=False):
    """Index into TIERS: ready, one borrowable absentee, trainable, manual levelling, blocked."""
    if candidate["status"] == "ready":
        return 0
    gaps = candidate["gaps"]
    if support and len(gaps) == 1 and gaps[0]["kind"] == "missing":
        return 1
    if gaps and all(g["field"] in {"elite", "level", "skill_level"}
                    and (g["kind"] == "training" or (g["kind"] == "unknown" and g["field"] == "skill_level"))
                    for g in gaps):
        return 2 if all(g["field"] != "level" for g in gaps) else 3
    return 4


def _choose(candidates, model, support=False):
    tier = _tier(candidates[0], support)
    return selector.select([c for c in candidates if _tier(c, support) == tier], model)


def search(stage, limit=10):
    records = copilots.search(stage, gamedata.resource_dir(), limit)
    return [{k: v for k, v in r.items() if k != "content"} | {
        "title": (r["content"].get("doc") or {}).get("title"),
        "opers": [o.get("name") for o in r["content"].get("opers", [])],
        "groups": [g.get("name") for g in r["content"].get("groups", [])],
    } for r in records]


def plan_stage(stage, box=None, limit=10, use_model=False, allow_inferred=False, allow_support=False):
    records = copilots.search(stage, gamedata.resource_dir(), limit)
    if not records:
        return {"stage": stage, "selected": None, "candidates": [], "reason": "no matching published scripts"}
    ranked, errors = _evaluate(records, _roster(box), allow_inferred, allow_support)
    selected, selection = _choose(ranked, use_model, allow_support) if ranked else (None, None)
    return {"stage": stage, "selected": selected["id"] if selected else None, "selection": selection,
            "candidates": [_public(c) for c in ranked], "invalid": errors}


def cultivation_plan(name, goal, box=None, depot=None):
    box = _roster(box)
    if name not in box:
        raise ValueError(f"Operator is absent from the box: {name}")
    info = cultivation.costs(name, box[name], goal, gamedata.table("character_table"),
                             gamedata.table("gamedata_const"))
    stages = json.loads((gamedata.resource_dir() / "stages.json").read_bytes())
    shopping = cultivation.shopping_list(info["costs"], _depot(depot), stages,
                                         gamedata.table("item_table")["items"], gamedata.table("building_data"))
    for entry in shopping["farm"]:
        _route(entry)
    return {**info, **shopping}


def _route(entry):
    """Replace the static route by the most sanity efficient stage that is open today."""
    from . import intel

    try:
        if entry["item"] not in ("EXP", "4001"):
            options = intel.farm_options(entry["item"], 3)
            if options:
                entry["stage"] = options[0]["stage"]
                entry.update(intel.expected(options[0], entry["short"]))
                entry["alternatives"] = [o["stage"] for o in options[1:]]
        found = intel.find_stage(entry["stage"])
        entry["open_now"] = intel.stage_open(found) if found else None
        if days := intel.open_days(entry["stage"]):
            entry["open_days"] = days
    except Exception as exc:  # noqa: BLE001 - live data only refines the static route
        entry["route_note"] = f"live drop data unavailable: {exc}"


def _target(candidate):
    name = candidate["gaps"][0]["operator"]
    goal = {}
    for gap in candidate["gaps"]:
        if gap["operator"] == name:
            goal[gap["field"]] = gap["required"]
            if "skill" in gap:
                goal["skill"] = gap["skill"]
            if "target_elite" in gap:
                goal["elite"] = max(goal.get("elite", 0), gap["target_elite"])
    return name, goal


def _battle(candidate, support=False):
    with TemporaryDirectory() as folder:
        path = Path(folder) / "copilot.json"
        path.write_text(json.dumps(candidate["script"], ensure_ascii=False), encoding="utf-8")
        entry = {"filename": str(path), "nav_name_override": candidate["stage_code"],
                 "is_raid": candidate["is_raid"]}
        params = {"copilot_list": [entry], "formation": True}
        if support:
            # Borrow a friend's unit only when exactly one listed operator is missing.
            params["support_unit_usage"] = 1
        return native.run_task("Copilot", params)


def _with_support(record, candidate, box, infer):
    """Rewrite the script as if the single absentee were owned, so MaaCore can borrow it."""
    missing = candidate["gaps"][0]["operator"]
    chars = json.loads((gamedata.resource_dir() / "battle_data.json").read_bytes())["chars"]
    identifier = next((k for k, v in chars.items() if k.startswith("char_") and v.get("name") == missing), None)
    borrowed = {"id": identifier, "elite": 2, "level": 90, "skill_level": 7, "potential": 6,
                "skills": {"1": 10, "2": 10, "3": 10}, "modules": {str(i): 3 for i in range(1, 6)},
                "role": ROLE.get(chars.get(identifier, {}).get("profession"))}
    ranked, _ = _evaluate([record], {**box, missing: borrowed}, infer)
    return ranked[0] if ranked and ranked[0]["status"] == "ready" else None


_TRAINING_STATUS = {
    "TrainingRoomBusy": "training_room_busy",
    "PrerequisiteTraining": "mastery_in_progress",
    "ResourceInsufficient": "short_materials",
    "PrerequisiteNotMet": "prerequisite_not_met",
    "OperatorNotFound": "operator_not_found",
    "ChipNotCraftable": "short_materials",
    "FormulaLocked": "short_materials",
}


def _training_status(outcome):
    if outcome["status"] != "completed":
        return outcome["status"]
    for detail in outcome.get("data", {}).get("details", []):
        if detail.get("result") != "Success":
            return _TRAINING_STATUS.get(detail.get("result_detail"), "training_failed")
    return "completed"


def _train(name, goal, box, farm_budget, history, allow_catalyst=False):
    previous = None
    used = 0
    while True:
        plan = cultivation_plan(name, goal, box, scan_depot())
        if plan["needs_catalyst"] and not allow_catalyst:
            return {"status": "needs_consent", "plan": plan,
                    "reason": "Elite 2 for 5/6-star operators may buy chip catalysts with purchase "
                              "certificates; pass allow_catalyst=true to accept"}, used
        # MaaCore buys chip catalysts itself once the player has consented.
        blocking = {k: v for k, v in plan["unavailable"].items() if k != CATALYST or not plan["needs_catalyst"]}
        if blocking:
            return {"status": "unavailable_material", "plan": plan}, used
        # Unknown skill ranks produce upper bounds. Let the native task observe actual
        # progress first; never farm an estimate which assumes a rank of one.
        if plan["farm"] and not plan["estimate_notes"]:
            target = next((f for f in plan["farm"] if f.get("open_now") is not False), None)
            if target is None:
                return {"status": "stages_closed_today", "plan": plan}, used
            if used >= farm_budget:
                return {"status": "farm_budget_exhausted", "plan": plan}, used
            signature = (target["item"], target["short"])
            if previous and previous[0] == signature[0] and signature[1] >= previous[1]:
                return {"status": "no_observed_drop", "plan": plan}, used
            previous = signature
            times = min(FARM_BATCH, farm_budget - used)
            outcome = native.run_task("Fight", {"stage": target["stage"], "times": times})
            runs = outcome["data"].get("times", 0)
            used += runs
            history.append({"operation": "farm", "stage": target["stage"], "item": target["name"],
                            "runs": runs, "status": outcome["status"]})
            if outcome["status"] != "completed":
                return {"status": "farm_failed", "result": outcome}, used
            if runs == 0:
                return {"status": "out_of_sanity", "plan": plan}, used
            continue
        if plan["native_plan"] is None:
            return {"status": "manual" if plan["manual"] else "already_satisfied", "plan": plan}, used
        outcome = native.run_task("OperProgress", {"plans": [plan["native_plan"]]})
        status = _training_status(outcome)
        history.append({"operation": "train", "operator": name, "plan": plan["native_plan"],
                        "status": status, "details": outcome["data"].get("details", [])})
        return {"status": status, "result": outcome, "plan": plan}, used


def cultivate(name, goal, farm_runs, allow_catalyst=False):
    history = []
    step, used = _train(name, goal, _roster(None, live=True), farm_runs, history, allow_catalyst)
    return {**step, "farm_runs": used, "history": history}


def _observed(step, name, proof):
    """Only explicit native evidence can supplement fields missing from OperBox."""
    for detail in step.get("result", {}).get("data", {}).get("details", []):
        if detail.get("name") != name or detail.get("result") != "Success":
            continue
        if "skill_level" in detail:
            proof.setdefault(name, {})["skill_level"] = detail["skill_level"]
        if detail.get("result_detail") == "AlreadySatisfied" and "skill_mastery" in detail:
            skills = proof.setdefault(name, {}).setdefault("skills", {})
            for index, mastery in enumerate(detail["skill_mastery"], 1):
                if mastery:
                    skills[str(index)] = 7 + mastery


def run_stage(stage, limit, use_model, allow_inferred, train, farm_runs, allow_catalyst=False,
              allow_support=False):
    records = copilots.search(stage, gamedata.resource_dir(), limit)
    if not records:
        return {"status": "no_script", "stage": stage}
    box = _roster(None, live=True)
    ranked, errors = _evaluate(records, box, allow_inferred, allow_support)
    if not ranked:
        return {"status": "no_valid_script", "invalid": errors}
    chosen, selection = _choose(ranked, use_model, allow_support)
    record = next(r for r in records if r["id"] == chosen["id"])
    history = []
    seen = set()
    proof = {}
    result = {"stage": stage, "id": chosen["id"], "selection": selection,
              "inferred": chosen["inferred"], "history": history}
    while True:
        if chosen["status"] == "ready":
            battle = _battle(chosen)
            return {**result, "status": battle["status"], "battle": battle, "team": chosen["assignments"]}
        if _tier(chosen, allow_support) == 1:
            borrowed = _with_support(record, chosen, box, allow_inferred)
            if borrowed is not None:
                battle = _battle(borrowed, support=True)
                return {**result, "status": battle["status"], "battle": battle,
                        "support": chosen["gaps"][0]["operator"], "team": borrowed["assignments"]}
        if not train or _tier(chosen) > 3:
            return {**result, "status": chosen["status"], "gaps": chosen["gaps"]}
        name, goal = _target(chosen)
        fingerprint = (name, json.dumps(goal, sort_keys=True))
        if fingerprint in seen:
            return {**result, "status": "no_observed_training_progress", "gaps": chosen["gaps"]}
        seen.add(fingerprint)
        step, used = _train(name, goal, box, farm_runs, history, allow_catalyst)
        farm_runs -= used
        if step["status"] not in ("completed", "already_satisfied"):
            return {**result, **{k: v for k, v in step.items() if k != "result"}, "gaps": chosen["gaps"]}
        _observed(step, name, proof)
        box = _roster(None, live=True)
        for operator, observed in proof.items():
            if operator in box:
                if "skill_level" in observed:
                    box[operator]["skill_level"] = observed["skill_level"]
                    box[operator]["skills"] = {k: max(v, observed["skill_level"])
                                               for k, v in box[operator].get("skills", {}).items()}
                box[operator].setdefault("skills", {}).update(observed.get("skills", {}))
        ranked, errors = _evaluate([record], box, allow_inferred)
        if not ranked:
            return {**result, "status": "invalid_after_scan", "invalid": errors}
        chosen = ranked[0]


def locked(fn, *args, **kwargs):
    directory = gamedata.state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(directory / "device.lock", timeout=0):
        return fn(*args, **kwargs)


def once(request_id, action, arguments, fn):
    """A repeated command cannot spend sanity twice, including after a transport timeout."""
    if not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", request_id):
        raise ValueError("request_id must be 1..80 letters, digits, hyphens or underscores")
    budget = arguments["farm_runs"]
    if type(budget) is not int or not 0 <= budget <= 100:
        raise ValueError("farm_runs must be an integer from 0 to 100")

    def execute():
        folder = gamedata.state_dir() / "runs"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{request_id}.json"
        payload = {"action": action, "arguments": arguments}
        if path.exists():
            stored = json.loads(path.read_bytes())
            if stored["request"] != payload:
                raise ValueError("request_id already belongs to a different request")
            return stored["result"]

        def write(result):
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"request": payload, "result": result}, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(path)

        write({"status": "interrupted_or_in_progress", "request_id": request_id})
        try:
            result = fn(**arguments)
        except Exception as exc:
            write({"status": "failed", "reason": str(exc), "request_id": request_id})
            raise
        write(result)
        return result

    return locked(execute)
