import io
import json
import tempfile
import unittest
from pathlib import Path
from time import monotonic
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from maa_manager import copilots


def tile(code, stage_id, name="暴君"):
    return {
        "stageId": stage_id,
        "code": code,
        "name": name,
        "levelId": "obt/main/level_" + stage_id.removesuffix("#f#"),
    }


def record(code, stage="main_01-07", difficulty=1, full=False):
    content = {"stage_name": stage, "difficulty": difficulty, "opers": [], "groups": []}
    if full:
        content["actions"] = [{"type": "SpeedUp"}]
    return {
        "id": code,
        "type": "PRTS",
        "available": True,
        "views": 10,
        "content": json.dumps(content),
    }


class CopilotSearchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.resources = Path(temp.name)
        directory = self.resources / "Arknights-Tile-Pos"
        directory.mkdir()
        self.index = directory / "overview.json"
        self.tiles = {
            "a": tile("1-7", "main_01-07"),
            "b": tile("1-7", "main_01-07#f#"),
            "c": tile("1-70", "main_01-70", "长关卡"),
        }
        self.index.write_text(json.dumps(self.tiles))

    def test_lookup_exact_code_name_id_and_modes(self):
        for text in ("1-7", "暴君", "MAIN_01-07", "obt/main/level_main_01-07"):
            target = copilots.resolve_stage(text, self.resources)
            self.assertEqual((target.stage_id, target.is_raid), ("main_01-07", False))
        for text in ("1-7@raid", "main_01-07#f#"):
            target = copilots.resolve_stage(text, self.resources)
            self.assertEqual((target.stage_id, target.is_raid), ("main_01-07#f#", True))
        with self.assertRaisesRegex(ValueError, "Unknown"):
            copilots.resolve_stage("1-", self.resources)
        with self.assertRaisesRegex(ValueError, "difficulty"):
            copilots.resolve_stage("1-70@raid", self.resources)

    def test_shared_alias_cannot_select_a_different_map(self):
        self.tiles["d"] = tile("1-7", "other_01", "其他")
        self.index.write_text(json.dumps(self.tiles))
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            copilots.resolve_stage("1-7", self.resources)
        target = copilots.resolve_stage("main_01-07", self.resources)
        self.assertFalse(target.accepts({"stage_name": "1-7", "difficulty": 1}))

    def test_detail_download_validates_stage_and_difficulty_again(self):
        pages = [
            {
                "has_next": True,
                "data": [
                    record(1, "main_01-70"),
                    record(2, difficulty=2),
                    record(3),
                    record(4),
                ],
            },
            record(3, "main_01-70", full=True),
            record(4),
            {
                "has_next": False,
                "data": [record(4), {**record(5), "available": False}, record(6)],
            },
            record(6, full=True),
        ]
        with patch.object(copilots, "_get", side_effect=pages) as get:
            results = copilots.search("1-7", self.resources)
        self.assertEqual([r["id"] for r in results], [6])
        self.assertEqual(results[0]["content"]["actions"], [{"type": "SpeedUp"}])
        self.assertEqual(results[0]["stage_code"], "1-7")
        paths = [call.args[0] for call in get.call_args_list]
        self.assertEqual(paths[1:3], ["get/3", "get/4"])
        self.assertEqual(
            parse_qs(urlsplit(paths[0]).query)["levelKeyword"], ["main_01-07"]
        )
        self.assertEqual(parse_qs(urlsplit(paths[3]).query)["page"], ["2"])

    def test_challenge_accepts_explicit_support_and_encodes_hashes(self):
        pages = [
            {"has_next": False, "data": [record(1), record(2, difficulty=3)]},
            record(2, difficulty=3, full=True),
        ]
        with patch.object(copilots, "_get", side_effect=pages) as get:
            results = copilots.search("1-7@raid", self.resources, 1)
        self.assertTrue(results[0]["is_raid"])
        self.assertIn("levelKeyword=main_01-07%23f%23", get.call_args_list[0].args[0])

    def test_bound_requests_and_surface_api_errors(self):
        for value in (0, 21, True, 1.5):
            with self.assertRaises(ValueError):
                copilots.search("1-7", self.resources, value)
        with patch.object(
            copilots, "_get", return_value={"has_next": True, "data": []}
        ) as get:
            self.assertEqual(copilots.search("1-7", self.resources), [])
            self.assertEqual(get.call_count, 3)
        with patch.object(
            copilots, "urlopen", return_value=io.BytesIO(b'{"status_code":429}')
        ), self.assertRaisesRegex(ValueError, "429"):
            copilots._get("query", monotonic() + 1)


if __name__ == "__main__":
    unittest.main()
