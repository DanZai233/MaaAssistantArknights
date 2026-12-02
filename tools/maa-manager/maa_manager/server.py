"""stdio MCP server: knowledge, live intel, strategy search, Box matching, cultivation and battle.

Every tool here is also used by the built-in DeepSeek agent (see :mod:`agent`).
"""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import intel, knowledge, manager, memory, progress

mcp = FastMCP(
    "maa-box-manager",
    instructions=(
        "Arknights automation through MaaCore. Knowledge and intel tools are read-only. Tools that "
        "take a request_id operate the game and may spend sanity, materials and LMD: repeating the "
        "same request_id returns the stored result instead of acting twice. Never raise farm_runs, "
        "set allow_catalyst or use paid resources without the user's consent. Never restore sanity with "
        "Originite; when a tool returns out_of_sanity, ask the player to choose potions (and how many) "
        "or waiting, every time. Use the "
        "'arknights_strategist' prompt for a senior-player persona."
    ),
)

# Tools which change game state; agents must obtain approval before calling them.
SPENDING = frozenset({"cultivate", "run_stage", "push_stages"})
DEVICE = frozenset({"scan_box", "scan_depot", "cultivate", "run_stage", "push_stages"})

Stage = Annotated[str, Field(description="Stage code, name or ID, e.g. '1-7', '暴君', 'main_01-07'. "
                                         "Append '@raid' for challenge mode.")]
RequestId = Annotated[str, Field(description="Idempotency key, 1-80 letters, digits, '-' or '_'")]
FarmRuns = Annotated[int, Field(ge=0, le=100, description="Maximum battles spent farming materials")]
Potions = Annotated[int, Field(ge=0, le=50, description=(
    "Sanity potions MAA may use when sanity runs out. Default 0. Only set after asking the player in "
    "this conversation and getting a number. Originite Prime is never used to restore sanity."))]
Limit = Annotated[int, Field(ge=1, le=20)]
Operator = Annotated[str, Field(description="Operator name in Simplified Chinese, e.g. 能天使")]


def _goal(elite, level, skill, skill_level):
    goal = {"elite": elite, "level": level, "skill": skill, "skill_level": skill_level}
    return {k: v for k, v in goal.items() if v is not None}


# ------------------------------------------------------------------ knowledge

@mcp.tool()
def operator_info(operator: Operator) -> dict:
    """Operator profile from official game data: class, branch, position, deploy cost, block,
    redeploy time, max stats, skills (trigger, SP, duration, max-level description, mastery
    costs), talents, modules, promotion costs, and the player's own training if scanned."""
    return knowledge.operator(operator)


@mcp.tool()
def branch_peers(operator: Operator) -> dict:
    """All operators of the same branch (safest substitutes) with rarity, cost, skill triggers and
    whether the player owns them."""
    return knowledge.branch_peers(operator)


@mcp.tool()
def item_info(item: Annotated[str, Field(description="Item name or ID, e.g. 固源岩组 or 30013")]) -> dict:
    """Item usage, workshop recipe, depot stock and the most sanity-efficient stages."""
    return knowledge.item(item)


@mcp.tool()
def stage_info(stage: Stage) -> dict:
    """Sanity cost, drops, whether it is open now and its weekly opening days."""
    return knowledge.stage(stage)


@mcp.tool()
def strategy_guide(query: Annotated[str, Field(description="Topic, e.g. 专精优先级 / 替代 / 刷图. "
                                                           "Empty lists all sections")] = "") -> list[dict]:
    """Search the senior-player playbook: mechanics, cultivation, farming, combat, account planning."""
    return knowledge.guide(query)


# ------------------------------------------------------------------ live intel

@mcp.tool()
def today_info() -> dict:
    """Server time (UTC+8), the server weekday (resets 04:00) and which resource zones are open."""
    return intel.today()


@mcp.tool()
def farm_options(
    item: Annotated[str, Field(description="Item name or ID")],
    limit: Limit = 5,
    only_open: bool = True,
) -> list[dict]:
    """Stages ranked by expected sanity per item from live Penguin Statistics data (CN)."""
    identifier = knowledge.item_id(item)
    return intel.farm_options(identifier, limit, only_open)


@mcp.tool()
def events() -> dict:
    """Current and upcoming side stories, their dates and farmable stage drops (MAA feed)."""
    return intel.events()


@mcp.tool()
def announcements(limit: Limit = 12) -> list[dict]:
    """Latest official in-game announcements (banners, events, shop, maintenance)."""
    return intel.announcements(limit)


@mcp.tool()
def announcement(announcement_id: str) -> dict:
    """Full text of one official announcement."""
    return intel.announcement(announcement_id)


@mcp.tool()
def web_search(query: Annotated[str, Field(max_length=128)], count: Limit = 6) -> list[dict]:
    """Search the web for guides, tier discussions and news (needs DEEPSEEK_API_KEY). Supports
    operators like site:prts.wiki and after:2026-01-01. Always cite the date of what you use."""
    return intel.web_search(query, count)


@mcp.tool()
def web_fetch(url: str) -> dict:
    """Read one web page as Markdown (needs DEEPSEEK_API_KEY)."""
    return intel.web_fetch(url)


# ------------------------------------------------------------------ memory

@mcp.tool()
def recall() -> dict:
    """Long-term memory: profile, goals, preferences, consents, notes and recent actions."""
    return memory.recall()


@mcp.tool()
def remember(
    section: Annotated[str, Field(description="profile | goals | preferences | consents | notes")],
    key: str,
    value: str,
) -> dict:
    """Store or update one memory entry, e.g. consents/allow_catalyst = yes."""
    return memory.remember(section, key, value)


@mcp.tool()
def forget(section: str, key: str) -> dict:
    """Delete one memory entry."""
    return memory.forget(section, key)


# ------------------------------------------------------------------ Box & strategies

@mcp.tool()
def get_box(operator: Annotated[str | None, Field(description="Only this operator")] = None) -> dict:
    """Cached operator Box without touching the game: count, Elite 2 operators, scan time and age,
    changes since the previous scan (promotions, level-ups, new operators); or one operator's
    record (incl. skill ranks / masteries / modules) and its history."""
    return knowledge.box_summary(operator)


@mcp.tool()
def get_depot(
    query: Annotated[str, Field(description="Filter items by name, e.g. 芯片 / 技巧概要")] = "",
    history_of: Annotated[str | None, Field(description="Item name or ID to show across past scans")] = None,
) -> dict:
    """Cached depot without touching the game: key resources (LMD, Originite, Orundum, tickets,
    certificates, EXP, sanity potions), name search, changes since the previous scan, item trend."""
    return knowledge.depot_view(query, history_of)


@mcp.tool()
def scan_box() -> dict:
    """Recognize owned operators (elite, level, potential) in the game and refresh the cache.
    Takes several minutes; the game must be on the home screen."""
    box = manager.locked(manager.scan_box)
    return {"operators": len(box), **knowledge.box_summary()}


@mcp.tool()
def scan_depot() -> dict:
    """Recognize depot items in the game with MAA, store them with history, return the overview."""
    manager.locked(manager.scan_depot)
    return knowledge.depot_view()


@mcp.tool()
def set_operator_detail(
    operator: Operator,
    skill_level: Annotated[int | None, Field(ge=1, le=7, description="Shared skill rank")] = None,
    masteries: Annotated[dict[str, int] | None, Field(description="Skill index -> mastery 0-3, "
                                                                 "e.g. {'3': 3}")] = None,
    modules: Annotated[dict[str, int] | None, Field(description="MAA module index -> level 0-3")] = None,
) -> dict:
    """Record skill ranks, masteries or modules, which OperBox cannot recognize."""
    box = manager._local_json("MAA_BOX_FILE", {}, "box")
    if operator not in box:
        raise ValueError(f"{operator} is not in the cached Box; run scan_box first")
    record = box[operator]
    if skill_level is not None:
        record["skill_level"] = skill_level
    if masteries:
        if any(k not in ("1", "2", "3") or not 0 <= v <= 3 for k, v in masteries.items()):
            raise ValueError("masteries maps '1'..'3' to 0..3")
        base = record.get("skill_level", 7)
        record["skills"] = {**record.get("skills", {}),
                            **{k: (7 + v if v else base) for k, v in masteries.items()}}
    if modules:
        if any(not 0 <= v <= 3 for v in modules.values()):
            raise ValueError("module levels are 0..3")
        record["modules"] = {**record.get("modules", {}), **modules}
    manager._save("box", box, history=False)
    return record


@mcp.tool()
def search_copilots(stage: Stage, limit: Limit = 10) -> list[dict]:
    """Search PRTS Plus (prts.plus) for full battle scripts of exactly this stage and difficulty."""
    return manager.search(stage, limit)


@mcp.tool()
def plan_stage(
    stage: Stage,
    limit: Limit = 10,
    use_model: Annotated[bool, Field(description="Let DeepSeek pick among equally ranked scripts")] = False,
    allow_inferred: Annotated[bool, Field(description="Allow same-branch substitutes (higher or lower "
                                                      "rarity) for absent or under-trained operators")] = False,
    allow_support: Annotated[bool, Field(description="Allow borrowing one absent operator from "
                                                     "friends' support units")] = False,
    assume_skills: Annotated[bool, Field(description="Treat skill ranks / modules the Box does not record as met "
                                              "(OperBox cannot read them); listed as assumptions")] = True,
) -> dict:
    """Rank strategies for a stage against the cached Box. Each candidate has a tier (ready,
    support, trainable, needs_manual_level, blocked), team assignments, gaps and substitutions.
    Scans the Box first when no cache exists."""
    return manager.locked(manager.plan_stage, stage, None, limit, use_model, allow_inferred, allow_support,
                          assume_skills)


@mcp.tool()
def cultivation_plan(
    operator: Operator,
    elite: Annotated[int | None, Field(ge=0, le=2)] = None,
    level: Annotated[int | None, Field(ge=1, le=90)] = None,
    skill: Annotated[int | None, Field(ge=0, le=3, description="Skill index for mastery")] = None,
    skill_level: Annotated[int | None, Field(ge=1, le=10, description="8-10 are masteries 1-3")] = None,
) -> dict:
    """Material, EXP and LMD needs for a training goal, what the cached depot covers, what can be
    crafted, and the best open stage, expected runs and sanity for the rest."""
    plan = manager.cultivation_plan(operator, _goal(elite, level, skill, skill_level))
    for key in ("costs", "craft", "unavailable"):
        plan[key] = knowledge.named_counts(plan[key])
    return plan


@mcp.tool()
def cultivate(
    request_id: RequestId,
    operator: Operator,
    elite: Annotated[int | None, Field(ge=0, le=2)] = None,
    level: Annotated[int | None, Field(ge=1, le=90)] = None,
    skill: Annotated[int | None, Field(ge=0, le=3)] = None,
    skill_level: Annotated[int | None, Field(ge=1, le=10)] = None,
    farm_runs: FarmRuns = 0,
    allow_catalyst: Annotated[bool, Field(description="Allow buying chip catalysts with purchase "
                                                      "certificates for 5/6-star Elite 2")] = False,
    sanity_potions: Potions = 0,
) -> dict:
    """SPENDS RESOURCES. Farm missing materials (within farm_runs) on open stages, then promote /
    raise skills / start mastery with MaaCore OperProgress. Levels inside a phase are manual."""
    goal = _goal(elite, level, skill, skill_level)
    arguments = {"name": operator, "goal": goal, "farm_runs": farm_runs, "allow_catalyst": allow_catalyst,
                 "sanity_potions": sanity_potions}
    result = manager.once(request_id, "cultivate", arguments, manager.cultivate)
    memory.log(f"cultivate {operator} {goal}: {result.get('status')}, farm runs {result.get('farm_runs')}")
    return result


@mcp.tool()
def run_stage(
    request_id: RequestId,
    stage: Stage,
    limit: Limit = 10,
    use_model: bool = False,
    allow_inferred: bool = False,
    allow_support: bool = False,
    train: Annotated[bool, Field(description="Train the chosen team when the best script is "
                                             "trainable")] = False,
    farm_runs: FarmRuns = 0,
    allow_catalyst: bool = False,
    assume_skills: Annotated[bool, Field(description="Treat skill ranks / modules the Box does not record as met "
                                              "(OperBox cannot read them); listed as assumptions")] = True,
    sanity_potions: Potions = 0,
) -> dict:
    """SPENDS RESOURCES. Scan the Box, choose the best strategy, optionally train the team, then
    clear the stage with MaaCore Copilot (auto formation, optional support unit)."""
    arguments = {"stage": stage, "limit": limit, "use_model": use_model, "allow_inferred": allow_inferred,
                 "train": train, "farm_runs": farm_runs, "allow_catalyst": allow_catalyst,
                 "allow_support": allow_support, "assume_skills": assume_skills, "sanity_potions": sanity_potions}
    result = manager.once(request_id, "run_stage", arguments, manager.run_stage)
    memory.log(f"run_stage {stage}: {result.get('status')} {result.get('outcome', '')} script {result.get('id')}")
    return result


# ------------------------------------------------------------------ story push (Originite Prime)

@mcp.tool()
def push_plan(
    limit: Annotated[int, Field(ge=1, le=50)] = 20,
    include_hard: Annotated[bool, Field(description="Include 磨难 / 险地 stages")] = True,
) -> dict:
    """Stages whose first three-star clear still grants Originite Prime (main, 突袭, S stages),
    in story order with unlocked ones first, based on declared and observed progress."""
    kinds = ("main", "raid", "sub", "story") + (("tough", "hard") if include_hard else ())
    return progress.pending(limit, kinds)


@mcp.tool()
def declare_progress(
    main: Annotated[str | None, Field(description="Last main stage with three stars, e.g. 7-18; '' clears")] = None,
    raid: Annotated[str | None, Field(description="Last 突袭 stage with three stars")] = None,
    sub: Annotated[str | None, Field(description="Last S stage with three stars, e.g. S4-10")] = None,
    tough: Annotated[str | None, Field(description="Last 磨难 stage with three stars")] = None,
    hard: Annotated[str | None, Field(description="Last 险地 stage with three stars")] = None,
) -> dict:
    """Record the player's three-star progress so pushing skips stages already done."""
    upto = {k: v for k, v in {"main": main, "raid": raid, "sub": sub, "tough": tough, "hard": hard}.items()
            if v is not None}
    return progress.declare(upto)


@mcp.tool()
def push_stages(
    request_id: RequestId,
    max_stages: Annotated[int, Field(ge=1, le=40, description="Stages to attempt in this run")] = 10,
    max_sanity: Annotated[int, Field(ge=0, le=1000, description="Sanity budget for battles")] = 120,
    allow_support: bool = True,
    allow_inferred: Annotated[bool, Field(description="Substitute absent or under-trained operators "
                                                      "with same-branch ones and rewrite the script")] = True,
    assume_skills: Annotated[bool, Field(description="Treat skill ranks / modules the Box does not record as met "
                                              "(OperBox cannot read them); listed as assumptions")] = True,
    include_hard: Annotated[bool, Field(description="Include 磨难 / 险地 (normal first, then hard)")] = True,
    train: bool = False,
    farm_runs: FarmRuns = 0,
    allow_catalyst: bool = False,
    sanity_potions: Potions = 0,
) -> dict:
    """SPENDS SANITY. Push every stage that still grants Originite Prime (normal, 突袭, S, then
    磨难/险地) in unlock order: open the stage, skip it if it already shows three stars, otherwise
    clear it with a Box-matched script (borrowing one support unit if needed), verify three stars,
    try another script on defeat, skip stages with no playable script. Skipped stages cost no
    sanity and do not count toward max_stages. Never uses Originite; potions only up to
    sanity_potions. When sanity runs out it stops with status out_of_sanity and ask_user: ask the
    player whether to use potions (how many) or wait, then call again."""
    kinds = ["main", "raid", "sub", "story"] + (["tough", "hard"] if include_hard else [])
    arguments = {"max_stages": max_stages, "max_sanity": max_sanity, "allow_support": allow_support,
                 "allow_inferred": allow_inferred, "train": train, "farm_runs": farm_runs,
                 "allow_catalyst": allow_catalyst, "kinds": kinds, "assume_skills": assume_skills,
                 "sanity_potions": sanity_potions}
    result = manager.once(request_id, "push_stages", arguments, manager.push)
    memory.log(f"push_stages: {result.get('status')}, +{result.get('originite_earned')} 源石, "
               f"~{result.get('sanity_spent_estimate')} 理智")
    return result


# ------------------------------------------------------------------ prompt

@mcp.prompt(name="arknights_strategist")
def arknights_strategist() -> str:
    """Senior Arknights player persona and workflow for any MCP client."""
    from .agent import system_prompt

    return system_prompt(include_context=True)


# ------------------------------------------------------------------ helpers for the agent

def call(name: str, arguments: dict[str, Any]) -> Any:
    """Invoke a tool synchronously with MCP argument validation."""
    tool = mcp._tool_manager.get_tool(name)
    if tool is None:
        raise ValueError(f"Unknown tool: {name}")
    validated = tool.fn_metadata.arg_model.model_validate(arguments)
    return tool.fn(**validated.model_dump_one_level())


def schemas() -> list[dict]:
    """OpenAI-compatible function schemas for every MCP tool."""
    return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                              "parameters": t.parameters}}
            for t in mcp._tool_manager.list_tools()]


def main():
    mcp.run()
