"""Orchestration shared by the CLI and the stdio MCP server."""
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from filelock import FileLock

from . import copilots, cultivation, gamedata, native, planner, progress, selector
from .gamedata import ROLE

FARM_BATCH = 5
CATALYST = "32001"  # 芯片助剂, bought with purchase certificates
SANITY_CHOICE = ("理智不足，已停止，未使用源石（任何情况下都不会用源石恢复理智）。请询问玩家：使用理智药"
                 "（需指定瓶数，通过 sanity_potions 传入）还是等待理智自然恢复（每 6 分钟 1 点）。")


def _cache(name):
    return gamedata.state_dir() / f"{name}.json"


def _save(name, data, history=True):
    from . import records

    records.save(name, data, history)


def _local_json(env, default, cache=None):
    path = os.environ.get(env)
    if path:
        return json.loads(Path(path).expanduser().read_bytes())
    if cache and _cache(cache).is_file():
        return json.loads(_cache(cache).read_bytes())
    return default


def scan_box():
    """Read the operator box. OperBox only recognises the box page, so a scan taken while the
    game is elsewhere returns a handful of operators; such a scan must not replace the roster."""
    saved = _local_json("MAA_BOX_FILE", {}, "box")
    result = _scan_box_once()
    if len(saved) >= 20 and len(result) < len(saved) * 0.6:
        # OperBox reads whatever list the game shows; a stale filter or a non-box screen
        # returns a handful of operators. Return home and let MAA navigate on its own.
        native._session.back_to_home()
        retry = _scan_box_once()
        if len(retry) > len(result):
            result = retry
    if len(saved) >= 20 and len(result) < len(saved) * 0.6:
        return saved
    _save("box", result)
    return result


def _scan_box_once():
    result = {}
    for record in native.run_task("OperBox", {})["data"]:
        name = record["name"]
        # Alternate forms share one name; keep the better trained record.
        rank = (record.get("elite", 0), record.get("level", 0))
        if name in result and (result[name].get("elite", 0), result[name].get("level", 0)) >= rank:
            continue
        result[name] = record.copy()
    return result


def scan_depot():
    depot = native.run_task("Depot", {})["data"]
    _save("depot", depot)
    return depot


def _roster(box, live=False):
    file = _local_json("MAA_BOX_FILE", {}, "box")
    # Older snapshots keep [elite, level, potential] instead of full records.
    file = {name: record if isinstance(record, dict) else
            dict(zip(("elite", "level", "potential"), record, strict=False)) for name, record in file.items()}
    if live or (box is None and not file):
        saved = file
        roster = scan_box()
        if len(roster) < len(saved) * 0.6 and len(saved) >= 20:
            roster = {**saved, **roster}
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
    """Names a script may deploy without a squad slot: summons and units the stage provides
    (unobtainable characters such as the Elite Operators in chapter finales)."""
    chars = json.loads((gamedata.resource_dir() / "battle_data.json").read_bytes())["chars"]
    table = gamedata.table("character_table")
    names = set()
    for identifier, entry in chars.items():
        provided = identifier.startswith(("token_", "trap_")) or table.get(identifier, {}).get("isNotObtainable")
        if provided and entry.get("name"):
            names.add(entry["name"])
    return frozenset(names)


def _units():
    chars = json.loads((gamedata.resource_dir() / "battle_data.json").read_bytes())["chars"]
    return frozenset(v["name"] for v in chars.values() if v.get("name"))


def _evaluate(records, box, infer, support=False, assume=False):
    rules = _local_json("MAA_SUBSTITUTIONS_FILE", [])
    tokens, units = _tokens(), _units()
    result, errors = [], []
    chars = skills = None
    if infer:
        from .alternatives import automatic_rules

        chars = gamedata.table("character_table")
        skills = gamedata.table("skill_table")
    for record in records:
        try:
            content = record["content"]
            extra = automatic_rules(content, box, gamedata.resource_dir(), chars, skills, assume) if infer else []
            plan = planner.plan_candidate(content, box, rules + extra, tokens, assume, units)
            if extra:
                # Substitutes must not displace a better plan, e.g. borrowing the exact operator.
                plain = planner.plan_candidate(content, box, rules, tokens, assume, units)
                if _tier(plain, support) < _tier(plan, support):
                    plan, extra = plain, []
            applied = [(a["original"], a["name"]) for a in plan["assignments"] if a["source"] == "substitution"]
            proposed = [r for r in extra if (r["source"], r["replacement"]["name"]) in applied]
            result.append({**record, **plan, "inferred": proposed, "action_count": len(content["actions"]),
                           "views": record.get("views", 0), "rating_ratio": record.get("rating_ratio")})
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            errors.append({"id": record["id"], "reason": str(exc)})
    for candidate in result:
        candidate["tier"] = TIERS[_tier(candidate, support)]
    result.sort(key=lambda c: (_rank(c, support), len(c["inferred"]), len(c["gaps"]),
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


def _rank(candidate, support=False):
    """Like _tier, but a script that only works through inferred substitutes ranks after one
    that borrows the exact missing operator: a friend's original unit is the safer bet."""
    tier = _tier(candidate, support)
    if tier == 0 and candidate.get("inferred"):
        return 1.5
    return tier


def _choose(candidates, model, support=False):
    rank = _rank(candidates[0], support)
    return selector.select([c for c in candidates if _rank(c, support) == rank], model)


def search(stage, limit=10):
    records = copilots.search(stage, gamedata.resource_dir(), limit)
    return [{k: v for k, v in r.items() if k != "content"} | {
        "title": (r["content"].get("doc") or {}).get("title"),
        "opers": [o.get("name") for o in r["content"].get("opers", [])],
        "groups": [g.get("name") for g in r["content"].get("groups", [])],
    } for r in records]


def plan_stage(stage, box=None, limit=10, use_model=False, allow_inferred=False, allow_support=False,
               assume_skills=True):
    records = copilots.search(stage, gamedata.resource_dir(), limit)
    if not records:
        return {"stage": stage, "selected": None, "candidates": [], "reason": "no matching published scripts"}
    ranked, errors = _evaluate(records, _roster(box), allow_inferred, allow_support, assume_skills)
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


def _nav(candidate):
    """Fight navigation name: hard-mode maps (磨难 / 险地) need the -HARD suffix."""
    raw, code = candidate["stage_id"], candidate["stage_code"]
    stage_id = raw.removesuffix("#f#")
    if (raw.endswith("#s") or stage_id.startswith("tough_")
            or (stage_id.startswith("hard_") and not code.startswith("H"))):
        return f"{code}-HARD"
    return code


def _battle(candidate, support=False, preopened=False, potions=0):
    """Open the stage (unless already open), then let Copilot form the team and play."""
    if not preopened:
        opened = native.open_stage(_nav(candidate))
        if opened["status"] != "opened":
            return {"status": "navigation_failed", "data": {"outcome": "not_started"},
                    "errors": opened["errors"]}
        if not opened.get("pending_reward"):
            # No "三星获得" tag: the first three-star reward was already collected.
            return {"status": "completed", "data": {"outcome": "already_three_stars"}, "errors": []}
    with TemporaryDirectory() as folder:
        path = Path(folder) / "copilot.json"
        path.write_text(json.dumps(candidate["script"], ensure_ascii=False), encoding="utf-8")
        entry = {"filename": str(path), "nav_name_override": candidate["stage_code"],
                 "is_raid": candidate["is_raid"]}
        # Potions only when the player chose them for this run; Originite is never used.
        params = {"copilot_list": [entry], "formation": True, "use_sanity_potion": potions > 0}
        if support:
            # Borrow a friend's unit only when exactly one listed operator is missing.
            params["support_unit_usage"] = 1
        return native.run_task("Copilot", params)


def _fight(candidate, record, box, infer, support, preopened=False, assume=False, potions=0):
    """Battle with a ready script, or borrow the single absentee. None when not playable."""
    if candidate["status"] == "ready":
        return _battle(candidate, preopened=preopened, potions=potions), None, candidate
    if _tier(candidate, support) == 1:
        borrowed = _with_support(record, candidate, box, infer, assume)
        if borrowed is not None:
            return _battle(borrowed, True, preopened, potions), candidate["gaps"][0]["operator"], borrowed
    return None, None, candidate


def _with_support(record, candidate, box, infer, assume=False):
    """Rewrite the script as if the single absentee were owned, so MaaCore can borrow it."""
    missing = candidate["gaps"][0]["operator"]
    chars = json.loads((gamedata.resource_dir() / "battle_data.json").read_bytes())["chars"]
    identifier = next((k for k, v in chars.items() if k.startswith("char_") and v.get("name") == missing), None)
    borrowed = {"id": identifier, "elite": 2, "level": 90, "skill_level": 7, "potential": 6,
                "skills": {"1": 10, "2": 10, "3": 10}, "modules": {str(i): 3 for i in range(1, 6)},
                "role": ROLE.get(chars.get(identifier, {}).get("profession"))}
    ranked, _ = _evaluate([record], {**box, missing: borrowed}, infer, assume=assume)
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


def training_facts(details):
    """Lower bounds proven by OperProgress. Reported values are the plan targets, so only a
    successful step proves them; a started mastery (PrerequisiteTraining) proves nothing yet."""
    facts = {}
    for detail in details:
        name = detail.get("name")
        if not name or detail.get("result") != "Success":
            continue
        fact = facts.setdefault(name, {})
        if "elite" in detail:
            fact["elite"] = max(fact.get("elite", 0), detail["elite"])
        if "skill_level" in detail:
            fact["skill_level"] = max(fact.get("skill_level", 1), detail["skill_level"])
        if "skill_mastery" in detail and detail.get("result_detail") in ("Completed", "AlreadySatisfied"):
            for index, mastery in enumerate(detail["skill_mastery"], 1):
                if mastery:
                    fact.setdefault("skills", {})[str(index)] = 7 + mastery
    return facts


def _apply(record, fact):
    if fact.get("elite", 0) > (record.get("elite") or 0):
        record["elite"], record["level"] = fact["elite"], 1  # promotion resets the level
    if "skill_level" in fact:
        record["skill_level"] = max(record.get("skill_level") or 1, fact["skill_level"])
        record["skills"] = {k: max(v, fact["skill_level"]) for k, v in record.get("skills", {}).items()}
    for index, rank in fact.get("skills", {}).items():
        record.setdefault("skills", {})[index] = max(record.get("skills", {}).get(index, 0), rank)


def _persist_training(outcome):
    """Write proven training into the cached Box so later plans start from the truth."""
    facts = training_facts(outcome.get("data", {}).get("details", []))
    if not facts or not _cache("box").is_file():
        return facts
    box = json.loads(_cache("box").read_bytes())
    for name, fact in facts.items():
        if name in box:
            _apply(box[name], fact)
    _save("box", box, history=False)
    return facts


def _train(name, goal, box, farm_budget, history, allow_catalyst=False, potions=0):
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
            outcome = native.run_task("Fight", {"stage": target["stage"], "times": times,
                                                "medicine": potions, "stone": 0})
            runs = outcome["data"].get("times", 0)
            potions = max(0, potions - outcome["data"].get("potions_used", 0))
            used += runs
            history.append({"operation": "farm", "stage": target["stage"], "item": target["name"],
                            "runs": runs, "status": outcome["status"]})
            if outcome["status"] != "completed":
                return {"status": "farm_failed", "result": outcome}, used
            if runs == 0 or (outcome["data"].get("sanity_prompt") and runs < times):
                return {"status": "out_of_sanity", "ask_user": SANITY_CHOICE, "plan": plan}, used
            continue
        if plan["native_plan"] is None:
            return {"status": "manual" if plan["manual"] else "already_satisfied", "plan": plan}, used
        outcome = native.run_task("OperProgress", {"plans": [plan["native_plan"]]})
        status = _training_status(outcome)
        _persist_training(outcome)
        history.append({"operation": "train", "operator": name, "plan": plan["native_plan"],
                        "status": status, "details": outcome["data"].get("details", [])})
        return {"status": status, "result": outcome, "plan": plan}, used


def cultivate(name, goal, farm_runs, allow_catalyst=False, sanity_potions=0):
    history = []
    step, used = _train(name, goal, _roster(None, live=True), farm_runs, history, allow_catalyst, sanity_potions)
    return {**step, "farm_runs": used, "history": history}


def run_stage(stage, limit, use_model, allow_inferred, train, farm_runs, allow_catalyst=False,
              allow_support=False, attempts=2, box=None, preopened=False, assume_skills=True,
              sanity_potions=0, exclude=()):
    """Clear one stage: pick the best script, optionally train, battle, and on a defeat try the
    next playable script (up to ``attempts`` battles). Three-star clears update story progress;
    a stage that already shows three stars is recorded and left alone."""
    records = [r for r in copilots.search(stage, gamedata.resource_dir(), limit) if r["id"] not in set(exclude)]
    if not records:
        return {"status": "no_script", "stage": stage}
    box = box if box is not None else _roster(None, live=True)
    ranked, errors = _evaluate(records, box, allow_inferred, allow_support, assume_skills)
    if not ranked:
        return {"status": "no_valid_script", "invalid": errors}
    chosen, selection = _choose(ranked, use_model, allow_support)
    by_id = {r["id"]: r for r in records}
    history, tried = [], []
    seen = set()
    proof = {}
    used_total = 0
    result = {"stage": stage, "selection": selection, "history": history, "battles": tried}
    while True:
        battle, borrowed, played = _fight(chosen, by_id[chosen["id"]], box, allow_inferred, allow_support,
                                          preopened and not tried, assume_skills, sanity_potions)
        if battle is not None:
            outcome = battle["data"].get("outcome", "unknown")
            spent = battle["data"].get("potions_used", 0)
            sanity_potions = max(0, sanity_potions - spent)
            tried.append({"id": chosen["id"], "status": battle["status"], "outcome": outcome, "potions_used": spent,
                          "support": borrowed, "errors": battle.get("errors"),
                          "substitutions": [f"{r['source']} -> {r['replacement']['name']}"
                                            for r in chosen["inferred"]],
                          "assumed": [f"{g['operator']} {g['field']} {g['required']}"
                                     for g in played.get("assumptions", [])]})
            progress.record(played["stage_id"], "three_stars" if outcome == "already_three_stars" else outcome)
            final = {**result, "status": battle["status"], "outcome": outcome, "id": chosen["id"],
                     "team": played["assignments"], "farm_runs": used_total}
            if outcome == "out_of_sanity":
                return {**final, "status": "out_of_sanity", "ask_user": SANITY_CHOICE}
            if (outcome in ("three_stars", "already_three_stars", "not_started", "unknown")
                    or len(tried) >= attempts):
                return final
            # Defeat or fewer stars: try another script that is playable without training.
            done = {t["id"] for t in tried}
            alternative = next((c for c in ranked if c["id"] not in done and _tier(c, allow_support) <= 1), None)
            if alternative is None:
                return final
            chosen = alternative
            continue
        if not train or _tier(chosen) > 3:
            return {**result, "status": chosen["status"], "id": chosen["id"], "gaps": chosen["gaps"],
                    "farm_runs": used_total}
        name, goal = _target(chosen)
        fingerprint = (name, json.dumps(goal, sort_keys=True))
        if fingerprint in seen:
            return {**result, "status": "no_observed_training_progress", "gaps": chosen["gaps"],
                    "farm_runs": used_total}
        seen.add(fingerprint)
        step, used = _train(name, goal, box, farm_runs - used_total, history, allow_catalyst, sanity_potions)
        used_total += used
        if step["status"] not in ("completed", "already_satisfied"):
            return {**result, **{k: v for k, v in step.items() if k != "result"}, "gaps": chosen["gaps"],
                    "farm_runs": used_total}
        for operator, fact in training_facts(step.get("result", {}).get("data", {}).get("details", [])).items():
            proof[operator] = {**proof.get(operator, {}), **fact}
        box = _roster(None, live=True)
        for operator, fact in proof.items():
            if operator in box:
                _apply(box[operator], {k: v for k, v in fact.items() if k != "elite"})
        ranked, errors = _evaluate([by_id[chosen["id"]]], box, allow_inferred, allow_support, assume_skills)
        if not ranked:
            return {**result, "status": "invalid_after_scan", "invalid": errors, "farm_runs": used_total}
        chosen = ranked[0]


ALL_KINDS = ("main", "raid", "sub", "story", "tough", "hard")


def push(max_stages, max_sanity, limit=10, use_model=False, allow_inferred=True, allow_support=True,
         train=False, farm_runs=0, allow_catalyst=False, kinds=ALL_KINDS, assume_skills=True,
         sanity_potions=0):
    """Clear pending first-clear stages in unlock order to collect Originite Prime.

    Every candidate is opened first and its header read: stages that already have three stars
    are recorded and skipped without spending sanity. A stage without a playable script is
    skipped (stages that depend on it stay locked). Stops after ``max_stages`` battles, when
    the next battle would exceed ``max_sanity``, or after two consecutive results suggesting
    the device is not where we expect.
    """
    box = _roster(None, live=True)
    results, skipped, already, story_needed = [], set(), [], []
    unreachable = set()
    sanity = earned = trouble = fought = nav_failures = 0
    status = "stage_limit_reached"
    for _ in range(600):
        if fought >= max_stages:
            break
        stage = progress.next_stage(skipped, tuple(kinds))
        if stage is None:
            status = "nothing_pending"
            break
        if stage["kind"] == "story":
            # Fight navigation cannot locate story-only nodes on the map; the player reads
            # them. Skip it (stages behind it stay locked) and report it at the end.
            story_needed.append(f"{stage['code']}「{stage['name']}」")
            skipped.add(stage["stage_id"])
            continue
        group = (stage["order"][0], stage["kind"])
        if group in unreachable:
            skipped.add(stage["stage_id"])
            continue
        opened = native.open_stage(stage["nav"])
        if opened["status"] != "opened":
            # MAA could not reach this chapter in this mode: skip the whole group, try others.
            unreachable.add(group)
            skipped.add(stage["stage_id"])
            results.append({"stage": stage["code"], "kind": progress.KIND_LABEL[stage["kind"]],
                            "status": "navigation_failed", "note": "本章该难度导航失败，已跳过整章"})
            nav_failures += 1
            if nav_failures >= 4:
                status = "stopped_device_state"
                break
            continue
        nav_failures = 0
        if not opened.get("pending_reward"):
            # Only stages that still show the "三星获得" tag are fought; never replay a cleared one.
            progress.record(stage["stage_id"], "three_stars")
            already.append(f"{progress.KIND_LABEL[stage['kind']]} {stage['code']}")
            trouble = 0
            continue
        if sanity + (stage["sanity"] or 0) > max_sanity:
            status = "sanity_budget_reached"
            break
        outcome = run_stage(stage["stage_id"], limit, use_model, allow_inferred, train, farm_runs, allow_catalyst,
                            allow_support, box=box, preopened=True, assume_skills=assume_skills,
                            sanity_potions=sanity_potions)
        sanity_potions = max(0, sanity_potions - sum(b.get("potions_used", 0) for b in outcome.get("battles", [])))
        farm_runs -= outcome.get("farm_runs", 0)
        battles = [b for b in outcome.get("battles", []) if b["outcome"] not in ("not_started",
                                                                                 "already_three_stars")]
        fought += 1 if battles else 0
        sanity += (stage["sanity"] or 0) * len(battles)
        row = {"stage": stage["code"], "kind": progress.KIND_LABEL[stage["kind"]], "status": outcome["status"],
               "outcome": outcome.get("outcome"), "script": outcome.get("id"), "battles": len(battles),
               "support": next((b["support"] for b in battles if b.get("support")), None),
               "substitutions": next((b["substitutions"] for b in battles if b.get("substitutions")), [])}
        if outcome.get("gaps"):
            row["gaps"] = outcome["gaps"][:5]
        results.append(row)
        if outcome.get("status") == "out_of_sanity":
            status = "out_of_sanity"
            break
        if outcome.get("outcome") in ("three_stars", "already_three_stars"):
            earned += outcome.get("outcome") == "three_stars"
            trouble = 0
            continue
        skipped.add(stage["stage_id"])
        if battles:
            progress.note_failure(stage["stage_id"])
        trouble = trouble + 1 if outcome.get("outcome") in ("not_started", "unknown") else 0
        if trouble >= 3:
            status = "stopped_device_state"
            break
    extra = {"ask_user": SANITY_CHOICE} if status == "out_of_sanity" else {}
    if story_needed:
        extra["story_needed"] = story_needed
        extra["story_note"] = "这些剧情关需要玩家手动点开并跳过剧情，之后的关卡才会解锁；完成后再次推图即可"
    return {**extra, "status": status, "originite_earned": earned, "sanity_spent_estimate": sanity,
            "battles": fought, "potions_left": sanity_potions,
            "stages": results, "already_three_stars": already, "remaining": progress.pending(5, tuple(kinds))}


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
