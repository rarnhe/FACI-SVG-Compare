"""Validation and durable persistence tests for named CAD scenes."""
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
        (folder / "R_Cube_20260704101627_+X_PSD.svg").write_text("<svg/>", encoding="utf-8")
        (folder / "R_Cube_20260704101627_+X_1-3-Octave.svg").write_text("<svg/>", encoding="utf-8")
        (folder / "R_Cube_20260704101627_+X_PSD.csv").write_text("frequency,value\n", encoding="utf-8")
        self.path = self.assets / "scenes.json"

    def scene(self, name="Fab scene"):
        return {
            "name": name,
            "workbook": "luoD.xlsx",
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
                "csvFiles": [{
                    "name": "R_Cube_20260704101627_+X_PSD.csv",
                    "path": "BODYv2/R_Cube_20260704101627_+X_PSD.csv",
                }],
                "style": {"color": "#4DAF4A", "lineWidth": 3, "lineStyle": "8 5"},
            }],
        }

    def test_empty_store_is_initialized_and_revision_is_stable(self):
        first = load_scene_store(self.path, self.assets)
        second = load_scene_store(self.path, self.assets)
        self.assertEqual(first, second)
        self.assertEqual(first["version"], 1)
        self.assertEqual(first["scenes"], [])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {
            "version": 1, "scenes": [],
        })

    def test_scene_round_trip_keeps_svg_pairs_styles_and_camera(self):
        empty = load_scene_store(self.path, self.assets)
        saved = save_scene(self.path, self.assets, empty["revision"], self.scene())
        self.assertEqual(len(saved["scenes"]), 1)
        scene = saved["scenes"][0]
        self.assertEqual(scene["name"], "Fab scene")
        self.assertEqual(scene["overlays"][0]["style"], {
            "color": "#4DAF4A", "lineWidth": 3, "lineStyle": "8 5",
        })
        self.assertEqual(scene["overlays"][0]["files"]["psd"],
                         "BODYv2/R_Cube_20260704101627_+X_PSD.svg")
        self.assertEqual(scene["view"]["target"], [0.1, -0.2, 0.0])
        self.assertEqual(load_scene_store(self.path, self.assets), saved)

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
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(SceneStoreError):
            load_scene_store(self.path, self.assets)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")


if __name__ == "__main__":
    unittest.main()
