"""Strict schema validation and create-or-update persistence for XLSX scene sidecars."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scene_store import SceneStoreConflict, SceneStoreError, load_scene_store, save_scene


class TestSceneStore(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.assets = self.root / "assets"
        folder = self.assets / "BODYv2"
        folder.mkdir(parents=True)
        self.workbook = self.assets / "luoD.xlsx"
        self.workbook.write_bytes(b"test workbook placeholder")
        (folder / "R_Cube_20260704101627_+X_PSD.svg").write_text("<svg/>", encoding="utf-8")
        (folder / "R_Cube_20260704101627_+X_1-3-Octave.svg").write_text("<svg/>", encoding="utf-8")
        self.path = self.workbook.with_suffix(".json")

    def scene(self, name="Fab scene"):
        return {
            "name": name,
            "view": {
                "space": "picture-bounds-normalized-v1",
                "target": [0.1, -0.2, 0],
                "offset": [0, 0, 2.5],
                "quaternion": [0, 0, 0, 1],
                "up": [0, 1, 0],
                "zoom": 1.25,
            },
            "overlays": [{
                "key": '{"folder":"BODYv2","match":"R_Cube","timestamp":"20260704101627","axis":"X"}',
                "label": "Custom curve",
                "style": {"color": "#4DAF4A", "lineWidth": 3, "lineStyle": "8 5"},
            }],
        }

    def test_missing_sidecar_is_not_created_until_first_save(self):
        first = load_scene_store(self.path, self.assets)
        second = load_scene_store(self.path, self.assets)
        self.assertEqual(first, second)
        self.assertEqual(first["scenes"], [])
        self.assertFalse(self.path.exists(), "Reading a missing sidecar must not create it")
        saved = save_scene(self.path, self.assets, first["revision"], self.scene())
        self.assertTrue(self.path.is_file())
        self.assertEqual(self.path.name, "luoD.json")
        document = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(list(document), ["scenes"])
        self.assertEqual(len(document["scenes"]), 1)
        self.assertEqual(saved["scenes"], document["scenes"])
        self.assertEqual(saved["scenes"][0]["updated_at"], saved["scenes"][0]["created_at"])

    def test_scene_round_trip_persists_key_label_and_style_for_each_overlay(self):
        empty = load_scene_store(self.path, self.assets)
        saved = save_scene(self.path, self.assets, empty["revision"], self.scene())
        scene = saved["scenes"][0]
        overlay = scene["overlays"][0]
        self.assertEqual(scene["name"], "Fab scene")
        self.assertTrue(scene["created_at"])
        self.assertEqual(scene["updated_at"], scene["created_at"])
        self.assertEqual(overlay["key"],
                         '{"folder":"BODYv2","match":"R_Cube","timestamp":"20260704101627","axis":"X"}')
        self.assertEqual(list(overlay), ["key", "label", "style"])
        self.assertEqual(overlay["label"], "Custom curve")
        self.assertEqual(overlay["style"], {
            "color": "#4DAF4A", "lineWidth": 3, "lineStyle": "8 5",
        })
        self.assertEqual(scene["view"]["target"], [0.1, -0.2, 0.0])
        document = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(list(document), ["scenes"])
        self.assertEqual(load_scene_store(self.path, self.assets), saved)

    def test_outside_ellipse_key_has_match_equal_to_folder_and_label(self):
        scene = self.scene("Outside ellipse")
        scene["overlays"][0]["key"] = (
            '{"folder":"1C","match":"1C","timestamp":"20260711144049","axis":"Z"}'
        )
        first = load_scene_store(self.path, self.assets)
        saved = save_scene(self.path, self.assets, first["revision"], scene)
        overlay = saved["scenes"][0]["overlays"][0]
        self.assertEqual(json.loads(overlay["key"]), {
            "folder": "1C", "match": "1C", "timestamp": "20260711144049", "axis": "Z",
        })
        self.assertEqual(list(overlay), ["key", "label", "style"])
        self.assertNotIn("p1", overlay["key"])
        self.assertNotIn("FAB", overlay["key"])
        self.assertNotIn("ellipse", overlay["key"].lower())

    def test_incremental_save_appends_new_scenes_with_timestamps(self):
        first = load_scene_store(self.path, self.assets)
        saved_first = save_scene(self.path, self.assets, first["revision"], self.scene("Fab"))
        saved_second = save_scene(
            self.path, self.assets, saved_first["revision"], self.scene("Subfab")
        )
        self.assertEqual([item["name"] for item in saved_second["scenes"]], ["Fab", "Subfab"])
        for scene in saved_second["scenes"]:
            self.assertTrue(scene["created_at"])
            self.assertTrue(scene["updated_at"])
            self.assertEqual(scene["updated_at"], scene["created_at"])
            for overlay in scene["overlays"]:
                self.assertEqual(list(overlay), ["key", "label", "style"])
        self.assertEqual(len(json.loads(self.path.read_text(encoding="utf-8"))["scenes"]), 2)

    def test_duplicate_name_updates_existing_scene_case_insensitively(self):
        first_time = "2026-11-30T10:00:00Z"
        update_time = "2026-11-30T10:05:00Z"
        with patch("scene_store._now", side_effect=[first_time, update_time]):
            empty = load_scene_store(self.path, self.assets)
            created = save_scene(self.path, self.assets, empty["revision"], self.scene())
            original = created["scenes"][0]
            replacement = self.scene("  fab SCENE ")
            replacement["view"]["zoom"] = 2.0
            updated = save_scene(
                self.path, self.assets, created["revision"], replacement
            )

        self.assertEqual(len(updated["scenes"]), 1)
        result = updated["scenes"][0]
        self.assertEqual(result["name"], "Fab scene")
        self.assertEqual(result["id"], original["id"])
        self.assertEqual(result["created_at"], first_time)
        self.assertEqual(result["updated_at"], update_time)
        self.assertEqual(result["view"]["zoom"], 2.0)
        disk = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(len(disk["scenes"]), 1)
        self.assertEqual(disk["scenes"][0]["updated_at"], update_time)

    def test_current_sidecar_without_updated_at_remains_compatible(self):
        first = load_scene_store(self.path, self.assets)
        created = save_scene(self.path, self.assets, first["revision"], self.scene())
        document = json.loads(self.path.read_text(encoding="utf-8"))
        document["scenes"][0].pop("updated_at")
        self.path.write_text(json.dumps(document), encoding="utf-8")

        loaded = load_scene_store(self.path, self.assets)
        self.assertEqual(loaded["scenes"][0]["updated_at"],
                         loaded["scenes"][0]["created_at"])
        self.assertEqual(loaded["scenes"][0]["id"], created["scenes"][0]["id"])
        saved = save_scene(self.path, self.assets, loaded["revision"], self.scene("Second"))
        disk = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(disk["scenes"][0]["updated_at"], disk["scenes"][0]["created_at"])
        self.assertTrue(disk["scenes"][1]["updated_at"])
        self.assertEqual(len(saved["scenes"]), 2)

    def test_legacy_sidecar_is_replaced_instead_of_migrated(self):
        legacy = {
            "version": 1,
            "scenes": [{
                "id": "00000000-0000-0000-0000-000000000001",
                "created_at": "2026-11-30T09:57:19Z",
                "updated_at": "2026-11-30T09:57:19Z",
                "name": "Old scene",
                "view": self.scene()["view"],
                "overlays": [{
                    "key": '["1C","FAB","ellipse","p1","20260711144049","Z"]',
                    "label": "1C_FAB_p1_+Z_2026/07/11_14:40:49",
                    "files": {
                        "psd": "1C/1C_20260711144049_+Z_PSD.svg",
                        "octave": "1C/1C_20260711144049_+Z_1-3-Octave.svg",
                    },
                    "style": {"color": "#4DAF4A", "lineWidth": 3, "lineStyle": "8 5"},
                }],
            }],
        }
        self.path.write_text(json.dumps(legacy), encoding="utf-8")
        loaded = load_scene_store(self.path, self.assets)
        self.assertEqual(loaded["scenes"], [])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"scenes": []})

    def test_json_with_label_is_preserved(self):
        old = {
            "scenes": [{
                "id": "00000000-0000-0000-0000-000000000001",
                "created_at": "2026-11-30T09:57:19Z",
                "name": "Old scene",
                "view": self.scene()["view"],
                "overlays": [{
                    "key": '{"folder":"1C","match":"1C","timestamp":"20260711144049","axis":"Z"}',
                    "label": "1C_FAB_+Z_2026/07/11_14:40:49",
                    "style": {"color": "#4DAF4A", "lineWidth": 3, "lineStyle": "8 5"},
                }],
            }],
        }
        self.path.write_text(json.dumps(old), encoding="utf-8")
        loaded = load_scene_store(self.path, self.assets)
        self.assertEqual(loaded["scenes"][0]["overlays"][0]["label"],
                         "1C_FAB_+Z_2026/07/11_14:40:49")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), old)

    def test_previous_compact_sidecar_is_not_erased(self):
        first = load_scene_store(self.path, self.assets)
        saved = save_scene(self.path, self.assets, first["revision"], self.scene())
        document = json.loads(self.path.read_text(encoding="utf-8"))
        document["scenes"][0]["overlays"][0].pop("label")
        self.path.write_text(json.dumps(document), encoding="utf-8")
        loaded = load_scene_store(self.path, self.assets)
        self.assertEqual(loaded["scenes"][0]["id"], saved["scenes"][0]["id"])
        self.assertNotIn("label", loaded["scenes"][0]["overlays"][0])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), document)

    def test_invalid_labels_are_rejected(self):
        for label in ("", "  ", None, 42, "bad\nname", "x" * 4097):
            with self.subTest(label=label):
                scene = self.scene()
                scene["overlays"][0]["label"] = label
                with self.assertRaises(SceneStoreError):
                    save_scene(self.path, self.assets,
                               load_scene_store(self.path, self.assets)["revision"], scene)

    def test_corrupt_json_is_replaced_with_empty_current_format(self):
        self.path.write_text("{broken", encoding="utf-8")
        loaded = load_scene_store(self.path, self.assets)
        self.assertEqual(loaded["scenes"], [])
        self.assertEqual(self.path.read_text(encoding="utf-8"), '{\n  "scenes": []\n}\n')

    def test_duplicate_names_and_stale_revisions_are_rejected(self):
        first = load_scene_store(self.path, self.assets)
        saved = save_scene(self.path, self.assets, first["revision"], self.scene())
        replacement = self.scene("FAB SCENE")
        updated = save_scene(self.path, self.assets, saved["revision"], replacement)
        self.assertEqual(len(updated["scenes"]), 1)
        with self.assertRaises(SceneStoreConflict):
            save_scene(self.path, self.assets, first["revision"], self.scene("Second"))

    def test_invalid_keys_views_styles_and_duplicate_overlays_are_rejected(self):
        cases = []
        for key in [
            '{"folder":"../BODYv2","match":"R_Cube","timestamp":"20260704101627","axis":"X"}',
            '{"folder":"BODYv2","timestamp":"20260704101627","axis":"X"}',
            '{"folder":"BODYv2","match":"","timestamp":"20260704101627","axis":"X"}',
            '{"folder":"BODYv2","match":"R_Cube","timestamp":"20260230000000","axis":"X"}',
            '{"folder":"BODYv2","match":"R_Cube","timestamp":"20260704101627","axis":"Q"}',
        ]:
            bad = self.scene()
            bad["overlays"][0]["key"] = key
            cases.append(bad)
        bad = self.scene()
        bad["view"]["zoom"] = float("nan")
        cases.append(bad)
        bad = self.scene()
        bad["overlays"][0]["style"]["lineWidth"] = 99
        cases.append(bad)
        bad = self.scene()
        bad["overlays"].append(dict(bad["overlays"][0]))
        cases.append(bad)
        for scene in cases:
            with self.subTest(scene=scene):
                with self.assertRaises(SceneStoreError):
                    save_scene(self.path, self.assets,
                               load_scene_store(self.path, self.assets)["revision"], scene)


if __name__ == "__main__":
    unittest.main()
