"""Game knowledge: operators, skills, modules, items, stages and the strategy playbook."""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import gamedata

GUIDES = Path(__file__).with_name("knowledge")
CLASS = dict(PIONEER="先锋", WARRIOR="近卫", TANK="重装", SNIPER="狙击", CASTER="术师",
             MEDIC="医疗", SUPPORT="辅助", SPECIAL="特种")
SP = {"INCREASE_WITH_TIME": "自动回复", "INCREASE_WHEN_ATTACK": "攻击回复",
      "INCREASE_WHEN_TAKEN_DAMAGE": "受击回复", 8: "被动"}
TRIGGER = {"AUTO": "自动触发", "MANUAL": "手动开启", "PASSIVE": "被动"}


def _rarity(entry) -> int:
    value = entry.get("rarity")
    return value if isinstance(value, int) else int(str(value).split("_")[-1])


def _phase(text) -> int:
    return int(str(text or "PHASE_0").split("_")[-1])


def render(text: str | None, board: list | None) -> str:
    """Fill skill/talent templates such as {attack@atk_scale:0%} and drop rich-text tags."""
    values = {b["key"].casefold(): b.get("value") for b in board or [] if "key" in b}

    def fill(match):
        key, fmt = match.group(1), match.group(2) or ""
        negative = key.startswith("-")
        value = values.get(key.lstrip("-").casefold())
        if value is None:
            return match.group(0)
        value = -value if negative else value
        if "%" in fmt:
            return f"{value * 100:.{1 if '.0' in fmt else 0}f}%"
        return str(int(value)) if float(value).is_integer() else f"{value:g}"

    text = re.sub(r"\{(-?[^{}:]+)(?::([^{}]*))?\}", fill, text or "")
    return re.sub(r"<[@$][^>]*>|</>", "", text).replace("\\n", "\n").strip()


def _items():
    return gamedata.table("item_table")["items"]


def _costs(costs) -> dict:
    items = _items()
    return {items.get(c["id"], {}).get("name", c["id"]): c["count"] for c in costs or []}


def _characters():
    return gamedata.table("character_table")


def find_operator(name: str) -> tuple[str, dict]:
    chars = _characters()
    if name in chars:
        return name, chars[name]
    matches = [(k, v) for k, v in chars.items() if k.startswith("char_") and v.get("name") == name
               and not v.get("isNotObtainable")]
    if not matches:
        loose = [(k, v) for k, v in chars.items() if k.startswith("char_") and name in v.get("name", "")
                 and not v.get("isNotObtainable")]
        if len(loose) == 1:
            return loose[0]
        hint = "、".join(v["name"] for _, v in loose[:8])
        raise ValueError(f"找不到干员 {name}" + (f"，是否是：{hint}" if hint else ""))
    return matches[0]


def _owned(name):
    from . import manager

    return manager._local_json("MAA_BOX_FILE", {}, "box").get(name)


def _branch(entry):
    branch = gamedata.table("uniequip_table")["subProfDict"].get(entry.get("subProfessionId"), {})
    return branch.get("subProfessionName", entry.get("subProfessionId"))


def _skill(index, slot, skills):
    data = skills.get(slot.get("skillId"), {})
    levels = data.get("levels") or [{}]
    top = levels[-1]
    rank7 = levels[min(6, len(levels) - 1)]
    sp = top.get("spData") or {}
    return {
        "index": index, "name": top.get("name"), "unlock_elite": _phase(slot.get("unlockCond", {}).get("phase")),
        "trigger": TRIGGER.get(top.get("skillType"), top.get("skillType")),
        "sp_recovery": SP.get(sp.get("spType"), sp.get("spType")),
        "sp_cost_rank7": (rank7.get("spData") or {}).get("spCost"), "sp_cost_max": sp.get("spCost"),
        "initial_sp_max": sp.get("initSp"), "duration_max": top.get("duration"),
        "description_max": render(top.get("description"), top.get("blackboard")),
        "mastery_costs": [_costs(c.get("levelUpCost")) for c in slot.get("levelUpCostCond", [])],
    }


def _modules(identifier):
    table = gamedata.table("uniequip_table")
    result = []
    for module_id in table.get("charEquip", {}).get(identifier, []):
        module = table["equipDict"].get(module_id, {})
        if module.get("typeIcon") == "original":
            continue
        result.append({"name": module.get("uniEquipName"), "type": module.get("typeIcon", "").upper(),
                       "unlock": f"精{_phase(module.get('unlockEvolvePhase'))} {module.get('unlockLevel')} 级",
                       "stage1_cost": _costs((module.get("itemCost") or {}).get("1"))})
    return result


def operator(name: str) -> dict:
    """Profile of one operator: role, stats at max promotion, skills, talents, modules, costs."""
    identifier, entry = find_operator(name)
    skills = gamedata.table("skill_table")
    phases = entry.get("phases") or []
    final = (phases[-1].get("attributesKeyFrames") or [{}])[-1].get("data", {}) if phases else {}
    talents = []
    for talent in entry.get("talents") or []:
        candidate = (talent.get("candidates") or [{}])[-1]
        talents.append({"name": candidate.get("name"),
                        "description": render(candidate.get("description"), candidate.get("blackboard")),
                        "unlock_elite": _phase((candidate.get("unlockCondition") or {}).get("phase"))})
    return {
        "id": identifier, "name": entry["name"], "rarity": _rarity(entry),
        "class": CLASS.get(entry.get("profession"), entry.get("profession")), "branch": _branch(entry),
        "position": "近战位" if entry.get("position") == "MELEE" else "远程位",
        "tags": entry.get("tagList"), "trait": render((entry.get("description") or ""), None),
        "max_level_by_elite": [p.get("maxLevel") for p in phases],
        "max_stats": {k: final.get(k) for k in ("cost", "blockCnt", "respawnTime", "maxHp", "atk", "def",
                                                 "magicResistance", "baseAttackTime")},
        "skills": [_skill(i, s, skills) for i, s in enumerate(entry.get("skills") or [], 1)],
        "talents": talents, "modules": _modules(identifier),
        "promotion_costs": [_costs(p.get("evolveCost")) for p in phases[1:]],
        "owned": _owned(entry["name"]),
    }


def branch_peers(name: str) -> dict:
    """Operators of the same branch (the safest substitutes), marking which ones the player owns."""
    _, entry = find_operator(name)
    from . import manager

    box = manager._local_json("MAA_BOX_FILE", {}, "box")
    skills = gamedata.table("skill_table")
    peers = []
    for identifier, other in _characters().items():
        if (not identifier.startswith("char_") or other.get("isNotObtainable")
                or other.get("subProfessionId") != entry.get("subProfessionId")):
            continue
        cost = ((other.get("phases") or [{}])[-1].get("attributesKeyFrames") or [{}])[-1].get("data", {}).get("cost")
        triggers = []
        for slot in other.get("skills") or []:
            top = (skills.get(slot.get("skillId"), {}).get("levels") or [{}])[-1]
            triggers.append(f"{top.get('name')}({TRIGGER.get(top.get('skillType'), '?')})")
        owned = box.get(other["name"])
        peers.append({"name": other["name"], "rarity": _rarity(other), "max_cost": cost, "skills": triggers,
                      "owned": {k: owned.get(k) for k in ("elite", "level", "potential")} if owned else None})
    peers.sort(key=lambda p: (-p["rarity"], p["name"]))
    return {"branch": _branch(entry), "source": entry["name"], "peers": peers}


def item_id(name: str) -> str:
    items = _items()
    if name in items:
        return name
    found = next((k for k, v in items.items() if v.get("name") == name), None)
    if found is None:
        hint = [v["name"] for v in items.values() if name in v.get("name", "")][:8]
        raise ValueError(f"找不到物品 {name}" + (f"，是否是：{'、'.join(hint)}" if hint else ""))
    return found


def named_counts(counts: dict) -> dict:
    """Item ID -> count to readable names; EXP and LMD keep their meaning."""
    items = _items()
    labels = {"EXP": "经验(折算)", "4001": "龙门币"}
    return {labels.get(k) or items.get(k, {}).get("name", k): v for k, v in counts.items()}


def item(name: str) -> dict:
    """Item usage, workshop recipe, stock in the cached depot and the best farming stages."""
    items = _items()
    identifier = item_id(name)
    data = items[identifier]
    buildings = gamedata.table("building_data")
    recipes = []
    for product in data.get("buildingProductList") or []:
        group = {"WORKSHOP": "workshopFormulas", "MANUFACTURE": "manufactFormulas"}.get(product["roomType"])
        recipe = buildings.get(group, {}).get(product["formulaId"], {})
        recipes.append({"room": product["roomType"], "costs": _costs(recipe.get("costs")),
                        "lmd": recipe.get("goldCost"), "yields": recipe.get("count")})
    from . import intel, manager

    depot = manager._local_json("MAA_DEPOT_FILE", {}, "depot")
    try:
        stages = intel.farm_options(identifier, 5, only_open=False)
    except Exception as exc:  # noqa: BLE001 - live data is optional
        stages = [{"error": f"企鹅物流数据不可用: {exc}"}]
    return {"id": identifier, "name": data.get("name"), "rarity": _rarity(data) if "rarity" in data else None,
            "usage": data.get("usage"), "in_depot": depot.get(identifier), "recipes": recipes,
            "best_stages": stages}


def stage(code: str) -> dict:
    from . import intel

    found = intel.find_stage(code)
    if not found:
        raise ValueError(f"找不到关卡 {code}")
    items = _items()
    drops = {}
    for drop in found.get("dropInfos") or []:
        if drop.get("itemId"):
            drops.setdefault(drop["dropType"], []).append(items.get(drop["itemId"], {}).get("name", drop["itemId"]))
    return {"code": found["code"], "stage_id": found["stageId"], "sanity": found.get("apCost"),
            "type": found.get("stageType"), "drops": drops, "open_now": intel.stage_open(found),
            "open_days": intel.open_days(found["code"])}


def _sections():
    for path in sorted(GUIDES.glob("*.md")):
        title, lines = path.stem, []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                if lines:
                    yield path.stem, title, "\n".join(lines).strip()
                title, lines = line[3:].strip(), []
            else:
                lines.append(line)
        if lines:
            yield path.stem, title, "\n".join(lines).strip()


def _terms(text):
    words = set(re.findall(r"[a-z0-9]+", text.casefold()))
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        words.update(run[i:i + 2] for i in range(max(1, len(run) - 1)))
    return words


def guide(query: str = "", limit: int = 3) -> list[dict]:
    """Search the strategy playbook. An empty query lists the available sections."""
    sections = list(_sections())
    if not query.strip():
        return [{"file": f, "section": t} for f, t, _ in sections]
    terms = _terms(query)
    scored = []
    for file, title, body in sections:
        score = 3 * len(terms & _terms(title)) + len(terms & _terms(body))
        if score:
            scored.append((score, file, title, body))
    scored.sort(key=lambda s: -s[0])
    return [{"file": f, "section": t, "text": b} for _, f, t, b in scored[:limit]]


KEY_RESOURCES = {"4001": "龙门币", "4002": "至纯源石", "4003": "合成玉", "7003": "寻访凭证", "7004": "十连寻访凭证",
                 "4006": "采购凭证", "32001": "芯片助剂", "mod_unlock_token": "模组数据块",
                 "3301": "技巧概要·卷1", "3302": "技巧概要·卷2", "3303": "技巧概要·卷3"}


def depot_view(query: str = "", history_of: str | None = None) -> dict:
    """Cached depot: key resources, search, change since the previous scan, one item's trend."""
    from . import cultivation, manager, records

    depot = manager._local_json("MAA_DEPOT_FILE", {}, "depot")
    if not depot:
        return {"scanned_at": None, "note": "尚未扫描仓库，调用 scan_depot（游戏需停在首页）"}
    items = _items()
    key = {name: depot.get(i, "未识别") for i, name in KEY_RESOURCES.items()}
    key["经验（作战记录折算）"] = sum(depot.get(k, 0) * v for k, v in cultivation.EXP.items())
    key["理智药（合计）"] = sum(c for i, c in depot.items() if items.get(i, {}).get("itemType") == "AP_SUPPLY")
    result = {"scanned_at": records.scanned_at("depot"), "age_hours": records.age_hours("depot"),
              "kinds": len(depot), "key_resources": key,
              "note": "龙门币、源石、合成玉显示在顶栏，仓库识别不一定包含；“未识别”不等于 0"}
    if query.strip():
        result["matches"] = {items.get(i, {}).get("name", i): c for i, c in depot.items()
                             if query in items.get(i, {}).get("name", i)}
    change = records.last_change("depot")
    if change:
        deltas = sorted(change["changes"].items(), key=lambda kv: -abs(kv[1]))[:30]
        result["since_previous_scan"] = {"from": change["from"], "to": change["to"],
                                         "changes": {items.get(i, {}).get("name", i): d for i, d in deltas}}
    if history_of:
        result["trend"] = {"item": history_of, "points": records.trend("depot", item_id(history_of))}
    return result


def box_summary(operator: str | None = None) -> dict:
    from . import manager, records

    box = manager._local_json("MAA_BOX_FILE", {}, "box")
    if not box:
        return {"operators": 0, "note": "尚未扫描 Box，调用 scan_box（游戏需停在首页）"}
    if operator:
        record = box.get(operator)
        if record is None:
            raise ValueError(f"Box 中没有 {operator}")
        return {"operator": operator, "record": record, "scanned_at": records.scanned_at("box"),
                "history": records.trend("box", operator, 10)}
    elite2 = sorted((r for r in box.values() if r.get("elite") == 2),
                    key=lambda r: (-(r.get("rarity") or 0), -(r.get("level") or 0)))
    result = {"operators": len(box), "elite2": len(elite2),
              "six_star_elite2": [r["name"] for r in elite2 if r.get("rarity") == 6][:40],
              "with_skill_details": sum(1 for r in box.values() if "skill_level" in r or "skills" in r),
              "scanned_at": records.scanned_at("box"), "age_hours": records.age_hours("box")}
    change = records.last_change("box")
    if change and change["changes"]:
        result["since_previous_scan"] = {**change, "changes": change["changes"][:30]}
    return result


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)
