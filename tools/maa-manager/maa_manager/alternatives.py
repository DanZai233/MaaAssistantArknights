"""Infer substitutions for absent or under-trained operators from the same sub-profession.

A replacement from the same branch (for example 速射手 for 速射手) keeps the
same attack range, blocking and deployment position, so a strategy usually
survives the swap. Skills are not equivalent, therefore every inferred rule is
reported back to the caller and is only used when explicitly allowed.
"""

from __future__ import annotations

from pathlib import Path

from . import planner
from .gamedata import ROLE

PER_SOURCE = 4


def _rarity(entry: dict) -> int:
    value = entry.get("rarity")
    if isinstance(value, int):
        return value
    return int(str(value).split("_")[-1])


def _phase(cond: dict | None) -> int:
    return int(str((cond or {}).get("phase", "PHASE_0")).split("_")[-1])


def _obtainable(characters: dict) -> dict[str, list[tuple[str, dict]]]:
    by_name: dict[str, list[tuple[str, dict]]] = {}
    for identifier, entry in characters.items():
        if not identifier.startswith("char_") or entry.get("isNotObtainable"):
            continue
        if entry.get("profession") not in ROLE:
            continue
        by_name.setdefault(entry["name"], []).append((identifier, entry))
    return by_name


def _entry(name: str, record: dict, characters: dict, by_name: dict):
    entry = characters.get(record.get("id"))
    if entry and entry.get("name") == name:
        return entry
    matches = by_name.get(name, [])
    return matches[0][1] if len(matches) == 1 else None


def _specs(content: dict):
    yield from content.get("opers", [])
    for group in content.get("groups", []):
        yield from group.get("opers", [])


def _trigger(skill_entry: dict | None, skills: dict | None) -> str | None:
    """AUTO, MANUAL or PASSIVE: a strategy's Skill actions only work for MANUAL skills."""
    if not skill_entry or not skills:
        return None
    levels = (skills.get(skill_entry.get("skillId")) or {}).get("levels") or [{}]
    return levels[-1].get("skillType")


def replacement_for(spec: dict, entry: dict, source: dict | None = None,
                    skill_table: dict | None = None) -> dict:
    """Requirements the replacement must meet to mirror the source skill slot."""
    skills = entry.get("skills") or []
    wanted_skill = spec.get("skill", 0) or 0
    skill = min(wanted_skill, len(skills))
    if wanted_skill and skill == 0:
        skill = len(skills)
    source_skills = (source or {}).get("skills") or []
    if wanted_skill and 0 < wanted_skill <= len(source_skills):
        trigger = _trigger(source_skills[wanted_skill - 1], skill_table)
        same = [i for i, s in enumerate(skills, 1) if trigger and _trigger(s, skill_table) == trigger]
        if same and skill not in same:
            # Prefer the closest slot with the same trigger, e.g. a manual burst for a manual burst.
            skill = min(same, key=lambda i: (abs(i - wanted_skill), -i))
    elite = _phase(skills[skill - 1].get("unlockCond")) if skill else 0
    wanted = spec.get("requirements", {}).get("skill_level", 0)
    # Masteries of a different skill are not comparable; mirror only the shared rank.
    rank = min(wanted, 7, len(entry.get("allSkillLvlup") or []) + 1) if wanted > 1 else 0
    if rank > 4:
        elite = max(elite, 1)
    requirements = {"elite": elite}
    if rank > 1:
        requirements["skill_level"] = rank
    return {
        "name": entry["name"],
        "skill": skill,
        "requirements": requirements,
        "role": ROLE[entry["profession"]],
    }


def _usable(spec: dict, box: dict, assume: bool) -> bool:
    try:
        return not [g for g in planner._gaps(spec, box, assume) if g["kind"] != "assumed"]
    except (ValueError, TypeError):
        return True


def automatic_rules(content: dict, box: dict, resource_dir: Path, characters: dict,
                    skill_table: dict | None = None, assume: bool = False) -> list[dict]:
    """Return planner substitution rules for every operator the Box lacks or cannot field
    at the required training (elite, level, skill, module, potential)."""
    del resource_dir  # Reserved for regional tables; CN data is shared today.
    by_name = _obtainable(characters)
    owned = {}
    for name, record in box.items():
        entry = _entry(name, record, characters, by_name)
        if entry:
            owned[name] = (entry, record)
    rules = []
    seen = set()
    for spec in _specs(content):
        name = spec.get("name")
        key = (name, spec.get("skill", 0))
        if not isinstance(name, str) or key in seen or (name in box and _usable(spec, box, assume)):
            continue
        seen.add(key)
        sources = by_name.get(name, [])
        if len(sources) != 1:
            continue
        source = sources[0][1]
        branch = source.get("subProfessionId")
        options = []
        for owner, (entry, record) in owned.items():
            if owner == name or entry.get("subProfessionId") != branch:
                continue
            gap = _rarity(entry) - _rarity(source)
            # A substitute may be stronger, or at most one rarity weaker, and must have a skill
            # when the strategy uses one (e.g. no 1-star event unit for a 6-star caster).
            if gap < -1 or (spec.get("skill") and not entry.get("skills")):
                continue
            training = (record.get("elite") or 0, record.get("level") or 0)
            # Same rarity first, then stronger operators, then better trained ones.
            options.append(((abs(gap), gap < 0, (-training[0], -training[1])), entry, gap))
        options.sort(key=lambda option: option[0])
        for _, entry, gap in options[:PER_SOURCE]:
            rules.append(
                {
                    "stage_name": content["stage_name"],
                    "source": name,
                    "source_skill": spec.get("skill", 0),
                    "replacement": replacement_for(spec, entry, source, skill_table),
                    "reason": f"{'under-trained' if name in box else 'absent'} {name}: same branch {branch}, "
                              f"rarity {gap:+d}",
                }
            )
    return rules
