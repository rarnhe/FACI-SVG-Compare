from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import sys

from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
notes = import_module(f"{ROOT.name}.__main__")
sample_objects = import_module(f"{ROOT.name}.tests.test_cad_svg_catalog").sample_objects


class NotesTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.deck = self.root/"车间.v2.pptx"
        self.deck.write_bytes(b"unchanged")
        self.path = self.deck.with_suffix(".xlsx")
        self.state = {"workbook":self.deck,"signature":notes.workbook_signature(self.deck),"sheets":[]}
        self.key = ("BODYv2", "20260704101627")

    def test_discovery_and_new_pairs_on_click(self):
        sheets = [{"sheet": name, "objects": sample_objects()} for name in ("Fab", "Subfab")]
        folder = self.root/"BODYv2"
        folder.mkdir()
        prefix = "20260704_SCN_B1_20260704101627_+X_"
        (folder/(prefix+"PSD.svg")).touch()
        self.state["sheets"] = sheets
        notes.refresh_notes(self.state, self.root, rescan=True)
        self.assertTrue(self.path.exists())
        (folder/(prefix+"1-3-Octave.svg")).touch()
        self.state["sheets"] = sheets
        notes.refresh_notes(self.state, self.root, rescan=True)
        wb = load_workbook(self.path)
        self.assertEqual(list(wb.active.values), [(*self.key,None)])
        wb.active["C1"] = "振动-复测\n运行中"
        wb.save(self.path)
        catalog = {"folder":"BODYv2","pairs":{self.key[1]:{"X":1},"20260704120000":{"Y":1}}}
        notes.annotate_catalog(self.state,self.root,catalog)
        self.assertEqual(catalog["time_descriptions"],
                         {self.key[1]:"振动-复测\n运行中"})
        self.assertEqual(load_workbook(self.path).active.max_row,2)
        self.assertEqual(self.deck.read_bytes(), b"unchanged")

    def test_preserves_history_numeric_time_and_noop_bytes(self):
        wb = Workbook()
        wb.active.append(["历史",20240229010101,"备注"])
        wb.save(self.path)
        rows = notes.sync_notes(self.path,[self.key,self.key])
        self.assertEqual(rows[("历史","20240229010101")],"备注")
        before = self.path.read_bytes()
        self.assertEqual(notes.sync_notes(self.path,[self.key]),rows)
        self.assertEqual(before,self.path.read_bytes())

    def test_invalid_or_unrelated_files_untouched(self):
        for values in [[["其他表格"]],[["A","20260229010101","备注"]],[self.key,self.key]]:
            wb = Workbook()
            for row in values:
                wb.active.append(row)
            wb.save(self.path)
            before = self.path.read_bytes()
            with self.assertRaises(ValueError):
                notes.sync_notes(self.path,[self.key])
            self.assertEqual(self.path.read_bytes(),before)

    def test_locked_workbook_keeps_original_and_cleans_staging(self):
        notes.sync_notes(self.path,[self.key])
        before = self.path.read_bytes()
        with patch.object(Path,"replace",side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                notes.sync_notes(self.path,[("A",self.key[1])])
        self.assertEqual(before,self.path.read_bytes())
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_formula_like_folder_is_stored_as_text(self):
        notes.sync_notes(self.path,[("=1+1",self.key[1])])
        cell = load_workbook(self.path).active["A1"]
        self.assertEqual(cell.data_type,"s")
        self.assertEqual(cell.value,"=1+1")

    def test_obsolete_pptx_scan_cannot_create_notes(self):
        signature = notes.workbook_signature(self.deck)
        self.deck.write_bytes(b"new version")
        catalog = {"folder":self.key[0], "pairs":{self.key[1]:{"X":1}}}
        notes.refresh_notes(self.state, self.root, catalog=catalog)
        self.assertFalse(self.path.exists())
