import copy
import unittest

from maa_manager.planner import plan_candidate


def oper(name, skill=1, **requirements):
    return dict(name=name, skill=skill, requirements=requirements)


def copilot(opers=None, groups=None, actions=None):
    return dict(
        stage_name="main_01-07",
        opers=opers or [],
        groups=groups or [],
        actions=actions or [{"type": "SpeedUp"}],
    )


class PlannerTests(unittest.TestCase):
    def test_assignment_searches_across_overlapping_groups(self):
        memberships = [["A", "B"], ["B", "C"], ["A"]]
        groups = [
            {"name": f"group{i}", "opers": [oper(name) for name in names]}
            for i, names in enumerate(memberships)
        ]
        script = copilot(groups=groups, actions=[dict(name="group1")])
        plan = plan_candidate(script, {name: {} for name in "ABC"}, [])
        self.assertEqual(plan["status"], "ready")
        self.assertEqual([a["name"] for a in plan["assignments"]], ["B", "C", "A"])
        self.assertEqual(plan["script"]["groups"][0]["opers"][0]["name"], "B")
        self.assertEqual(plan["script"]["actions"], script["actions"])
        self.assertEqual(len(script["groups"][0]["opers"]), 2)

    def test_exact_operator_may_not_fill_second_slot(self):
        script = copilot([oper("A")], [{"name": "G", "opers": [oper("A")]}])
        plan = plan_candidate(script, {"A": {}}, [])
        self.assertEqual(plan["status"], "blocked")
        self.assertEqual(plan["gaps"][0]["kind"], "conflict")
        self.assertNotIn("script", plan)

    def test_unowned_is_blocked(self):
        plan = plan_candidate(copilot([oper("A")]), {}, [])
        self.assertEqual(plan["gaps"][0]["kind"], "missing")

    def test_substitution_rewrites_deploy_skill_and_retreat_together(self):
        actions = [
            {"type": t, "name": "A", "role": "warrior"}
            for t in ["Deploy", "SkillUsage", "Skill", "Retreat"]
        ]
        script = copilot(
            [dict(oper("A", 2, elite=1, module=3), skill_times=2, skill_usage=2)],
            actions=actions,
        )
        unchanged = copy.deepcopy(script)
        rule = dict(
            stage_name="main_01-07",
            source="A",
            source_skill=2,
            replacement=dict(oper("B", 1, elite=0), role="tank"),
        )
        box = {"B": {"elite": 0, "role": "tank"}}
        plan = plan_candidate(script, box, [rule])
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(plan["assignments"][0]["source"], "substitution")
        actual = plan["script"]["opers"][0]
        self.assertEqual(
            (actual["name"], actual["skill"], actual["skill_times"]), ("B", 1, 2)
        )
        self.assertNotIn("module", actual["requirements"])
        self.assertTrue(
            all(
                a["name"] == "B" and a["role"] == "tank"
                for a in plan["script"]["actions"]
            )
        )
        self.assertEqual(script, unchanged)
        for mismatch in [dict(source_skill=1), dict(stage_name="1-8")]:
            self.assertEqual(
                plan_candidate(script, box, [dict(rule, **mismatch)])["status"],
                "blocked",
            )

    def test_higher_elite_covers_lower_phase_level(self):
        script = copilot([oper("A", elite=1, level=70)])
        self.assertEqual(
            plan_candidate(script, {"A": {"elite": 2, "level": 1}}, [])["status"],
            "ready",
        )
        self.assertEqual(
            plan_candidate(script, {"A": {"elite": 1, "level": 1}}, [])["status"],
            "training",
        )

    def test_promotion_resets_level(self):
        script = copilot([oper("A", 3, elite=2, level=30)])
        plan = plan_candidate(script, {"A": {"elite": 1, "level": 80}}, [])
        self.assertEqual(plan["status"], "training")
        self.assertEqual([g["field"] for g in plan["gaps"]], ["elite", "level"])
        self.assertTrue(plan["gaps"][1]["after_promotion"])

    def test_specific_mastery_module_and_potential(self):
        script = copilot(
            [oper("A", 3, skill_level=10, module=2, module_level=2, potentiality=3)]
        )
        box = {
            "A": dict(
                elite=2, skill_level=7, skills={"2": 10}, modules={"1": 3}, potential=1
            )
        }
        plan = plan_candidate(script, box, [])
        self.assertEqual(plan["status"], "blocked")
        self.assertEqual(
            [(g["field"], g["kind"]) for g in plan["gaps"]],
            [
                ("skill_level", "unknown"),
                ("module_level", "training"),
                ("potential", "potential"),
            ],
        )
        box["A"].update(skills={"3": 10}, modules={"2": 2}, potential=3)
        self.assertEqual(plan_candidate(script, box, [])["status"], "ready")

    def test_prefer_ready_author_to_training(self):
        script = copilot(groups=[dict(name="G", opers=[oper("A", 3), oper("B", 1)])])
        plan = plan_candidate(script, {"A": {"elite": 1}, "B": {}}, [])
        self.assertEqual(plan["assignments"][0]["name"], "B")

    def test_explicit_role_needs_box_identity(self):
        script = copilot([dict(oper("A"), role="medic")])
        self.assertEqual(
            plan_candidate(script, {"A": {}}, [])["gaps"][0]["kind"], "unknown"
        )
        self.assertEqual(
            plan_candidate(script, {"A": {"role": "MEDIC"}}, [])["status"], "ready"
        )

    def test_unresolved_deployment_is_not_executable(self):
        plan = plan_candidate(copilot(actions=[{"name": "unlisted"}]), {}, [])
        self.assertEqual(plan["status"], "blocked")
        self.assertEqual(plan["gaps"][0]["field"], "action_target")
        self.assertNotIn("script", plan)

    def test_missing_elite_sentinel_with_skill_is_normalized(self):
        plan = plan_candidate(
            copilot([oper("A", 2, elite=-1)]), {"A": {"elite": 1}}, []
        )
        self.assertEqual(plan["script"]["opers"][0]["requirements"]["elite"], 1)

    def test_fail_on_unrecognized_requirements(self):
        with self.assertRaisesRegex(ValueError, "requirement"):
            plan_candidate(copilot([oper("A", master_level=4)]), {"A": {}}, [])

    def test_team_less_script_is_not_verifiable(self):
        plan = plan_candidate(copilot(actions=[{"type": "SkillDaemon"}]), {}, [])
        self.assertEqual((plan["status"], plan["gaps"][-1]["kind"]), ("blocked", "unverifiable"))

    def test_summons_are_valid_action_targets(self):
        actions = [{"name": "A"}, {"type": "Deploy", "name": "“弦惊”"}]
        script = copilot([oper("A")], actions=actions)
        self.assertEqual(plan_candidate(script, {"A": {}}, [])["status"], "blocked")
        self.assertEqual(plan_candidate(script, {"A": {}}, [], frozenset({"“弦惊”"}))["status"], "ready")
