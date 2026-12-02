"""Convert a single operator target into native goals, recipes and farmable deficits."""
from collections import Counter
from math import ceil

EXP = {"2001": 200, "2002": 400, "2003": 1000, "2004": 2000}


def _integer(n, low, high, field):
    if type(n) is not int or not low <= n <= high:
        raise ValueError(f"{field} must be an integer in [{low}, {high}]")
    return n


def character(name, owned, characters):
    entry = characters.get(owned.get("id"))
    if entry and entry["name"] == name:
        return entry
    matches = [v for k, v in characters.items() if k.startswith("char_") and v["name"] == name]
    if len(matches) != 1:
        raise ValueError(f"Cannot identify {name} in CN game data; supply the form-specific ID")
    return matches[0]


def costs(name, owned, goal, characters, constants):
    """XP/LMD estimates start at the beginning of the observed level."""
    operator = character(name, owned, characters)
    phases = operator["phases"]
    elite = _integer(owned.get("elite"), 0, len(phases)-1, "observed elite")
    level = _integer(owned.get("level"), 1, phases[elite]["maxLevel"], "observed level")
    target = max(elite, _integer(goal.get("elite", elite), 0, len(phases)-1, "elite"))
    goal_level = _integer(goal.get("level", 1), 1, phases[target]["maxLevel"], "level")
    # A level requirement at an earlier elite is already satisfied after promotion.
    if goal.get("elite", elite) < elite:
        goal_level = 1
    quantities = Counter()
    plan = {"name": name}
    if owned.get("role"):
        plan["role"] = owned["role"]
    manual = []
    estimates = []

    def add(items):
        for item in items or []:
            quantities[item["id"]] += item["count"]

    skill = _integer(goal.get("skill", 1), 0, 3, "skill")
    rank = _integer(goal.get("skill_level", 1), 1, 10, "skill_level")
    if rank > 1:
        if skill > len(operator["skills"]) or (skill == 0 and rank > 7):
            raise ValueError("The requested skill cannot be trained on this operator")
        if rank > 7 and len(operator["skills"][skill-1]["levelUpCostCond"]) < rank-7:
            raise ValueError("Mastery is unavailable for the requested skill")
        actual = owned.get("skills", {}).get(str(skill))
        base = owned.get("skill_level")
        if base is None and type(actual) is int:
            base = min(actual, 7)
        if base is None:
            estimates.append("shared skill rank unknown; material estimate starts at rank 1")
            base = 1
        _integer(base, 1, 7, "observed skill_level")
        for idx in range(base-1, min(7,rank)-1):
            step = operator["allSkillLvlup"][idx]
            add(step["lvlUpCost"])
            target = max(target,int(step["unlockCond"]["phase"].split("_")[-1]))
        if base < min(7,rank):
            plan["skill_level"] = min(7,rank)
        if rank > 7:
            target = max(target,2)
            if actual is None and base == 7:
                estimates.append("mastery unknown; material estimate starts at mastery 0")
            start = max(0, (actual or 7)-7)
            if start < rank-7:
                mastery = [0,0,0]
                mastery[skill-1] = rank-7
                plan["skill_mastery"] = mastery
                for step in operator["skills"][skill-1]["levelUpCostCond"][start:rank-7]:
                    add(step["levelUpCost"])

    if target > elite:
        plan["elite"] = target
    rarity = int(operator["rarity"].split("_")[-1])
    for phase in range(elite, target+1):
        start = level if phase == elite else 1
        end = phases[phase]["maxLevel"] if phase < target else goal_level
        if end > start:
            quantities["EXP"] += sum(constants["characterExpMap"][phase][start-1:end-1])
            quantities["4001"] += sum(constants["characterUpgradeCostMap"][phase][start-1:end-1])
        if phase < target:
            add(phases[phase+1]["evolveCost"])
            quantities["4001"] += constants["evolveGoldCost"][rarity-1][phase]
    if goal_level > (level if elite == target else 1):
        manual.append({"operator": name, "elite": target, "level": goal_level,
                       "reason": "MaaCore OperProgress cannot set a standalone numeric level"})
    return {"costs": dict(+quantities), "native_plan": plan if set(plan) - {"name","role"} else None,
            "manual": manual, "estimate_notes": estimates,
            # 5/6-star promotion needs dual chips; MaaCore may buy catalysts with purchase certificates.
            "needs_catalyst": target == 2 and elite < 2 and rarity >= 5}


def routes(stages):
    """Prefer supported permanent navigation and main drops, then lower AP per entry."""
    result = {}
    for stage in sorted(stages,key=lambda s:(s.get("apCost",999),s["code"])):
        if not stage["stageId"].startswith(("main_", "sub_", "pro_")):
            continue
        for drop in stage.get("dropInfos", []):
            if drop.get("dropType") == "NORMAL_DROP":
                result.setdefault(drop["itemId"], stage["code"])
    result.update({"EXP":"LS-6","4001":"CE-6", **dict.fromkeys(("3301","3302","3303"),"CA-5")})
    return result


def shopping_list(needed, depot, stages, items, buildings):
    """Reserve stock once across nested recipes. Native OperProgress performs supported crafting."""
    if not isinstance(depot,dict) or any(type(v) is not int or v < 0 for v in depot.values()):
        raise ValueError("Depot must map item IDs to nonnegative counts")
    stock = Counter(depot)
    stock["EXP"] = sum(stock[k]*v for k,v in EXP.items())
    sources = routes(stages)
    farm = Counter()
    crafts = Counter()
    unavailable = Counter()
    # Some depots omit the currency balance. An unobserved balance cannot justify farming CE.
    unknown = set()
    def reserve(item, count, stack=()):
        used = min(stock[item], count)
        stock[item] -= used
        short = count-used
        if short <= 0:
            return
        if item == "4001" and item not in depot:
            unknown.add(item)
            return
        if item in sources:
            farm[item] += short
            return
        for product in items.get(item,{}).get("buildingProductList",[]):
            group = {"WORKSHOP":"workshopFormulas","MANUFACTURE":"manufactFormulas"}.get(product["roomType"])
            recipe = buildings.get(group,{}).get(product["formulaId"])
            if not recipe or item in stack or recipe["itemId"] != item or not recipe.get("costs"):
                continue
            batches = ceil(short/recipe["count"])
            crafts[item] += batches
            stock[item] += batches*recipe["count"]-short
            for part in recipe["costs"]:
                reserve(part["id"],part["count"]*batches,(*stack,item))
            if recipe.get("goldCost"):
                reserve("4001", recipe["goldCost"]*batches, (*stack,item))
            return
        unavailable[item] += short

    for item, count in needed.items():
        reserve(item,count)
    farm_list = [{"item": k, "name": items.get(k, {}).get("name", k), "short": v, "stage": sources[k]}
                 for k, v in farm.items()]
    return {"farm":farm_list,
            "craft":dict(crafts),"unavailable":dict(unavailable),"unknown_balance":sorted(unknown)}
