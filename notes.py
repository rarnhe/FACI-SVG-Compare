"""Incremental, headerless test notes keyed by textbox and timestamp."""
from datetime import datetime
from io import BytesIO
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

from threading import Lock

_write_lock = Lock()

if __package__:
    from .pptx_spatial import workbook_signature
    from .cad_svg_catalog import build_ellipse_svg_catalog
else:
    from pptx_spatial import workbook_signature
    from cad_svg_catalog import build_ellipse_svg_catalog


def valid_key(folder, stamp):
    if not isinstance(folder, str) or not folder.strip() or folder in (".", ".."):
        return False
    if re.search(r"[\\/:\x00-\x1f]", folder) or not re.fullmatch("[0-9]{14}", stamp):
        return False
    try:
        datetime.strptime(stamp, "%Y%m%d%H%M%S")
        return True
    except ValueError:
        return False


def catalog_keys(catalog):
    folder = catalog["folder"]
    return {(folder, stamp) for stamp, axes in catalog["pairs"].items()
            if axes and valid_key(folder, stamp)}


def sync_notes(path: Path, keys):
    """Validate before writing. Avoid replacing unrelated or concurrently edited files."""
    from openpyxl import Workbook, load_workbook

    if path.is_symlink():
        raise ValueError("Unexpected notes symlink")
    original = path.read_bytes() if path.exists() else None
    book = Workbook() if original is None else load_workbook(BytesIO(original))
    try:
        if len(book.sheetnames) != 1:
            raise ValueError("Expected one notes sheet")
        sheet = book.active
        if original is None:
            sheet.title = "测试备注"
            for col, width in zip("ABC", (25, 20, 65)):
                sheet.column_dimensions[col].width = width
        if sheet.max_column > 3 or sheet.merged_cells.ranges:
            raise ValueError("Expected three notes columns")
        rows = {}
        for number, cells in enumerate(sheet.iter_rows(max_col=3), 1):
            folder, stamp, note = [c.value for c in cells]
            if folder is None and stamp is None and note is None:
                continue
            if number == 1 and (folder, stamp, note) == ("文本框", "时间", "备注"):
                continue
            key = folder, str(stamp)
            if (not valid_key(*key) or key in rows or
                    any(c.data_type in ("f", "e") for c in cells)):
                raise ValueError(f"Invalid or duplicate notes row {number}")
            rows[key] = "" if note is None else str(note)
        missing = sorted(set(keys) - rows.keys())
        if not missing:
            return rows
        for key in missing:
            if not valid_key(*key):
                raise ValueError("Invalid test key")
            row = len(rows) + 1 if original is None else sheet.max_row + 1
            for col, value in enumerate((*key, ""), 1):
                cell = sheet.cell(row, col, value)
                cell.data_type = "s"
                cell.number_format = "@"
            rows[key] = ""
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as tmp:
            staging = Path(tmp.name)
        try:
            book.save(staging)
            if (path.exists() and original is None) or (original is not None and path.read_bytes() != original):
                raise OSError("Notes changed during synchronization")
            staging.replace(path)
        finally:
            staging.unlink(missing_ok=True)
        return rows
    finally:
        book.close()


def refresh_notes(deck, asset_dir, sheets, catalog=None, *, signature=None):
    """Scan once per geometry update, or just the clicked sensor on demand."""
    if not deck:
        return {}
    try:
        if catalog is None:
            keys = set()
            cache = {}
            for i, sheet in enumerate(sheets):
                for j, obj in enumerate(sheet["objects"]):
                    if obj.get("shape_kind") == "ellipse":
                        keys.update(catalog_keys(build_ellipse_svg_catalog(asset_dir, sheets, i, j, cache)))
        else:
            keys = catalog_keys(catalog)
        if not keys:
            return {}
        # A click may finish while a full scan is in progress. Serialize only
        # the read/merge/replace, and discard obsolete PPTX scans.
        with _write_lock:
            if signature is not None and workbook_signature(deck) != signature:
                return {}
            rows = sync_notes(deck.with_suffix(".xlsx"), keys)
        return {stamp: rows[folder, stamp] for folder, stamp in keys if rows[folder, stamp]}
    except Exception as error:
        # Excel locks and invalid workbooks must not disable the CAD viewer.
        print(f"[XLSX] {deck.stem}: {error}", file=sys.stderr)
        return {}
