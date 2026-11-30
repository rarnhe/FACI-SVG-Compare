"""Validation and durable persistence tests for compact XLSX scene sidecars."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scene_store import (
    SceneAlreadyExists, SceneStoreConflict, SceneStoreError,
    load_scene_store, save_scene,
)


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
                "label": "BODYv2_Fab_R_Cube_+X_2026/07/04_10:16:27",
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

    def test_scene_round_trip_has_only_compact_identity_and_style(self):
        empty = load_scene_store(self.path, self.assets)
        saved = save_scene(self.path, self.assets, empty["revision"], self.scene())
        scene = saved["scenes"][0]
        overlay = scene["overlays"][0]
        self.assertEqual(scene["name"], "Fab scene")
        self.assertEqual(overlay["key"],
                         '{"folder":"BODYv2","match":"R_Cube","timestamp":"20260704101627","axis":"X"}')
        self.assertEqual(overlay["style"], {
            "color": "#4DAF4A", "lineWidth": 3, "lineStyle": "8 5",
        })
        self.assertNotIn("files", overlay)
        self.assertNotIn("updated_at", scene)
        self.assertEqual(scene["view"]["target"], [0.1, -0.2, 0.0])
        document = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(list(document), ["scenes"])
        self.assertEqual(load_scene_store(self.path, self.assets), saved)

    def test_outside_ellipse_key_does_not_store_ellipse_name_or_sheet(self):
        scene = self.scene("Outside ellipse")
        scene["overlays"][0]["key"] = (
            '{"folder":"1C","timestamp":"20260711144049","axis":"Z"}'
        )
        scene["overlays"][0]["label"] = "1C_FAB_+Z_2026/07/11_14:40:49"
        first = load_scene_store(self.path, self.assets)
        saved = save_scene(self.path, self.assets, first["revision"], scene)
        overlay = saved["scenes"][0]["overlays"][0]
        self.assertEqual(json.loads(overlay["key"]), {
            "folder": "1C", "timestamp": "20260711144049", "axis": "Z",
        })
        self.assertNotIn("p1", overlay["key"])
        self.assertNotIn("FAB", overlay["key"])
        self.assertNotIn("ellipse", overlay["key"].lower())
        self.assertNotIn("files", overlay)

    def test_incremental_save_appends_without_updated_timestamp(self):
        first = load_scene_store(self.path, self.assets)
        saved_first = save_scene(self.path, self.assets, first["revision"], self.scene("Fab"))
        saved_second = save_scene(
            self.path, self.assets, saved_first["revision"], self.scene("Subfab")
        )
        self.assertEqual([item["name"] for item in saved_second["scenes"]], ["Fab", "Subfab"])
        self.assertTrue(all("updated_at" not in item for item in saved_second["scenes"]))
        self.assertEqual(len(json.loads(self.path.read_text(encoding="utf-8"))["scenes"]), 2)

    def test_legacy_fields_and_old_keys_are_migrated_on_next_append(self):
        first = load_scene_store(self.path, self.assets)
        save_scene(self.path, self.assets, first["revision"], self.scene())
        legacy = json.loads(self.path.read_text(encoding="utf-8"))
        legacy["version"] = 1
        legacy["scenes"][0]["workbook"] = "luoD.xlsx"
        legacy["scenes"][0]["updated_at"] = "2026-11-30T09:57:19Z"
        overlay = legacy["scenes"][0]["overlays"][0]
        overlay["key"] = '["BODYv2","Fab","rectangle","R_Cube","20260704101627","X"]'
        overlay["files"] = {
            "psd": "BODYv2/R_Cube_20260704101627_+X_PSD.svg",
            "octave": "BODYv2/R_Cube_20260704101627_+X_1-3-Octave.svg",
        }
        overlay["csvFiles"] = [{"name": "redundant.csv", "path": "BODYv2/redundant.csv"}]
        self.path.write_text(json.dumps(legacy), encoding="utf-8")
        loaded = load_scene_store(self.path, self.assets)
        migrated = loaded["scenes"][0]
        self.assertEqual(migrated["overlays"][0]["key"], self.scene()["overlays"][0]["key"])
        self.assertNotIn("updated_at", migrated)
        self.assertNotIn("files", migrated["overlays"][0])
        self.assertNotIn("csvFiles", migrated["overlays"][0])
        saved_again = save_scene(
            self.path, self.assets, loaded["revision"], self.scene("Second")
        )
        document = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(list(document), ["scenes"])
        self.assertEqual(len(saved_again["scenes"]), 2)
        self.assertNotIn("updated_at", document["scenes"][0])
        self.assertNotIn("files", document["scenes"][0]["overlays"][0])

    def test_legacy_outside_ellipse_key_drops_ellipse_name_from_key_and_label(self):
        scene = self.scene("Legacy outside")
        scene["id"] = "00000000-0000-0000-0000-000000000001"
        scene["created_at"] = "2026-11-30T09:57:19Z"
        scene["updated_at"] = "2026-11-30T09:57:19Z"
        scene["overlays"][0]["key"] = '["1C","FAB","ellipse","p1","20260711144049","Z"]'
        scene["overlays"][0]["label"] = "1C_FAB_p1_+Z_2026/07/11_14:40:49"
        scene["overlays"][0]["files"] = {
            "psd": "1C/1C_20260711144049_+Z_PSD.svg",
            "octave": "1C/1C_20260711144049_+Z_1-3-Octave.svg",
        }
        self.path.write_text(json.dumps({"version": 1, "scenes": [scene]}), encoding="utf-8")
        loaded = load_scene_store(self.path, self.assets)
        overlay = loaded["scenes"][0]["overlays"][0]
        self.assertEqual(overlay["key"],
                         '{"folder":"1C","timestamp":"20260711144049","axis":"Z"}')
        self.assertEqual(overlay["label"], "1C_FAB_+Z_2026/07/11_14:40:49")
        self.assertNotIn("files", overlay)
        self.assertNotIn("updated_at", loaded["scenes"][0])

    def test_duplicate_names_and_stale_revisions_are_rejected(self):
        first = load_scene_store(self.path, self.assets)
        saved = save_scene(self.path, self.assets, first["revision"], self.scene())
        with self.assertRaises(SceneAlreadyExists):
            save_scene(self.path, self.assets, saved["revision"], self.scene("fab SCENE"))
        with self.assertRaises(SceneStoreConflict):
            save_scene(self.path, self.assets, first["revision"], self.scene("Second"))

    def test_invalid_selection_keys_views_styles_and_duplicate_overlays_are_rejected(self):
        cases = []
        bad = self.scene()
        bad["overlays"][0]["key"] = '{"folder":"../BODYv2","match":"R_Cube","timestamp":"20260704101627","axis":"X"}'
        cases.append(bad)
        bad = self.scene()
        bad["overlays"][0]["key"] = '{"folder":"BODYv2","match":"R_Cube","timestamp":"20260230000000","axis":"X"}'
        cases.append(bad)
        bad = self.scene()
        bad["overlays"][0]["key"] = '{"folder":"BODYv2","match":"R_Cube","timestamp":"20260704101627","axis":"Q"}'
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

    def test_corrupt_store_is_not_silently_overwritten(self):
        self.path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(SceneStoreError):
            load_scene_store(self.path, self.assets)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")


if __name__ == "__main__":
    unittest.main()
