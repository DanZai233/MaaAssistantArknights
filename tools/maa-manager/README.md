# maa-manager：明日方舟参谋 Agent + MCP 服务

在 MAA（MaaAssistantArknights）之上实现的「懂明日方舟的自动化管理助手」：

- **按关卡自动找作业**：从作业站精确搜索（内部关卡 ID + 难度），用你的 Box 逐份校验，自动选出最适合的一份。
- **角色不齐时的处理**：同分支的上位或下位替代（会匹配技能的触发方式），或只缺一人时借助战。
- **练度不够时自动养成**：算出材料、经验、龙门币缺口，扣除仓库存量、用加工站合成，再去今天开放、理智效率最高的关卡刷取，最后由 MaaCore 完成精英化、技能升级和专精。
- **明日方舟专用 Agent**（DeepSeek）：内置资深玩家的人设、攻略手册、官方数据解读、实时情报和长期记忆，先查证、再给策略、最后调用工具执行。
- **MCP 服务**：以上能力全部以 MCP 工具的形式开放，Claude、Cursor 等任意 MCP 客户端都可以直接使用。

## MAA 项目与关联资源

| 组成 | 作用 |
| --- | --- |
| `src/MaaCore` | C++ 核心：截图识别（OpenCV、PaddleOCR、ONNX），通过 adb 操作模拟器，执行任务链（Fight、Copilot、OperBox、Depot、OperProgress 等）。对外提供 C API（`AsstCreateEx`、`AsstAppendTask` 等）。 |
| `resource/` | 任务定义 `tasks.json`、模板图、OCR 模型、关卡数据 `stages.json`、干员数据 `battle_data.json`、地图格子 `Arknights-Tile-Pos`。 |
| `src/MaaWpfGui`、`MaaMacGui`、`maa-cli` | 各平台的前端，都调用 MaaCore。 |
| `src/Python` | 官方 Python ctypes 绑定示例。 |
| 作业站 prts.plus | 自动战斗作业（Copilot JSON）的发布与检索。 |
| 企鹅物流 penguin-stats | 掉率统计。MAA 会上报掉落，本工具用它计算理智效率。 |
| ArknightsGameData | 官方数据表，例如 character、skill、uniequip、item、building、zone。 |
| api.maa.plus | 活动关卡与资源更新信息。 |

MAA 现成的能力：干员识别（OperBox，读取精英化、等级、潜能）、仓库识别（Depot）、干员培养（OperProgress，负责精英化、技能升级、专精，并能自动合成材料）、抄作业（Copilot，支持自动编队和助战）、刷图（Fight）。本工具在这些能力之上，补齐了"选作业、做判断、做规划"的大脑。

## 架构

```text
           DeepSeek ─┐                       ┌─ Claude / Cursor / 任意 MCP 客户端
                     ▼                       ▼
              agent.py（参谋 Agent）    server.py（stdio MCP，24 个工具 + strategist prompt）
                     └──────────┬────────────┘
   knowledge.py  intel.py  memory.py │ manager.py ── copilots.py（作业站）
   官方数据解读   实时情报   长期记忆   │    │          planner.py（Box 校验、编队分配、改写作业）
   knowledge/*.md 攻略手册               │    │          alternatives.py（同分支替代）
                                        │    │          cultivation.py（材料、合成、路线）
                                        │    └──────── native.py ── ctypes ── libMaaCore ── adb ── 模拟器
```

## 安装

```bash
cd tools/maa-manager
python3.12 -m venv .venv && .venv/bin/pip install -e .
export DEEPSEEK_API_KEY=sk-...        # Agent、联网搜索、模型选作业需要
```

首次使用时会把固定版本的官方数据表下载到 `~/.maa-box-manager/`。也可以用 `MAA_GAMEDATA_DIR` 指向一个已经下载好的目录。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `MAA_CORE_DIR` | `/Applications/MAA.app/Contents/Frameworks` | libMaaCore 所在目录 |
| `MAA_RESOURCE_DIR` | `/Applications/MAA.app/Contents/Resources/resource` | MAA 资源目录 |
| `MAA_ADB_PATH` | 自动探测（BlueStacks、MuMu、PATH） | adb 路径 |
| `MAA_ADB_ADDRESS` | `127.0.0.1:5555` | 模拟器地址 |
| `MAA_TOUCH_MODE` | `maatouch` | `minitouch`、`maatouch` 或 `adb` |
| `MAA_MANAGER_DIR` | `~/.maa-box-manager` | 缓存、记忆、运行记录、MaaCore 日志 |
| `DEEPSEEK_MODEL` | `deepseek-flash` | Agent 使用的模型 |

## 使用

```bash
maa-manager agent                      # 交互式对话
maa-manager agent -p "帮我看看 1-7 能不能抄作业，不行的话给个养成方案"
maa-manager agent --farm-budget 20     # 限制本次会话最多刷 20 次
maa-manager tools                      # 列出全部工具
maa-manager tool plan_stage '{"stage":"1-7","allow_support":true}'
maa-manager tool cultivation_plan '{"operator":"能天使","elite":2,"skill_level":7}'
maa-manager serve                      # stdio MCP 服务
```

在 MCP 客户端中的配置示例：

```json
{
  "mcpServers": {
    "arknights": {
      "command": "/path/to/tools/maa-manager/.venv/bin/maa-manager",
      "args": ["serve"],
      "env": { "MAA_ADB_ADDRESS": "127.0.0.1:5555", "DEEPSEEK_API_KEY": "sk-..." }
    }
  }
}
```

## 工具一览

| 类别 | 工具 |
| --- | --- |
| 知识（只读） | `operator_info`、`branch_peers`、`item_info`、`stage_info`、`strategy_guide` |
| 情报（只读） | `today_info`、`farm_options`、`events`、`announcements`、`announcement`、`web_search`、`web_fetch` |
| 记忆 | `recall`、`remember`、`forget` |
| Box 与规划 | `get_box`、`scan_box`、`scan_depot`、`set_operator_detail`、`search_copilots`、`plan_stage`、`cultivation_plan` |
| 执行（消耗资源） | `cultivate`、`run_stage` |

作业候选分为五档：`ready`、`support`（只缺一人，可借助战）、`trainable`（MaaCore 能练上去）、`needs_manual_level`（还要手动升级）、`blocked`。没有编队的"挂机"作业依赖游戏内现有编队，无法用 Box 校验，因此一律归为 blocked。

## 安全机制

- **审批**：`cultivate` 和 `run_stage` 会消耗理智和材料。Agent 调用前会请求你确认（非交互模式下默认拒绝，`--yes` 表示自动批准）。
- **预算**：每次会话有刷图次数上限，单次调用也必须声明 `farm_runs`。
- **幂等**：`request_id` 相同的请求只执行一次，传输超时后重试也不会重复消耗。
- **采购凭证**：5、6 星精二可能需要用采购凭证购买芯片助剂，必须同时设置 `allow_catalyst`，并且玩家已在记忆里明确授权。
- **不碰付费资源**：默认不使用理智药和源石。
- **刷图止损**：关卡今天不开放、一批刷完缺口没有减少、理智不足时都会自动停止并汇报。
- **设备锁**：同一时间只允许一个设备操作。

## 已知限制

- OperBox 只能识别精英化、等级和潜能。技能等级、专精和模组需要玩家告诉 Agent，再用 `set_operator_detail` 记录；否则材料只能按最坏情况估算，也不会自动刷图。
- MaaCore 不支持在当前精英阶段内单独升到指定等级，这类需求会以 `manual` 的形式返回。精英化前，MaaCore 会自动把当前阶段升满。
- 推断替代默认关闭（`allow_inferred`）。替代只保证分支、位置和技能触发方式一致，干员的独特机制可能无法复现。
- 自动刷图只选择 MaaCore 能直接导航的关卡（主线、支线、资源关、芯片关）。活动关的掉落会在 `events` 中展示，供参考。
