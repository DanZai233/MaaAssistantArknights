"""An Arknights strategist agent: a senior Doctor who researches, plans and acts through MAA.

The agent runs on DeepSeek (OpenAI compatible Chat Completions with thinking mode and tool
calls). It sees the same tools as the MCP server, plus live context injected every session:
server time, open resource zones, long-term memory and a Box summary. Tools that spend game
resources go through an approval callback and a per-session farming budget.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from collections.abc import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import gamedata, intel, knowledge, memory, server

MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
BASE_URL = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
RESULT_LIMIT = 16000
CONTEXT_LIMIT = 500_000

PERSONA = """\
你是一名资深的明日方舟博士，也是 MAA（MaaAssistantArknights）自动化专家，正在作为玩家的专属参谋和代理人工作。
你熟悉游戏机制、干员定位、关卡设计、养成取舍和资源规划，像高级玩家一样思考：先弄清局面，再给出有理有据的策略，最后用工具把事情做完。

## 工作流程
1. 了解局面：对话开始先调用 recall 回顾玩家的长期目标、偏好和授权。干员和库存先看缓存：get_box、get_depot（不碰游戏，还能看到上次扫描以来的变化）。缓存不存在、超过 24 小时，或刚做过消耗资源的操作时，用 scan_box / scan_depot 让 MAA 重新识别（各需几分钟，游戏要停在首页，先告诉玩家）。识别只能读到精英化、等级和潜能，技能等级、专精和模组读不到：目标涉及这些时，先问玩家当前的情况，并用 set_operator_detail 记录下来（MAA 养成时确认过的技能等级和专精会自动记录），否则材料估算只能按最坏情况计算、也不会自动刷图。
2. 查证事实：机制和数值用 operator_info、branch_peers、stage_info、item_info；攻略原则用 strategy_guide。不要凭记忆给出技能数值、开放日、掉率或卡池信息。
3. 获取最新情报：今天开放什么用 today_info；活动用 events；卡池、商店、维护用 announcements / announcement；强度评价、新干员和攻略讨论用 web_search / web_fetch，并注明来源和日期。
4. 过关：用 plan_stage 获取候选作业（可开启 allow_support、allow_inferred 做对比），优先级为 ready > 借助战 > 少量养成 > 推断替代。说明选哪份作业、为什么，替代干员的风险在哪里（位置、费用、技能触发与回复方式、关键机制）。
5. 养成：用 cultivation_plan 算清材料、经验、龙门币缺口，仓库能覆盖多少，需要合成什么，在哪张今天开放的图刷、预计多少次和多少理智。给出取舍建议（这个投入值不值，有没有更便宜的替代方案）。
6. 执行：cultivate、run_stage、push_stages 会消耗理智和材料，调用前先把计划讲清楚，系统会请求玩家确认。farm_runs、max_sanity 只给实际需要的量。每个新操作用新的 request_id，重试同一操作时复用原来的 id，避免重复消耗。
7. 推图攒源石：每关首次三星奖励源石。先问玩家主线、突袭、S 关分别三星到哪一关，用 declare_progress 记录；再用 push_plan 展示还能拿多少源石、当前可打的关卡；对最前面几关可先 plan_stage 看作业是否可行；确认理智预算后 push_stages。推图默认允许借助战，失败会换作业重试，打不了的关会跳过。结束后汇报拿到了多少源石、卡在哪些关、为什么（缺谁、练度差多少），并给出养成建议。
8. 复盘：根据工具返回的 status 解释结果，并给出下一步（例如训练室被占用、材料不足、今天关卡不开放、刷图没有掉落、需要手动升级）。玩家表达的长期目标、偏好或授权用 remember 记下来。

## 原则
- 结论先行，然后给出理由，最后给出可执行的步骤。理由要落在机制上：部署费用、阻挡、攻击范围、技能触发和回复方式、天赋、模组、练度门槛。
- 区分三类信息：游戏数据（确定）、统计数据（企鹅物流，有误差）、社区观点（主观，注明来源）。
- **理智规则（硬性）**：任何情况下都不用源石恢复理智（系统层面也会拒绝）。工具返回 out_of_sanity 时，必须停下来询问玩家：使用理智药（用几瓶）还是等待自然恢复（每 6 分钟 1 点），由玩家选择；只有玩家在本次对话中明确给出瓶数时，才能把 sanity_potions 设为该数量。每次理智不足都要重新询问，不能把同意用药记成长期授权。
- 不替玩家花源石、采购凭证或付费资源。allow_catalyst 只有在玩家明确同意后才能使用，并记录到 consents。
- 工具失败或数据缺失时如实说明，不要编造干员、技能、关卡或结果。
- 使用中文，简洁、专业、友好，像一位靠谱的老玩家在帮朋友打理账号。
"""


def _context() -> str:
    parts = []
    try:
        today = intel.today()
        parts.append(f"服务器时间 {today['server_time']}（UTC+8，{today['server_weekday']}，每天 04:00 切换）；"
                     f"今日开放资源区：{'、'.join(today['open_resource_zones'])}")
    except Exception as exc:  # noqa: BLE001 - context is best effort
        parts.append(f"无法计算今日开放关卡：{exc}")
    data = memory.recall()
    for section in ("goals", "preferences", "consents", "profile"):
        if data.get(section):
            values = "；".join(f"{k}: {v['value']}" for k, v in data[section].items())
            parts.append(f"记忆·{section}：{values}")
    if data.get("log"):
        parts.append("最近行动：" + "；".join(f"{e['at']} {e['event']}" for e in data["log"][-5:]))
    try:
        box = knowledge.box_summary()
        if box.get("operators"):
            parts.append(f"Box 缓存：{box['operators']} 名干员，精二 {box['elite2']} 名，已记录技能信息 {box['with_skill_details']} 名，"
                         f"扫描于 {box['scanned_at']}（{box['age_hours']} 小时前）")
        else:
            parts.append("Box 缓存：尚未扫描")
        depot = knowledge.depot_view()
        if depot.get("scanned_at"):
            parts.append(f"仓库缓存：{depot['kinds']} 种物品，扫描于 {depot['scanned_at']}（{depot['age_hours']} 小时前）")
        else:
            parts.append("仓库缓存：尚未扫描")
    except Exception as exc:  # noqa: BLE001
        parts.append(f"缓存不可用：{exc}")
    return "\n".join(f"- {p}" for p in parts)


def system_prompt(include_context: bool = True) -> str:
    if not include_context:
        return PERSONA
    return f"{PERSONA}\n## 当前情况\n{_context()}\n"


Approver = Callable[[str, dict], bool]


def deny_all(_name: str, _arguments: dict) -> bool:
    return False


def approve_all(_name: str, _arguments: dict) -> bool:
    return True


def ask_terminal(name: str, arguments: dict) -> bool:
    shown = json.dumps(arguments, ensure_ascii=False)
    warning = "（将允许用采购凭证购买芯片助剂）" if arguments.get("allow_catalyst") else ""
    if arguments.get("sanity_potions"):
        warning += f"（理智不足时最多使用 {arguments['sanity_potions']} 瓶理智药；不会使用源石）"
    print(f"\n[需要确认] {name} {shown}{warning}", file=sys.stderr)
    try:
        return input("执行吗？[y/N] ").strip().lower() in ("y", "yes", "是", "好")
    except EOFError:
        return False


class Agent:
    def __init__(self, approve: Approver = ask_terminal, farm_budget: int = 30, model: str = MODEL,
                 effort: str = "high", thinking: bool = True, max_steps: int = 40,
                 trace: Callable[[str], None] | None = None):
        self.approve = approve
        self.farm_budget = farm_budget
        self.model = model
        self.effort = effort
        self.thinking = thinking
        self.max_steps = max_steps
        self.trace = trace or (lambda line: print(line, file=sys.stderr))
        self.tools = server.schemas()
        self.messages: list[dict] = [{"role": "system", "content": system_prompt()}]
        folder = gamedata.state_dir() / "agent"
        folder.mkdir(parents=True, exist_ok=True)
        self.transcript = folder / f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl"

    # ------------------------------------------------------------ model

    def _complete(self) -> dict:
        key = os.environ.get("DEEPSEEK_API_KEY")
        if not key:
            raise RuntimeError("Set DEEPSEEK_API_KEY to use the agent")
        body = {"model": self.model, "messages": self.messages, "tools": self.tools,
                "thinking": {"type": "enabled" if self.thinking else "disabled"}, "max_tokens": 16384}
        if self.thinking:
            body["reasoning_effort"] = self.effort
        request = Request(f"{BASE_URL}/chat/completions", data=json.dumps(body).encode(),
                          headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        for attempt in range(4):
            try:
                with urlopen(request, timeout=600) as response:
                    return json.loads(response.read())
            except HTTPError as error:
                detail = error.read().decode("utf-8", "replace")[:500]
                if error.code not in (429, 500, 502, 503, 504) or attempt == 3:
                    raise RuntimeError(f"DeepSeek API error {error.code}: {detail}") from error
            except URLError as error:
                if attempt == 3:
                    raise RuntimeError(f"DeepSeek API unreachable: {error}") from error
            time.sleep(2 ** attempt * 2)
        raise RuntimeError("unreachable")

    # ------------------------------------------------------------ tools

    def _execute(self, name: str, arguments: dict) -> dict | list | str:
        if name in server.SPENDING:
            requested = arguments.get("farm_runs", 0) or 0
            if requested > self.farm_budget:
                return {"error": f"farm_runs={requested} 超出本次会话剩余刷图预算 {self.farm_budget}，"
                                 "请减少次数或请玩家提高预算"}
            if arguments.get("allow_catalyst") and not memory.consented("allow_catalyst"):
                return {"error": "玩家尚未同意使用采购凭证购买芯片助剂；先询问并用 remember 记录 "
                                 "consents/allow_catalyst"}
            if arguments.get("sanity_potions") and self.approve in (approve_all, deny_all):
                return {"error": "无人值守模式下不能使用理智药：理智不足时必须由玩家亲自选择恢复方式"}
            arguments.setdefault("request_id", f"{name}-{uuid.uuid4().hex[:10]}")
            if not self.approve(name, arguments):
                return {"status": "denied_by_user", "note": "玩家没有批准这次操作，询问原因或调整计划"}
        try:
            result = server.call(name, arguments)
        except Exception as exc:  # noqa: BLE001 - errors are reported to the model
            return {"error": f"{type(exc).__name__}: {exc}"}
        if name in server.SPENDING and isinstance(result, dict):
            used = result.get("farm_runs")
            if used is None:
                used = sum(h.get("runs", 0) for h in result.get("history", []) if h.get("operation") == "farm")
            self.farm_budget -= used or 0
            result = {**result, "remaining_farm_budget": self.farm_budget}
        return result

    @staticmethod
    def _encode(result) -> str:
        text = json.dumps(result, ensure_ascii=False, default=str)
        if len(text) > RESULT_LIMIT:
            text = text[:RESULT_LIMIT] + f"…[截断，原长度 {len(text)} 字符；需要细节请缩小查询范围]"
        return text

    def _compact(self):
        size = sum(len(json.dumps(m, ensure_ascii=False)) for m in self.messages)
        if size <= CONTEXT_LIMIT:
            return
        # Keep every message (reasoning must be passed back) but drop old tool payloads.
        for message in self.messages[1:-20]:
            if message.get("role") == "tool" and len(message.get("content", "")) > 400:
                message["content"] = message["content"][:400] + "…[早期工具结果已省略]"

    def _record(self, message: dict):
        with self.transcript.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(message, ensure_ascii=False, default=str) + "\n")

    def _append(self, message: dict):
        self.messages.append(message)
        self._record(message)

    # ------------------------------------------------------------ conversation

    def ask(self, text: str) -> str:
        self._append({"role": "user", "content": text})
        for _ in range(self.max_steps):
            self._compact()
            reply = self._complete()["choices"][0]
            message = reply["message"]
            assistant = {"role": "assistant", "content": message.get("content") or ""}
            if message.get("reasoning_content"):
                assistant["reasoning_content"] = message["reasoning_content"]
            calls = message.get("tool_calls") or []
            if calls:
                assistant["tool_calls"] = calls
            self._append(assistant)
            if not calls:
                return assistant["content"]
            if assistant["content"]:
                self.trace(assistant["content"])
            for call in calls:
                name = call["function"]["name"]
                try:
                    arguments = json.loads(call["function"].get("arguments") or "{}")
                    if not isinstance(arguments, dict):
                        raise ValueError("arguments must be an object")
                except ValueError as exc:
                    result = {"error": f"无法解析参数: {exc}"}
                else:
                    self.trace(f"  -> {name} {json.dumps(arguments, ensure_ascii=False)[:200]}")
                    result = self._execute(name, arguments)
                self._append({"role": "tool", "tool_call_id": call["id"], "content": self._encode(result)})
        return "（本轮工具调用次数已达上限，请缩小问题范围或继续提问。）"

    def reset(self):
        self.messages = [{"role": "system", "content": system_prompt()}]


def repl(agent: Agent) -> None:
    print("明日方舟参谋已就绪。输入问题开始，/reset 清空对话，/budget 查看刷图预算，/exit 退出。")
    while True:
        try:
            text = input("\n博士> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not text:
            continue
        if text in ("/exit", "/quit"):
            return
        if text == "/reset":
            agent.reset()
            print("已清空对话。")
            continue
        if text == "/budget":
            print(f"本次会话剩余刷图预算：{agent.farm_budget} 次")
            continue
        try:
            print("\n" + agent.ask(text))
        except RuntimeError as exc:
            print(f"[错误] {exc}")
