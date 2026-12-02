import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from maa_manager import agent, alternatives, gamedata, intel, knowledge, manager, native, progress, server


def skill(trigger):
    return {"levels": [{"skillType": trigger, "name": trigger}]}


def char(name, rarity, branch, *skills, profession="SNIPER"):
    return {
        "name": name, "rarity": f"TIER_{rarity}", "profession": profession, "subProfessionId": branch,
        "position": "RANGED", "isNotObtainable": False, "allSkillLvlup": [{}] * 6,
        "skills": [{"skillId": s, "unlockCond": {"phase": f"PHASE_{i}"}} for i, s in enumerate(skills)],
    }


CHARS = {
    "char_a": char("甲", 6, "fastshot", "a1", "a2", "a3"),
    "char_b": char("乙", 5, "fastshot", "b1", "b2"),
    "char_c": char("丙", 4, "fastshot", "c1"),
    "char_d": char("丁", 6, "lord", "d1", profession="WARRIOR"),
}
SKILLS = {"a1": skill("AUTO"), "a2": skill("MANUAL"), "a3": skill("AUTO"),
          "b1": skill("MANUAL"), "b2": skill("AUTO"), "c1": skill("AUTO"), "d1": skill("MANUAL")}


OPENED = {"status": "opened", "pending_reward": True, "errors": []}


class Isolated(unittest.TestCase):
    """Private state, resource and game data folders for every test."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        resource = root / "resource"
        resource.mkdir()
        battle = {k: {"name": v["name"], "profession": v["profession"]} for k, v in CHARS.items()}
        (resource / "battle_data.json").write_text(json.dumps({"chars": battle}))
        (resource / "stages.json").write_text("[]")
        env = patch.dict(os.environ, {"MAA_MANAGER_DIR": str(root / "state"),
                                      "MAA_RESOURCE_DIR": str(resource), "MAA_GAMEDATA_DIR": str(root)})
        env.start()
        self.addCleanup(env.stop)
        tables = patch.dict(gamedata._loaded, {"character_table": CHARS, "skill_table": SKILLS}, clear=True)
        tables.start()
        self.addCleanup(tables.stop)
        for name in ("MAA_BOX_FILE", "MAA_DEPOT_FILE", "MAA_SUBSTITUTIONS_FILE"):
            os.environ.pop(name, None)


class AlternativesTest(Isolated):
    def test_same_branch_closest_rarity_and_matching_trigger(self):
        content = {"stage_name": "main_01-07",
                   "opers": [{"name": "甲", "skill": 3, "requirements": {"skill_level": 10}}]}
        box = {"乙": {"id": "char_b", "elite": 2}, "丙": {"id": "char_c"}, "丁": {"id": "char_d"}}
        rules = alternatives.automatic_rules(content, box, Path(), CHARS, SKILLS)
        # 丙 is two rarities lower than the 6-star source, so only 乙 qualifies.
        self.assertEqual([r["replacement"]["name"] for r in rules], ["乙"])
        first = rules[0]["replacement"]
        # Source skill 3 is automatic; 乙's automatic skill is its second one.
        self.assertEqual((first["skill"], first["requirements"], first["role"]),
                         (2, {"elite": 1, "skill_level": 7}, "Sniper"))

    def test_manual_skill_maps_to_manual_skill(self):
        content = {"stage_name": "x", "opers": [{"name": "甲", "skill": 2}]}
        rules = alternatives.automatic_rules(content, {"乙": {"id": "char_b"}}, Path(), CHARS, SKILLS)
        self.assertEqual(rules[0]["replacement"]["skill"], 1)
        skill_less = {**CHARS, "char_e": char("戊", 6, "fastshot")}
        rules = alternatives.automatic_rules(content, {"戊": {"id": "char_e"}}, Path(), skill_less, SKILLS)
        self.assertEqual(rules, [])

    def test_owned_operator_needs_no_rule(self):
        content = {"stage_name": "x", "opers": [{"name": "甲", "skill": 1}]}
        self.assertEqual(alternatives.automatic_rules(content, {"甲": {}, "乙": {}}, Path(), CHARS), [])

    def test_under_trained_operator_is_replaced_and_script_rewritten(self):
        from maa_manager import planner

        spec = {"name": "甲", "skill": 3, "requirements": {"elite": 2}}
        content = {"stage_name": "x", "opers": [spec],
                   "actions": [{"type": "Deploy", "name": "甲"}, {"type": "Skill", "name": "甲"}]}
        box = {"甲": {"id": "char_a", "elite": 1}, "乙": {"id": "char_b", "elite": 2, "role": "Sniper"}}
        rules = alternatives.automatic_rules(content, box, Path(), CHARS, SKILLS)
        self.assertEqual([r["replacement"]["name"] for r in rules], ["乙"])
        self.assertIn("under-trained", rules[0]["reason"])
        plan = planner.plan_candidate(content, box, rules)
        self.assertEqual(plan["status"], "ready")
        self.assertEqual({a["name"] for a in plan["script"]["actions"]}, {"乙"})

    def test_unknown_skill_rank_can_be_assumed(self):
        from maa_manager import planner

        content = {"stage_name": "x", "actions": [{"type": "SpeedUp"}],
                   "opers": [{"name": "甲", "skill": 2, "requirements": {"skill_level": 7}}]}
        box = {"甲": {"elite": 2}}
        self.assertEqual(planner.plan_candidate(content, box, [])["status"], "blocked")
        plan = planner.plan_candidate(content, box, [], assume_skills=True)
        self.assertEqual((plan["status"], plan["gaps"]), ("ready", []))
        self.assertEqual(plan["assumptions"][0]["field"], "skill_level")


def record(*names, ident=7, stage_id="main_01-07"):
    actions = [{"type": "Deploy", "name": n, "location": [1, 1], "direction": "Left"} for n in names]
    content = {"stage_name": stage_id, "opers": [{"name": n, "skill": 1} for n in names],
               "actions": actions}
    return {"id": ident, "stage_id": stage_id, "stage_code": "1-7", "is_raid": False, "content": content,
            "views": 1}


class StageTest(Isolated):
    def test_single_absentee_is_borrowed_from_support(self):
        calls = []

        def run(task, params, timeout=None):
            calls.append((task, params))
            if task == "OperBox":
                return {"status": "completed", "data": [{"id": "char_b", "name": "乙", "elite": 0, "level": 1}]}
            return {"status": "completed", "data": {}}

        with patch.object(manager.copilots, "search", return_value=[record("甲", "乙")]), \
                patch.object(native, "run_task", side_effect=run), \
                patch.object(native, "open_stage", return_value=OPENED) as nav:
            blocked = manager.run_stage("1-7", 5, False, False, False, 0)
            result = manager.run_stage("1-7", 5, False, False, False, 0, allow_support=True)
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual((result["status"], result["battles"][0]["support"]), ("completed", "甲"))
        nav.assert_called_once_with("1-7")
        copilot = [p for t, p in calls if t == "Copilot"]
        self.assertEqual(len(copilot), 1)
        self.assertEqual(copilot[0]["support_unit_usage"], 1)

    def test_plan_reports_tiers(self):
        manager._save("box", {"乙": {"id": "char_b", "elite": 0, "level": 1}})
        with patch.object(manager.copilots, "search", return_value=[record("甲", "乙"), record("乙")]):
            plan = manager.plan_stage("1-7", allow_support=True)
        self.assertEqual([c["tier"] for c in plan["candidates"]], ["ready", "support"])


def plan(farm=(), native_plan=None, catalyst=False):
    return {"unavailable": {}, "estimate_notes": [], "farm": list(farm), "native_plan": native_plan,
            "manual": [], "needs_catalyst": catalyst}


def farm(short, open_now=True):
    return {"item": "30013", "name": "固源岩组", "short": short, "stage": "1-7", "open_now": open_now}


class TrainingTest(Isolated):
    def train(self, plans, outcomes, budget=10, catalyst=False):
        history = []
        with patch.object(manager, "cultivation_plan", side_effect=plans), \
                patch.object(manager, "scan_depot", return_value={}), \
                patch.object(native, "run_task", side_effect=outcomes) as run:
            step, used = manager._train("甲", {"elite": 2}, {}, budget, history, catalyst)
        return step, used, history, run

    def test_farm_in_batches_then_promote(self):
        success = {"status": "completed", "data": {"details": [{"name": "甲", "result": "Success"}]}}
        step, used, history, run = self.train(
            [plan([farm(3)]), plan([farm(1)]), plan(native_plan={"name": "甲", "elite": 2})],
            [{"status": "completed", "data": {"times": 2}}, {"status": "completed", "data": {"times": 1}},
             success])
        self.assertEqual((step["status"], used), ("completed", 3))
        self.assertEqual(run.call_args_list[0].args, ("Fight", {"stage": "1-7", "times": 5, "medicine": 0, "stone": 0}))
        self.assertEqual([h["operation"] for h in history], ["farm", "farm", "train"])

    def test_stops_without_progress_closed_stage_and_consent(self):
        step, *_ = self.train([plan([farm(3)])], [{"status": "completed", "data": {"times": 0}}])
        self.assertEqual(step["status"], "out_of_sanity")
        self.assertIn("ask_user", step)
        step, _, _, run = self.train([plan([farm(3)])], [{"status": "completed", "data": {"times": 0}}])
        self.assertEqual(run.call_args.args[1]["stone"], 0)
        step, *_ = self.train([plan([farm(3)]), plan([farm(3)])], [{"status": "completed", "data": {"times": 5}}])
        self.assertEqual(step["status"], "no_observed_drop")
        step, *_ = self.train([plan([farm(3, open_now=False)])], [])
        self.assertEqual(step["status"], "stages_closed_today")
        step, _, _, run = self.train([plan(native_plan={"name": "甲", "elite": 2}, catalyst=True)], [])
        self.assertEqual(step["status"], "needs_consent")
        run.assert_not_called()

    def test_consented_catalyst_is_not_a_blocker(self):
        promotion = plan(native_plan={"name": "甲", "elite": 2}, catalyst=True)
        promotion["unavailable"] = {"32001": 4}
        success = {"status": "completed", "data": {"details": [{"result": "Success"}]}}
        step, *_ = self.train([promotion], [success], catalyst=True)
        self.assertEqual(step["status"], "completed")
        promotion["unavailable"] = {"32001": 4, "31013": 1}
        step, *_ = self.train([promotion], [], catalyst=True)
        self.assertEqual(step["status"], "unavailable_material")

    def test_native_failure_is_classified(self):
        busy = {"status": "completed", "data": {"details": [{"result": "Skipped",
                                                             "result_detail": "TrainingRoomBusy"}]}}
        step, *_ = self.train([plan(native_plan={"name": "甲", "skill_mastery": [0, 0, 1]})], [busy])
        self.assertEqual(step["status"], "training_room_busy")

    def test_request_id_prevents_spending_twice(self):
        work = unittest.mock.Mock(return_value={"status": "completed"})
        arguments = {"farm_runs": 1}
        self.assertEqual(manager.once("r1", "x", arguments, work), {"status": "completed"})
        self.assertEqual(manager.once("r1", "x", arguments, work), {"status": "completed"})
        work.assert_called_once()
        with self.assertRaisesRegex(ValueError, "different"):
            manager.once("r1", "x", {"farm_runs": 2}, work)


class NativeTest(unittest.TestCase):
    def test_originite_is_never_spent(self):
        with self.assertRaisesRegex(native.MaaError, "源石"):
            native.run_task("Fight", {"stage": "1-7", "stone": 1})
        self.assertEqual(native._no_originite("Fight", {"stage": "1-7"}),
                         {"stage": "1-7", "stone": 0, "medicine": 0})

    def test_sanity_prompt_and_potions_are_detected(self):
        def started(*names):
            return [(native.SUB_TASK_START, {"subtask": "ProcessTask", "details": {"task": n}}) for n in names]

        empty = native.summarize("Copilot", started("BattleStartPre", "Copilot@UseStone", "CloseStonePage"))
        self.assertEqual((empty["data"]["outcome"], empty["data"]["potions_used"]), ("out_of_sanity", 0))
        potion = native.summarize("Copilot", started("BattleStartPre@UseMedicine", "MedicineConfirm",
                                                    "Copilot@EndOfAction", "Copilot@StageDrops-Stars-3"))
        self.assertEqual((potion["data"]["outcome"], potion["data"]["potions_used"]), ("three_stars", 1))

    def test_battle_outcome_from_pipeline_steps(self):
        def started(*names):
            return [(native.SUB_TASK_START, {"subtask": "ProcessTask", "details": {"task": n}}) for n in names]

        win = started("Copilot@WaitUntilEndOfAction", "Copilot@EndOfAction", "Copilot@StageDrops-Stars-3")
        self.assertEqual(native.summarize("Copilot", win)["data"]["outcome"], "three_stars")
        loss = started("Copilot@FightMissionFailed", "Copilot@EndOfAction")
        self.assertEqual(native.summarize("Copilot", loss)["data"]["outcome"], "failed")
        two = started("Copilot@EndOfAction")
        self.assertEqual(native.summarize("Copilot", two)["data"]["outcome"], "not_three_stars")

    def test_summarize_callbacks(self):
        events = [
            (native.SUB_TASK_EXTRA_INFO, {"what": "DepotInfo", "details": {"done": True, "data": '{"30013": 4}'}}),
            (native.TASK_CHAIN_COMPLETED, {"taskchain": "Depot"}),
        ]
        self.assertEqual(native.summarize("Depot", events)["data"], {"30013": 4})
        events = [(native.SUB_TASK_EXTRA_INFO, {"what": "OperProgressDetail", "details": {"name": "甲"}}),
                  (native.TASK_CHAIN_ERROR, {"taskchain": "OperProgress"})]
        result = native.summarize("OperProgress", events)
        self.assertEqual((result["status"], result["data"]["details"]), ("error", [{"name": "甲"}]))


def stage(code, kind="MAIN", requires=(), originite=True, story=False):
    rewards = [{"id": "4002", "dropType": "COMPLETE"}] if originite else []
    return {"code": code, "stageType": kind, "apCost": 6, "isStoryOnly": story, "name": code,
            "unlockCondition": [{"stageId": s, "completeState": c} for s, c in requires],
            "stageDropInfo": {"displayDetailRewards": rewards}}


STAGES = {"stages": {
    "main_01-01": stage("1-1", requires=[("tr_01", "PASS")]),
    "main_01-02": stage("1-2", requires=[("main_01-01", "PASS")]),
    "main_01-03": stage("1-3", requires=[("main_01-02", "PASS")]),
    "main_01-01#f#": stage("1-1", requires=[("main_01-03", "PASS"), ("main_01-01", "COMPLETE")]),
    "sub_01-01": stage("S1-1", requires=[("main_01-02", "PASS")]),
    "tough_01-01": stage("1-1", requires=[("main_01-03", "PASS")]),
    "main_01-04": stage("1-4", story=True),
    "act1_01": stage("AC-1"),
}}


class ProgressTest(Isolated):
    def setUp(self):
        super().setUp()
        tables = patch.dict(gamedata._loaded, {"stage_table": STAGES})
        tables.start()
        self.addCleanup(tables.stop)

    def test_universe_order_and_unlocks(self):
        plan = progress.pending(10)
        self.assertEqual(plan["originite_available"], 5)
        self.assertEqual([(r["code"], r["unlocked"]) for r in plan["next"]][:2], [("1-1", True), ("1-2", False)])
        self.assertEqual(progress.universe()["tough_01-01"]["nav"], "1-1-HARD")
        progress.declare({"main": "1-2"})
        self.assertEqual(progress.next_stage()["stage_id"], "main_01-03")
        self.assertEqual(progress.next_stage({"main_01-03"})["stage_id"], "sub_01-01")
        progress.record("main_01-03", "three_stars")
        self.assertEqual(progress.next_stage({"sub_01-01"})["stage_id"], "main_01-01#f#")
        with self.assertRaisesRegex(ValueError, "找不到"):
            progress.declare({"main": "9-9"})

    def test_push_records_clears_and_skips_unplayable(self):
        def clear(stage_id, *args, **kwargs):
            if stage_id == "main_01-02":
                return {"status": "blocked", "gaps": [{"operator": "甲"}], "battles": []}
            progress.record(stage_id, "three_stars")
            return {"status": "completed", "outcome": "three_stars", "id": 1,
                    "battles": [{"outcome": "three_stars"}]}

        opened = {"status": "opened", "stars": 0, "pending_reward": True, "errors": []}
        with patch.object(manager, "_roster", return_value={}), \
                patch.object(native, "open_stage", return_value=opened), \
                patch.object(manager, "run_stage", side_effect=clear) as run:
            result = manager.push(10, 1000)
        self.assertEqual([c.args[0] for c in run.call_args_list], ["main_01-01", "main_01-02"])
        self.assertEqual((result["status"], result["originite_earned"]), ("nothing_pending", 1))
        with patch.object(manager, "_roster", return_value={}), \
                patch.object(native, "open_stage", return_value=opened), \
                patch.object(manager, "run_stage", side_effect=clear):
            self.assertEqual(manager.push(10, 0)["status"], "sanity_budget_reached")

    def test_push_skips_stages_that_already_have_three_stars(self):
        def opened(nav):
            return {"status": "opened", "pending_reward": nav not in ("1-1", "1-2"), "errors": []}

        with patch.object(manager, "_roster", return_value={}), \
                patch.object(native, "open_stage", side_effect=opened), \
                patch.object(manager, "run_stage", return_value={"status": "blocked", "battles": []}) as run:
            result = manager.push(1, 1000)
        self.assertEqual(result["already_three_stars"], ["主线 1-1", "主线 1-2"])
        self.assertEqual(run.call_args_list[0].args[0], "main_01-03")
        self.assertIn("main_01-02", progress.load()["cleared"])

    def test_push_stops_and_asks_when_sanity_runs_out(self):
        opened = {"status": "opened", "stars": 0, "pending_reward": True, "errors": []}
        empty = {"status": "out_of_sanity", "outcome": "out_of_sanity", "ask_user": "...",
                 "battles": [{"outcome": "out_of_sanity", "potions_used": 0}]}
        with patch.object(manager, "_roster", return_value={}), \
                patch.object(native, "open_stage", return_value=opened), \
                patch.object(manager, "run_stage", return_value=empty) as run:
            result = manager.push(10, 1000)
        run.assert_called_once()
        self.assertEqual(result["status"], "out_of_sanity")
        self.assertIn("理智药", result["ask_user"])
        self.assertIn("不会用源石", result["ask_user"])

    def test_defeat_tries_next_script(self):
        outcomes = iter(["failed", "three_stars"])

        def run(task, params, timeout=None):
            return {"status": "completed", "data": {"outcome": next(outcomes)}}

        manager._save("box", {"甲": {"id": "char_a"}})
        scripts = [record("甲", ident=1, stage_id="main_01-01"), record("甲", ident=2, stage_id="main_01-01")]
        with patch.object(manager.copilots, "search", return_value=scripts), \
                patch.object(native, "run_task", side_effect=run), \
                patch.object(native, "open_stage", return_value=OPENED):
            result = manager.run_stage("main_01-01", 5, False, False, False, 0, box={"甲": {}})
        self.assertEqual([b["outcome"] for b in result["battles"]], ["failed", "three_stars"])
        self.assertIn("main_01-01", progress.load()["cleared"])


class RecordsTest(Isolated):
    def setUp(self):
        super().setUp()
        items = {"30013": {"name": "固源岩组"}, "2004": {"name": "高级作战记录"}, "4006": {"name": "采购凭证"},
                 "ap_supply_lt_100": {"name": "应急理智顶液", "itemType": "AP_SUPPLY"}}
        tables = patch.dict(gamedata._loaded, {"item_table": {"items": items}})
        tables.start()
        self.addCleanup(tables.stop)

    def test_depot_history_changes_and_trend(self):
        manager._save("depot", {"30013": 10, "2004": 5, "ap_supply_lt_100": 2})
        manager._save("depot", {"30013": 4, "2004": 5, "4006": 90, "ap_supply_lt_100": 2})
        view = knowledge.depot_view("固源", "固源岩组")
        key = view["key_resources"]
        self.assertEqual((key["龙门币"], key["采购凭证"]), ("未识别", 90))
        self.assertEqual((key["经验（作战记录折算）"], key["理智药（合计）"]), (10000, 2))
        self.assertEqual(view["matches"], {"固源岩组": 4})
        self.assertEqual(view["since_previous_scan"]["changes"], {"固源岩组": -6, "采购凭证": 90})
        self.assertEqual([p["value"] for p in view["trend"]["points"]], [10, 4])

    def test_box_history_ignores_manual_edits(self):
        manager._save("box", {"甲": {"elite": 1, "level": 50, "potential": 1}})
        manager._save("box", {"甲": {"elite": 2, "level": 1, "potential": 1},
                              "乙": {"elite": 0, "level": 1, "potential": 1}})
        manager._save("box", {"甲": {"elite": 2, "level": 1, "potential": 1, "skill_level": 7}}, history=False)
        summary = knowledge.box_summary()
        changes = {c["operator"]: c for c in summary["since_previous_scan"]["changes"]}
        self.assertEqual(changes["甲"]["fields"], {"elite": [1, 2], "level": [50, 1]})
        self.assertEqual(changes["乙"]["change"], "new")
        self.assertEqual(knowledge.box_summary("甲")["record"]["skill_level"], 7)

    def test_training_results_are_persisted(self):
        manager._save("box", {"甲": {"elite": 1, "level": 70, "skills": {"3": 7}}})
        outcome = {"data": {"details": [
            {"name": "甲", "result": "Success", "result_detail": "Completed", "elite": 2},
            {"name": "甲", "result": "Success", "result_detail": "Completed", "skill_level": 7},
            {"name": "甲", "result": "Success", "result_detail": "PrerequisiteTraining", "skill_mastery": [0, 0, 3]},
            {"name": "甲", "result": "Success", "result_detail": "Completed", "skill_mastery": [1, 0, 0]},
        ]}}
        manager._persist_training(outcome)
        record = json.loads((gamedata.state_dir() / "box.json").read_bytes())["甲"]
        self.assertEqual((record["elite"], record["level"], record["skill_level"]), (2, 1, 7))
        # The started mastery 3 is not proven; the completed mastery 1 of skill 1 is.
        self.assertEqual(record["skills"], {"3": 7, "1": 8})


class IntelTest(Isolated):
    def test_server_day_and_weekly_opening(self):
        wednesday = dt.datetime(2026, 12, 2, 3, 59, tzinfo=intel.CN)
        self.assertEqual(intel.game_day(wednesday), 2)
        self.assertEqual(intel.game_day(wednesday + dt.timedelta(minutes=1)), 3)
        zone = {"weeklyAdditionInfo": {"weekly_9": {"daysOfWeek": [2, 4, 6, 7]}}, "zones": {}}
        with patch.dict(gamedata._loaded, {"zone_table": zone}):
            stage = {"zoneId": "weekly_9"}
            self.assertTrue(intel.stage_open(stage, wednesday))
            self.assertFalse(intel.stage_open(stage, wednesday + dt.timedelta(hours=1)))


class KnowledgeTest(unittest.TestCase):
    def test_config_file_fills_missing_environment(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"MAA_MANAGER_DIR": folder,
                                                                           "MAA_TOUCH_MODE": "adb"}):
            Path(folder, "config.env").write_text(
                "# comment\nMAA_ADB_ADDRESS='127.0.0.1:16384'\nMAA_TOUCH_MODE=maatouch\nDEEPSEEK_API_KEY=\n")
            os.environ.pop("MAA_ADB_ADDRESS", None)
            os.environ.pop("DEEPSEEK_API_KEY", None)
            gamedata.load_config()
            self.assertEqual(os.environ["MAA_ADB_ADDRESS"], "127.0.0.1:16384")
            self.assertEqual(os.environ["MAA_TOUCH_MODE"], "adb")
            self.assertNotIn("DEEPSEEK_API_KEY", os.environ)

    def test_render_templates(self):
        board = [{"key": "attack@atk_scale", "value": 1.1}, {"key": "times", "value": 5.0}]
        text = "<@ba.vup>{times}</>连射，攻击力提升至{attack@atk_scale:0%}，减少{-times}"
        self.assertEqual(knowledge.render(text, board), "5连射，攻击力提升至110%，减少-5")

    def test_guide_search(self):
        sections = knowledge.guide("专精")
        self.assertTrue(sections and "专精" in sections[0]["text"])
        self.assertGreater(len(knowledge.guide()), 10)


def reply(content="", calls=None, reasoning="思考"):
    message = {"role": "assistant", "content": content, "reasoning_content": reasoning}
    if calls:
        message["tool_calls"] = [{"id": f"c{i}", "type": "function",
                                  "function": {"name": n, "arguments": json.dumps(a)}}
                                 for i, (n, a) in enumerate(calls)]
    return {"choices": [{"message": message, "finish_reason": "stop"}]}


class AgentTest(Isolated):
    def make(self, replies, approve=agent.deny_all, budget=10):
        bot = agent.Agent(approve=approve, farm_budget=budget, trace=lambda _: None)
        complete = patch.object(bot, "_complete", side_effect=replies)
        complete.start()
        self.addCleanup(complete.stop)
        return bot

    def test_tool_loop_passes_reasoning_back(self):
        bot = self.make([reply(calls=[("strategy_guide", {"query": "替代"})]), reply("结论")])
        self.assertEqual(bot.ask("怎么替代？"), "结论")
        assistant, tool = bot.messages[2], bot.messages[3]
        self.assertEqual(assistant["reasoning_content"], "思考")
        self.assertIn("同分支", tool["content"])

    def test_spending_needs_approval_and_budget(self):
        calls = [("cultivate", {"operator": "甲", "elite": 2, "farm_runs": 50}),
                 ("cultivate", {"operator": "甲", "elite": 2, "farm_runs": 5})]
        bot = self.make([reply(calls=calls), reply("好")])
        with patch.object(server, "call") as call:
            bot.ask("精二甲")
        call.assert_not_called()
        results = [json.loads(m["content"]) for m in bot.messages if m["role"] == "tool"]
        self.assertIn("预算", results[0]["error"])
        self.assertEqual(results[1]["status"], "denied_by_user")

    def test_unattended_agent_cannot_use_potions(self):
        bot = self.make([reply(calls=[("push_stages", {"sanity_potions": 2})]), reply("好")],
                        approve=agent.approve_all)
        with patch.object(server, "call") as call:
            bot.ask("继续推图")
        call.assert_not_called()
        self.assertIn("理智药", json.loads(bot.messages[3]["content"])["error"])

    def test_approved_spending_reduces_budget(self):
        bot = self.make([reply(calls=[("cultivate", {"operator": "甲", "farm_runs": 5})]), reply("完成")],
                        approve=agent.approve_all)
        with patch.object(server, "call", return_value={"status": "completed", "farm_runs": 4}) as call:
            bot.ask("练甲")
        self.assertTrue(call.call_args.args[1]["request_id"].startswith("cultivate-"))
        self.assertEqual(bot.farm_budget, 6)


if __name__ == "__main__":
    unittest.main()
