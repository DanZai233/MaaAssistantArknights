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
              agent.py（参谋 Agent）    server.py（stdio MCP，28 个工具 + strategist prompt）
                     └──────────┬────────────┘
   knowledge.py  intel.py  memory.py │ manager.py ── copilots.py（作业站）
   官方数据解读   实时情报   长期记忆   │    │          planner.py（Box 校验、编队分配、改写作业）
   knowledge/*.md 攻略手册               │    │          alternatives.py（同分支替代）
                                        │    │          cultivation.py（材料、合成、路线）
                                        │    └──────── native.py ── ctypes ── libMaaCore ── adb ── 模拟器
```

## 安装

> **完整说明书：[docs/使用说明.md](docs/使用说明.md)**（安装、首次试跑、各场景用法、状态含义、常见问题、卸载）

```bash
cd tools/maa-manager
./install.sh             # 自动寻找 Python 3.11+，创建 .venv，生成 ~/.maa-box-manager/config.env
./install.sh --codex     # 同时注册到 Codex：MCP 服务 arknights + skill arknights-strategist
./install.sh --claude    # 同时注册到 Claude Code
.venv/bin/maa-manager doctor --connect --fetch   # 自检，并下载官方数据表
```

配置写在 `~/.maa-box-manager/config.env` 中（由 Codex 或 Claude 启动的 MCP 服务拿不到 shell 里 export 的环境变量）。真实环境变量优先于配置文件。

**Skill**：`skill/arknights-strategist/` 是给 Codex 或 Claude 使用的 skill，描述了何时触发、工作流程、工具表和安全规则。安装脚本会把其中的 `{{MAA_MANAGER}}` 替换为本机路径，并把攻略手册和使用说明复制到 `references/`。

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `MAA_CORE_DIR` | `/Applications/MAA.app/Contents/Frameworks` | libMaaCore 所在目录 |
| `MAA_RESOURCE_DIR` | `/Applications/MAA.app/Contents/Resources/resource` | MAA 资源目录 |
| `MAA_ADB_PATH` | 自动探测（BlueStacks、MuMu、PATH） | adb 路径 |
| `MAA_ADB_ADDRESS` | `127.0.0.1:5555` | 模拟器地址 |
| `MAA_TOUCH_MODE` | `maatouch` | `minitouch`、`maatouch` 或 `adb` |
| `DEEPSEEK_API_KEY` | 无 | Agent、联网搜索、模型选作业 |
| `DEEPSEEK_MODEL` | `deepseek-flash` | Agent 使用的模型 |
| `MAA_MANAGER_DIR` | `~/.maa-box-manager` | 状态目录（只能通过环境变量设置） |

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
| 库存与练度记录 | `get_box`、`get_depot`（读记录，含历史变化）、`scan_box`、`scan_depot`（用 MAA 识别）、`set_operator_detail` |
| 规划 | `search_copilots`、`plan_stage`、`cultivation_plan` |
| 执行（消耗资源） | `cultivate`、`run_stage`、`push_stages` |
| 推图进度 | `push_plan`、`declare_progress` |

作业候选分为五档：`ready`、`support`（只缺一人，可借助战）、`trainable`（MaaCore 能练上去）、`needs_manual_level`（还要手动升级）、`blocked`。没有编队的"挂机"作业依赖游戏内现有编队，无法用 Box 校验，因此一律归为 blocked。

## 推图攒源石

主线、突袭、支线（S 关）、磨难和险地的每个关卡，**首次三星通关**都奖励源石（数据来自官方 stage_table 的 COMPLETE 奖励）。`push` 会按解锁顺序自动推进：

1. 导航：用 MaaCore Fight 的关卡导航进入关卡详情页。未三星的关卡无法代理，Fight 会停在"代理指挥"这一步，此时立即停止，交给 Copilot。
2. 选作业：在作业站搜索该关卡，用 Box 校验，优先 ready，其次借助战。
3. 作战：Copilot 自动编队并执行作业，根据流水线中的 `StageDrops-Stars`（三星）和 `FightMissionFailed`（失败）判定结果。
4. 三星通关后记入进度；失败则换一份作业再试；没有可用作业的关卡跳过，依赖它的后续关卡保持锁定。
5. 达到关卡数或理智预算、没有可推的关卡，或者连续两次导航失败时停止。不使用理智药和源石。

```bash
maa-manager push --plan                          # 还剩多少源石、哪些关现在能打
maa-manager tool declare_progress '{"main":"9-19","raid":"3-8","sub":"S4-10"}'   # 告诉它你三星推到哪了
maa-manager push --stages 10 --sanity 150        # 开始推图
maa-manager agent -p "帮我推还没三星的图攒源石，理智最多用 150"
```

不声明进度也可以运行，但已经三星的关卡会被重复打一遍（浪费理智，不会出错）。之后每次三星通关都会自动记录。

## 和 MAA 图形界面的关系

- MAA 图形界面里**没有**大模型配置。本工具不改动 MAA，而是直接加载 MAA.app 里的同一个 MaaCore 来操作模拟器，所以 MAA 的识别能力和更新都可以沿用。
- **不要同时运行**：本工具运行时，不要在 MAA 图形界面里点"开始"，两者会争抢同一台模拟器。日常（基建、招募、刷理智）可以继续交给 MAA 图形界面，推图、抄作业和养成交给本工具。
- 定时运行（macOS launchd）：把下面的配置保存为 `~/Library/LaunchAgents/com.maa.push.plist`，再执行 `launchctl load` 加载，每天 05:30 推一次图。

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.maa.push</string>
  <key>ProgramArguments</key><array>
    <string>/path/to/.venv/bin/maa-manager</string><string>push</string>
    <string>--stages</string><string>8</string><string>--sanity</string><string>120</string>
  </array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>5</integer><key>Minute</key><integer>30</integer></dict>
  <key>StandardOutPath</key><string>/tmp/maa-push.log</string>
</dict></plist>
```

## 安全机制

- **审批**：`cultivate` 和 `run_stage` 会消耗理智和材料。Agent 调用前会请求你确认（非交互模式下默认拒绝，`--yes` 表示自动批准）。
- **预算**：每次会话有刷图次数上限，单次调用也必须声明 `farm_runs`。
- **幂等**：`request_id` 相同的请求只执行一次，传输超时后重试也不会重复消耗。
- **采购凭证**：5、6 星精二可能需要用采购凭证购买芯片助剂，必须同时设置 `allow_catalyst`，并且玩家已在记忆里明确授权。
- **理智规则**：任何情况下都不用源石恢复理智（`native` 层拒绝带 `stone` 的任务）。理智不足时停止并返回 `out_of_sanity`，由玩家选择用理智药（`sanity_potions`）或等待。
- **刷图止损**：关卡今天不开放、一批刷完缺口没有减少、理智不足时都会自动停止并汇报。
- **设备锁**：同一时间只允许一个设备操作。

## 已知限制

- OperBox 只能识别精英化、等级和潜能。技能等级、专精和模组需要玩家告诉 Agent，再用 `set_operator_detail` 记录；否则材料只能按最坏情况估算，也不会自动刷图。
- MaaCore 不支持在当前精英阶段内单独升到指定等级，这类需求会以 `manual` 的形式返回。精英化前，MaaCore 会自动把当前阶段升满。
- 推断替代默认关闭（`allow_inferred`）。替代只保证分支、位置和技能触发方式一致，干员的独特机制可能无法复现。
- 自动刷图只选择 MaaCore 能直接导航的关卡（主线、支线、资源关、芯片关）。活动关的掉落会在 `events` 中展示，供参考。
- 推图目前覆盖主线、突袭、S 关、磨难和险地。活动关卡、剧情关（ST，只需看剧情）和 17 章以后的六星挑战没有 MaaCore 导航支持，需要手动完成。
- 练度补齐：森空岛接口能返回技能等级、专精和模组，但登录需要伪造数美风控设备指纹，存在账号风险，所以不接入。也可以逐个打开干员页做 OCR，但成本较高，目前没有实现。
