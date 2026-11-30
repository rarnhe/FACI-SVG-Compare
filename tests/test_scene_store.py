"""Validation and durable persistence tests for XLSX-named scene sidecars."""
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
                "key": '["BODYv2","Fab","rectangle","R_Cube","20260704101627","X"]',
                "label": "BODYv2_Fab_R_Cube_+X_2026/07/04_10:16:27",
                "files": {
                    "psd": "BODYv2/R_Cube_20260704101627_+X_PSD.svg",
                    "octave": "BODYv2/R_Cube_20260704101627_+X_1-3-Octave.svg",
                },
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

    def test_scene_round_trip_has_only_nonredundant_fields(self):
        empty = load_scene_store(self.path, self.assets)
        saved = save_scene(self.path, self.assets, empty["revision"], self.scene())
        scene = saved["scenes"][0]
        self.assertEqual(scene["name"], "Fab scene")
        self.assertEqual(scene["overlays"][0]["style"], {
            "color": "#4DAF4A", "lineWidth": 3, "lineStyle": "8 5",
        })
        self.assertEqual(scene["overlays"][0]["files"]["psd"],
                         "BODYv2/R_Cube_20260704101627_+X_PSD.svg")
        self.assertEqual(scene["view"]["target"], [0.1, -0.2, 0.0])
        self.assertNotIn("version", json.loads(self.path.read_text(encoding="utf-8")))
        self.assertNotIn("workbook", scene)
        self.assertNotIn("csvFiles", scene["overlays"][0])
        self.assertEqual(load_scene_store(self.path, self.assets), saved)

    def test_incremental_save_appends_to_existing_workbook_sidecar(self):
        first = load_scene_store(self.path, self.assets)
        saved_first = save_scene(self.path, self.assets, first["revision"], self.scene("Fab"))
        saved_second = save_scene(
            self.path, self.assets, saved_first["revision"], self.scene("Subfab")
        )
        self.assertEqual([item["name"] for item in saved_second["scenes"]], ["Fab", "Subfab"])
        self.assertEqual(len(json.loads(self.path.read_text(encoding="utf-8"))["scenes"]), 2)

    def test_legacy_application_fields_are_removed_on_next_save(self):
        first = load_scene_store(self.path, self.assets)
        save_scene(self.path, self.assets, first["revision"], self.scene())
        legacy = json.loads(self.path.read_text(encoding="utf-8"))
        legacy["version"] = 1
        legacy["scenes"][0]["workbook"] = "luoD.xlsx"
        legacy["scenes"][0]["overlays"][0]["csvFiles"] = [
            {"name": "redundant.csv", "path": "BODYv2/redundant.csv"}
        ]
        self.path.write_text(json.dumps(legacy), encoding="utf-8")
        loaded = load_scene_store(self.path, self.assets)
        self.assertNotIn("workbook", loaded["scenes"][0])
        self.assertNotIn("csvFiles", loaded["scenes"][0]["overlays"][0])
        saved_again = save_scene(
            self.path, self.assets, loaded["revision"], self.scene("Second")
        )
        document = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(list(document), ["scenes"])
        self.assertEqual(len(saved_again["scenes"]), 2)
        self.assertNotIn("workbook", document["scenes"][0])
        self.assertNotIn("csvFiles", document["scenes"][0]["overlays"][0])

    def test_duplicate_names_and_stale_revisions_are_rejected(self):
        first = load_scene_store(self.path, self.assets)
        saved = save_scene(self.path, self.assets, first["revision"], self.scene())
        with self.assertRaises(SceneAlreadyExists):
            save_scene(self.path, self.assets, saved["revision"], self.scene("fab SCENE"))
        with self.assertRaises(SceneStoreConflict):
            save_scene(self.path, self.assets, first["revision"], self.scene("Second"))

    def test_path_traversal_wrong_pair_and_missing_assets_are_rejected(self):
        for path in ("../secret_PSD.svg", "/tmp/file_PSD.svg", "BODYv2\\evil_PSD.svg",
                     "BODYv2/missing_PSD.svg"):
            with self.subTest(path=path):
                scene = self.scene()
                scene["overlays"][0]["files"]["psd"] = path
                with self.assertRaises(SceneStoreError):
                    save_scene(self.path, self.assets,
                               load_scene_store(self.path, self.assets)["revision"], scene)
        scene = self.scene()
        scene["overlays"][0]["files"]["octave"] = "BODYv2/R_Cube_20260704101627_+X_PSD.svg"
        with self.assertRaisesRegex(SceneStoreError, "1-3-Octave"):
            save_scene(self.path, self.assets,
                       load_scene_store(self.path, self.assets)["revision"], scene)

    def test_invalid_view_style_and_duplicate_overlay_are_rejected(self):
        cases = []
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
