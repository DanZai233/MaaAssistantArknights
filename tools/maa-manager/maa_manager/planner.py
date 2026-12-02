"""Match a standard MAA Copilot script to an owned roster."""

from copy import deepcopy

LIMITS = {
    "elite": 2,
    "level": 90,
    "skill_level": 10,
    "module": 5,
    "module_level": 3,
    "potential": 6,
    "potentiality": 6,
}


def _name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a nonempty operator, group or stage name")
    return value


def _number(value, key, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{key} must be an integer in [{minimum}, {maximum}]")
    return value


def _oper(spec):
    if not isinstance(spec, dict):
        raise ValueError("expected an operator object")
    _name(spec.get("name"))
    _number(spec.get("skill", 0), "skill", 0, 3)
    if "role" in spec:
        _name(spec["role"])
    req = spec.get("requirements", {})
    if not isinstance(req, dict):
        raise ValueError("expected a requirements object")
    for field, value in req.items():
        if field not in LIMITS:
            raise ValueError(f"unsupported operator requirement: {field}")
        _number(value, field, -1, LIMITS[field])
    return spec


def _gap(name, field, actual, required, kind, **details):
    return dict(
        operator=name,
        field=field,
        actual=actual,
        required=required,
        kind=kind,
        **details,
    )


def _roster_number(record, field, minimum, maximum):
    value = record.get(field)
    return None if value is None else _number(value, field, minimum, maximum)


def _min_elite(spec):
    req = spec.get("requirements", {})
    rank = req.get("skill_level", 0)
    implicit = 2 if req.get("module", -1) > 0 or rank > 7 else int(rank > 4)
    return max(0, req.get("elite", 0), spec.get("skill", 0) - 1, implicit)


def _gaps(spec, box, assume=False):
    """Requirement gaps. With ``assume``, ranks and modules that the Box cannot know (OperBox
    does not read them) become non-blocking "assumed" gaps instead of "unknown" ones."""
    name = spec["name"]
    if name not in box:
        return [_gap(name, "owned", False, True, "missing")]
    record = box[name]
    if not isinstance(record, dict):
        raise ValueError(f"invalid Box record for {name}")
    req = spec.get("requirements", {})
    skill = spec.get("skill", 0)
    rank = req.get("skill_level", 0)
    module = req.get("module", -1)
    elite = _roster_number(record, "elite", 0, 2)
    min_elite = _min_elite(spec)
    gaps = []

    def minimum(field, actual, required, kind="training", **details):
        if required > 0 and (actual is None or actual < required):
            gaps.append(
                _gap(
                    name,
                    field,
                    actual,
                    required,
                    "unknown" if actual is None else kind,
                    **details,
                )
            )

    role = spec.get("role")
    if role and role.casefold() != str(record.get("role", "")).casefold():
        gaps.append(
            _gap(
                name,
                "role",
                record.get("role"),
                role,
                "role_mismatch" if record.get("role") else "unknown",
            )
        )

    minimum("elite", elite, min_elite)
    min_level = req.get("level", 0)
    if min_level > 1 and (elite is None or elite <= min_elite):
        level = _roster_number(record, "level", 1, 90)
        if elite is not None and elite < min_elite:
            # Each promotion resets the level, even if today's level exceeds the target.
            gaps.append(
                _gap(
                    name,
                    "level",
                    level,
                    min_level,
                    "training",
                    target_elite=min_elite,
                    after_promotion=True,
                )
            )
        elif elite is None and (level is None or level < min_level):
            if not any(g["field"] == "elite" for g in gaps):
                gaps.append(_gap(name, "elite", None, min_elite, "unknown"))
        else:
            minimum("level", level, min_level, target_elite=min_elite)

    if rank > 1:
        skills = record.get("skills", {})
        if not isinstance(skills, dict):
            raise ValueError("skills must map skill indexes to effective ranks")
        base = _roster_number(record, "skill_level", 1, 7)
        actual = _roster_number(skills, str(skill), 1, 10) if skill else None
        if actual is None and (rank <= 7 or (base is not None and base < 7)):
            actual = base
        if not skill and rank > 7:
            gaps.append(
                _gap(name, "skill", None, "selected skill for mastery", "unknown")
            )
        elif actual is None and assume:
            gaps.append(_gap(name, "skill_level", None, rank, "assumed", skill=skill))
        else:
            minimum("skill_level", actual, rank, skill=skill)

    mod_level = req.get("module_level", 0)
    if module > 0:
        modules = record.get("modules")
        if modules is not None and not isinstance(modules, dict):
            raise ValueError("modules must map MAA module indexes to unlocked levels")
        current = (
            None
            if modules is None
            else _number(modules.get(str(module), 0), "module level", 0, 3)
        )
        if current is None and assume:
            gaps.append(_gap(name, "module_level", None, max(1, mod_level), "assumed", module=module))
        else:
            minimum("module_level", current, max(1, mod_level), module=module)
    elif mod_level > 0:
        gaps.append(
            _gap(name, "module", module, "specific module for module_level", "unknown")
        )

    min_potential = max(req.get("potential", -1), req.get("potentiality", -1))
    if min_potential > 1:
        minimum(
            "potential",
            _roster_number(record, "potential", 1, 6),
            min_potential,
            "potential",
        )
    return gaps


def _options(content, box, substitutions, assume=False):
    for field in ("opers", "groups"):
        if not isinstance(content.get(field, []), list):
            raise ValueError(f"{field} must be an array")
    slots = []
    for op in content.get("opers", []):
        spec = _oper(op)
        slots.append((spec["name"], False, [spec]))
    for group in content.get("groups", []):
        if not isinstance(group, dict) or not isinstance(group.get("opers"), list):
            raise ValueError("expected a group with an operator array")
        slots.append(
            (_name(group.get("name")), True, [_oper(op) for op in group["opers"]])
        )
    names = [slot for slot, _, _ in slots]
    if len(set(names)) != len(slots):
        raise ValueError("ambiguous repeated group or operator slot name")
    if len(slots) > 12:
        raise ValueError("more than 12 slots in a standard formation")

    rules = {}
    for rule in substitutions:
        if not isinstance(rule, dict):
            raise ValueError("expected a substitution rule object")
        if _name(rule.get("stage_name")) != content["stage_name"]:
            continue
        key = (
            _name(rule.get("source")),
            _number(rule.get("source_skill"), "source_skill", 0, 3),
        )
        replacement = _oper(rule.get("replacement"))
        if not {"skill", "requirements"} <= replacement.keys():
            raise ValueError(
                "a substitution must specify the replacement skill and requirements"
            )
        rules.setdefault(key, []).append(replacement)

    options = []
    for slot, group, roster in slots:
        choices = []
        for spec in roster:
            choices.append((spec, "group" if group else "exact", spec["name"]))
            for replacement in rules.get((spec["name"], spec.get("skill", 0)), []):
                # Preserve the strategy's skill timing unless the rule supplies its own.
                mapped = {
                    key: spec[key]
                    for key in ("skill_usage", "skill_times")
                    if key in spec
                }
                mapped.update(replacement)
                choices.append((mapped, "substitution", spec["name"]))
        result = []
        for spec, source, original in choices:
            gaps = _gaps(spec, box, assume)
            result.append(
                dict(
                    slot=slot,
                    group=group,
                    spec=spec,
                    source=source,
                    original=original,
                    gaps=gaps,
                )
            )
        options.append(result)
    return slots, options


def _cost(choice):
    # Lexicographic objectives for an entire team of at most 12 slots.
    assumed = sum(g["kind"] == "assumed" for g in choice["gaps"])
    gaps = [g for g in choice["gaps"] if g["kind"] != "assumed"]
    blocked = any(g["kind"] != "training" for g in gaps)
    amount = sum(
        max(0, g["required"] - (1 if g.get("after_promotion") else g["actual"]))
        for g in gaps if g["kind"] == "training"
    )
    missing = any(g["kind"] == "missing" for g in gaps)
    return (
        10**12 * blocked
        + 10**10 * missing
        + 10**8 * bool(gaps)
        + 10**5 * len(gaps)
        + 50 * amount
        + 1000 * assumed
        + int(choice["source"] == "substitution")
    )


def _assign(slots, options):
    # A mask identifies the filled slots. Visit each operator once, allowing it
    # to fill at most one slot. Backpointers preserve earlier states as masks improve.
    by_name = {}
    for index, choices in enumerate(options):
        best = {}
        for choice in choices:
            name = choice["spec"]["name"]
            if name not in best or _cost(choice) < _cost(best[name]):
                best[name] = choice
        # At most n-1 better operators can be occupied by other slots.
        for choice in sorted(best.values(), key=_cost)[: len(slots)]:
            by_name.setdefault(choice["spec"]["name"], []).append((index, choice))
    frontier = {0: (0, None)}
    for edges in by_name.values():
        previous = list(frontier.items())
        for index, choice in edges:
            bit, price = 1 << index, _cost(choice)
            for mask, (total, trail) in previous:
                if mask & bit:
                    continue
                new_mask = mask | bit
                if new_mask not in frontier or total + price < frontier[new_mask][0]:
                    frontier[new_mask] = (total + price, (index, choice, trail))
    # If slots have only conflicting or empty alternatives, report which slots remain.
    mask = min(frontier, key=lambda k: (-bin(k).count("1"), frontier[k][0]))
    trail = frontier[mask][1]
    selected = [None] * len(slots)
    while trail is not None:
        index, choice, trail = trail
        selected[index] = choice
    return selected


_TARGET_ACTIONS = {
    "deploy",
    "部署",
    "skill",
    "技能",
    "retreat",
    "撤退",
    "bullettime",
    "子弹时间",
    "skillusage",
    "技能用法",
}


def _rewrite(script, groups, selected, box, tokens=frozenset(), units=frozenset()):
    script["opers"] = []
    script["groups"] = []
    group_defs = {g["name"]: g for g in groups}
    targets = {}
    for choice in selected:
        spec = deepcopy(choice["spec"])
        # Older PRTS exports use -1 for unspecified elite. MaaCore rejects that
        # sentinel when the selected skill implies an elite requirement.
        if spec.get("requirements", {}).get("elite", -1) < _min_elite(spec):
            spec.setdefault("requirements", {})["elite"] = _min_elite(spec)
        slot = choice["slot"]
        if choice["group"]:
            script["groups"].append(dict(group_defs[slot], opers=[spec]))
            targets[slot] = (slot, spec)
        else:
            script["opers"].append(spec)
            targets[slot] = (spec["name"], spec)
    named = {c["spec"]["name"] for c in selected}
    issues = []
    for selected_oper in script["opers"]:
        if selected_oper["name"] in group_defs:
            issues.append(
                _gap(
                    selected_oper["name"],
                    "assignment",
                    None,
                    "distinct group name",
                    "conflict",
                )
            )
    for action in script["actions"]:
        name = action.get("name")
        action_type = _name(action.get("type", "Deploy")).casefold()
        if name is not None and not isinstance(name, str):
            raise ValueError("action name must be a string")
        if not name and action_type in ("deploy", "部署", "setunitlocation", "设置单位坐标"):
            raise ValueError(f"{action_type} action needs a name")
        if name in targets:
            new_name, spec = targets[name]
            action["name"] = new_name
            if "role" in action and (new_name != name or name in group_defs):
                role = spec.get("role") or box.get(spec["name"], {}).get("role")
                if role:
                    action["role"] = role
                else:
                    issues.append(
                        _gap(
                            spec["name"],
                            "role",
                            None,
                            "role-qualified action",
                            "unknown",
                        )
                    )
        elif action_type in ("setunitlocation", "设置单位坐标"):
            named.add(name)
        elif name and name not in named and name not in tokens and action_type in _TARGET_ACTIONS:
            if name in units:
                # A known unit outside the squad is most likely provided by the stage itself.
                issues.append(_gap(name, "stage_unit", None, name, "assumed"))
            else:
                issues.append(_gap(name, "action_target", None, name, "unresolved"))
    return issues


def plan_candidate(content: dict, box: dict, substitutions: list, tokens=frozenset(),
                   assume_skills: bool = False, units=frozenset()) -> dict:
    """Return ready/training/blocked and a rewritten script only when ready.

    ``tokens`` names summons (e.g. 令's “弦惊”) that actions may deploy without a slot.
    """
    if (
        not isinstance(content, dict)
        or not isinstance(box, dict)
        or not isinstance(substitutions, list)
    ):
        raise ValueError("expected a Copilot object, Box object and substitution list")
    _name(content.get("stage_name"))
    actions = content.get("actions")
    if (
        not isinstance(actions, list)
        or not actions
        or not all(isinstance(a, dict) for a in actions)
    ):
        raise ValueError("expected a nonempty Copilot actions array")
    slots, options = _options(content, box, substitutions, assume_skills)
    selected = _assign(slots, options)
    assignments = []
    gaps = []
    for (slot, _, roster), choice in zip(slots, selected, strict=True):
        if choice is None:
            gaps.append(
                _gap(
                    slot, "assignment", None, [op["name"] for op in roster], "conflict"
                )
            )
            continue
        spec = choice["spec"]
        assignments.append(
            dict(
                slot=slot,
                name=spec["name"],
                skill=spec.get("skill", 0),
                source=choice["source"],
                original=choice["original"],
            )
        )
        gaps.extend(choice["gaps"])
    script = deepcopy(content)
    if all(c is not None for c in selected):
        gaps.extend(_rewrite(script, content.get("groups", []), selected, box, tokens, units))
    if not slots:
        # Scripts without a team (e.g. SkillDaemon idling) rely on the in-game formation,
        # so the Box cannot tell whether they will work.
        gaps.append(_gap("-", "team", None, "listed operators", "unverifiable"))
    assumptions = [g for g in gaps if g["kind"] == "assumed"]
    gaps = [g for g in gaps if g["kind"] != "assumed"]
    status = (
        "blocked"
        if any(g["kind"] != "training" for g in gaps)
        else "training"
        if gaps
        else "ready"
    )
    result = dict(status=status, assignments=assignments, gaps=gaps, assumptions=assumptions)
    if status == "ready":
        result["script"] = script
    return result
