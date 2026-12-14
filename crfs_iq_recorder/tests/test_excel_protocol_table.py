"""Logging into a protocol sheet that is an Excel Table, and files Excel opens without repair."""

from __future__ import annotations

import io
import os
import re
import shutil
import zipfile
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.utils.cell import range_boundaries
from openpyxl.worksheet.table import Table, TableColumn, TableFormula, TableStyleInfo

from crfs_iq_recorder.excel_log import ExcelLogStore, flush_excel_queue, pending_from_row
from crfs_iq_recorder.excel_writer import (
    ExcelRow,
    append_rows_openpyxl,
    backup_path_for,
    is_backup_name,
    original_of_backup,
    original_stem,
)
from crfs_iq_recorder.frequency import FreqTextStyle
from crfs_iq_recorder.log_layout import field_of, split_header

HEADERS = [
    "Band", "RAT", "Direction", "Duplex", "Freq Start (MHz)", "Freq Stop (MHz)",
    "Center Frequency (MHz)", "Bandwidth (MHz)", "Sensor", "IQ Recording", "Spectrogram",
    "IQ Duration (seconds)", "Recording Date & Time", "Map", "Notes",
]
CENTER = "CellularProtocol[[#This Row],[Freq Stop (MHz)]]+CellularProtocol[[#This Row],[Freq Start (MHz)]])/2"
CENTER = "(" + CENTER
WIDTH = "CellularProtocol[[#This Row],[Freq Stop (MHz)]]-CellularProtocol[[#This Row],[Freq Start (MHz)]]"
BANDS = [
    ("700 MHz (B68 / B28)", "LTE", "DL", "FDD", 753, 803),
    ("900 MHz (B8)", "GSM", "DL", "FDD", 925, 960),
    ("2100 MHz (B1)", "WCDMA", "DL", "FDD", 2110, 2170),
    ("2600 MHz (B7)", "LTE", "DL", "FDD", 2620, 2690),
]
NS = {
    "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
}
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (40, 20), (0, 90, 200)).save(buf, "PNG")
    return buf.getvalue()


def protocol_book(path: Path, *, broken_tail: bool = False) -> Path:
    """A workbook shaped like Itay's 'Nemo UL test': a 'Cellular Protocol' Table with
    calculated columns and band rows, another table, and a picture saved the way Excel
    writes it (with ``<a:avLst/>``)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Cellular Protocol"
    ws.append(HEADERS)
    for band in BANDS:
        row = len(ws["A"]) + 1
        ws.append([*band, f"={CENTER}", f"={WIDTH}", "CRFS 100-18"])
        ws.row_dimensions[row].height = 54
    table = Table(displayName="CellularProtocol", ref="A1:O5")
    table._initialise_columns()
    for column, name in zip(table.tableColumns, HEADERS):
        column.name = name
    table.tableColumns[6].calculatedColumnFormula = TableFormula(attr_text=CENTER)
    table.tableColumns[7].calculatedColumnFormula = TableFormula(attr_text=WIDTH)
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
    ws.add_table(table)
    if broken_tail:
        # What 1.23.1 left behind: rows under the table and a sheet filter over it.
        for col, value in ((16, "Collection Event"), (17, "Class")):
            ws.cell(1, col).value = value
        for row in (6, 7):
            ws.cell(row, 9).value = "CRFS 100-18"
            ws.cell(row, 10).value = f"iq_20261214_07420{row}_0001.wav"
            ws.cell(row, 16).value = "2G"
        ws.auto_filter.ref = "A1:Q7"
    htc = wb.create_sheet("HTC")
    htc.append(["Technology", "RAT", "Band"])
    htc.append(["GSM", "2G", "900"])
    htc.add_table(Table(displayName="HTCRecords", ref="A1:C2"))
    ref = wb.create_sheet("Reference")
    ref["A20"] = "notes"
    image = XLImage(io.BytesIO(_png()))
    image.anchor = "A1"
    ref.add_image(image)
    wb.save(path)
    _rewrite(path, lambda name, data: data.replace(b'<a:prstGeom prst="rect" />', b'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>')
             if name.startswith("xl/drawings/drawing") else data)
    return path


def _rewrite(path: Path, change) -> None:
    temp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            dst.writestr(item, change(item.filename, src.read(item.filename)))
    os.replace(temp, path)


def _row(name: str, start_mhz: float = 911, stop_mhz: float = 913, cls: str = "2G IDLE", duration: float | None = 10.0) -> ExcelRow:
    style = FreqTextStyle("MHz", True)
    return ExcelRow(
        worksheet="Cellular Protocol",
        collection_event="2G",
        target_class=cls,
        start_hz=int(start_mhz * 1e6),
        end_hz=int(stop_mhz * 1e6),
        start_style=style,
        stop_style=style,
        sensor="CRFS 100-18",
        filename=name,
        duration_s=duration,
    )


def _part(archive: zipfile.ZipFile, base: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    import posixpath

    return posixpath.normpath(posixpath.join(posixpath.dirname(base), target))


def _rels(archive: zipfile.ZipFile, part: str) -> dict[str, tuple[str, str]]:
    import posixpath

    folder, name = posixpath.split(part)
    try:
        root = ET.fromstring(archive.read(posixpath.join(folder, "_rels", name + ".rels")))
    except KeyError:
        return {}
    return {r.get("Id"): (r.get("Type"), r.get("Target"), r.get("TargetMode")) for r in root.iter(f"{{{NS['rel']}}}Relationship")}


def package_problems(path: Path) -> list[str]:
    """What Excel would 'repair' in this package (the kinds of damage seen in the field)."""
    problems: list[str] = []
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        types = ET.fromstring(archive.read("[Content_Types].xml"))
        overrides = {o.get("PartName").lstrip("/") for o in types.iter(f"{{{NS['ct']}}}Override")}
        defaults = {d.get("Extension").casefold() for d in types.iter(f"{{{NS['ct']}}}Default")}
        for name in names:
            if not name.endswith("/") and name not in overrides and name.rsplit(".", 1)[-1].casefold() not in defaults:
                problems.append(f"{name}: no content type")
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(archive.read("xl/sharedStrings.xml")).iter(f"{{{NS['main']}}}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['main']}}}t")))
        book_rels = _rels(archive, "xl/workbook.xml")
        book = ET.fromstring(archive.read("xl/workbook.xml"))
        for sheet in book.iter(f"{{{NS['main']}}}sheet"):
            part = _part(archive, "xl/workbook.xml", book_rels[sheet.get(f"{{{R_NS}}}id")][1])
            root = ET.fromstring(archive.read(part))
            cells = {}
            for c in root.iter(f"{{{NS['main']}}}c"):
                text = "".join(t.text or "" for t in c.iter(f"{{{NS['main']}}}t"))
                value = c.find(f"{{{NS['main']}}}v")
                raw = value.text if value is not None else None
                if c.get("t") == "s" and raw is not None:
                    raw = shared[int(raw)]
                cells[c.get("r")] = text if text else raw
            sheet_rels = _rels(archive, part)
            boxes = []
            for tp in root.iter(f"{{{NS['main']}}}tablePart"):
                tpart = _part(archive, part, sheet_rels[tp.get(f"{{{R_NS}}}id")][1])
                table = ET.fromstring(archive.read(tpart))
                ref = table.get("ref")
                box = range_boundaries(ref)
                boxes.append(box)
                auto = table.find(f"{{{NS['main']}}}autoFilter")
                if auto is not None and auto.get("ref") != ref:
                    problems.append(f"{tpart}: autoFilter {auto.get('ref')} != table {ref}")
                cols = [c.get("name") for c in table.iter(f"{{{NS['main']}}}tableColumn")]
                if len(cols) != box[2] - box[0] + 1:
                    problems.append(f"{tpart}: {len(cols)} columns for {ref}")
                if len({c.casefold() for c in cols}) != len(cols):
                    problems.append(f"{tpart}: duplicate column names")
                if box[3] <= box[1]:
                    problems.append(f"{tpart}: no data row")
                from openpyxl.utils import get_column_letter

                for offset, name in enumerate(cols):
                    cell = cells.get(f"{get_column_letter(box[0] + offset)}{box[1]}")
                    if (cell or "") != name:
                        problems.append(f"{tpart}: header {cell!r} != column {name!r}")
            sheet_filter = root.find(f"{{{NS['main']}}}autoFilter")
            if sheet_filter is not None:
                fbox = range_boundaries(sheet_filter.get("ref"))
                for box in boxes:
                    if not (fbox[2] < box[0] or box[2] < fbox[0] or fbox[3] < box[1] or box[3] < fbox[1]):
                        problems.append(f"{part}: sheet AutoFilter {sheet_filter.get('ref')} overlaps a table")
            for kind, target, _mode in sheet_rels.values():
                if not kind.endswith("/drawing"):
                    continue
                dpart = _part(archive, part, target)
                drawing = ET.fromstring(archive.read(dpart))
                drels = _rels(archive, dpart)
                for el in drawing.iter():
                    if el.tag.startswith(f"{{{NS['xdr']}}}") and el.tag.split("}")[1] in {"avLst", "prstDash", "fillRect", "blip"}:
                        problems.append(f"{dpart}: <{el.tag.split('}')[1]}> in the drawing namespace")
                    for attr, value in el.attrib.items():
                        if attr.startswith(f"{{{R_NS}}}") and value not in drels:
                            problems.append(f"{dpart}: dangling {value}")
                for rid, (rkind, rtarget, mode) in drels.items():
                    if mode != "External" and _part(archive, dpart, rtarget) not in names:
                        problems.append(f"{dpart}: {rid} points at missing {rtarget}")
    return problems


def test_validator_flags_the_field_damage(tmp_path):
    """The validator sees what Excel repaired in Itay's file: a sheet filter over the table and <avLst/>."""
    path = protocol_book(tmp_path / "book.xlsx", broken_tail=True)
    found = package_problems(path)
    assert any("overlaps a table" in p for p in found)
    _rewrite(path, lambda n, d: d.replace(b"<a:avLst/>", b'<avLst xmlns="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"/>'))
    assert any("avLst" in p for p in package_problems(path))


def test_header_meanings():
    assert split_header("Freq Start (MHz)") == ("freq start", "mhz")
    assert field_of("Recording Date & Time") == "recorded_at"
    assert field_of("IQ Duration (seconds)") == "duration"
    assert field_of("Center Frequency (MHz)") == "center"
    assert field_of("collection  EVENT") == "collection"
    assert field_of("Band") == ""


def test_row_goes_into_the_table_with_the_sheets_columns(tmp_path):
    path = protocol_book(tmp_path / "Nemo UL test.xlsm")
    assert package_problems(path) == []
    [dest] = append_rows_openpyxl(path, [_row("iq_20261214_074208_0001.wav")])
    assert dest == 6
    assert package_problems(path) == []
    wb = load_workbook(path)
    ws = wb["Cellular Protocol"]
    table = ws.tables["CellularProtocol"]
    assert table.ref == "A1:O6" and table.autoFilter.ref == "A1:O6"
    assert ws.max_column == 15, "no columns added outside the table"
    values = {HEADERS[c - 1]: ws.cell(6, c).value for c in range(1, 16)}
    assert values["Freq Start (MHz)"] == 911 and values["Freq Stop (MHz)"] == 913
    assert values["Center Frequency (MHz)"] == f"={CENTER}"
    assert values["Bandwidth (MHz)"] == f"={WIDTH}"
    assert values["Sensor"] == "CRFS 100-18"
    assert values["IQ Recording"] == "iq_20261214_074208_0001.wav"
    assert values["IQ Duration (seconds)"] == 10
    stamp = values["Recording Date & Time"]
    assert isinstance(stamp, datetime)
    assert stamp == datetime(2026, 12, 14, 7, 42, 8).replace(tzinfo=__import__("datetime").timezone.utc).astimezone().replace(tzinfo=None)
    assert values["Notes"] == "Collection: 2G · Class: 2G IDLE"
    assert values["Band"] is None, "911-913 MHz is in none of the band rows"
    assert ws.row_dimensions[6].height == 54
    assert ws.auto_filter.ref is None
    wb.close()


def test_band_columns_copied_from_the_row_that_holds_the_range(tmp_path):
    path = protocol_book(tmp_path / "book.xlsx")
    append_rows_openpyxl(path, [_row("iq_20261214_080000_0001.wav", 930, 932, cls="2G Call")])
    [dest] = append_rows_openpyxl(path, [_row("iq_20261214_080100_0001.wav", 2115, 2120)])
    assert dest == 7
    wb = load_workbook(path)
    ws = wb["Cellular Protocol"]
    assert [ws.cell(6, c).value for c in range(1, 5)] == ["900 MHz (B8)", "GSM", "DL", "FDD"]
    assert [ws.cell(7, c).value for c in range(1, 3)] == ["2100 MHz (B1)", "WCDMA"]
    assert ws.cell(6, 5).value == 930
    assert ws.cell(5, 10).value is None, "the band rows themselves are not used up"
    assert ws.tables["CellularProtocol"].ref == "A1:O7"
    wb.close()
    assert package_problems(path) == []


def test_same_recording_parts_merge_into_one_row(tmp_path):
    path = protocol_book(tmp_path / "book.xlsx")
    append_rows_openpyxl(path, [_row("iq_20261214_074208_0001.wav")])
    [dest] = append_rows_openpyxl(path, [_row("iq_20261214_074208_0001.wav\niq_20261214_074208_0002.wav")])
    assert dest == 6
    wb = load_workbook(path)
    assert wb["Cellular Protocol"].tables["CellularProtocol"].ref == "A1:O6"
    wb.close()


def test_damaged_layout_is_cleaned_on_the_next_write(tmp_path):
    """Rows 1.23.1 put under the table join it, and the illegal sheet filter goes."""
    path = protocol_book(tmp_path / "book.xlsx", broken_tail=True)
    [dest] = append_rows_openpyxl(path, [_row("iq_20261214_090000_0001.wav")])
    assert dest == 8
    assert package_problems(path) == []
    wb = load_workbook(path)
    ws = wb["Cellular Protocol"]
    assert ws.tables["CellularProtocol"].ref == "A1:O8"
    wb.close()


def test_sheet_with_iq_column_but_no_notes_gets_table_columns(tmp_path):
    path = tmp_path / "plain.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Log"
    ws.append(["Freq Start (MHz)", "Freq Stop (MHz)", "IQ Recording"])
    ws.append([900, 910, "old.wav"])
    ws.add_table(Table(displayName="Log", ref="A1:C2"))
    wb.save(path)
    row = ExcelRow(**{**_row("iq_20261214_074208_0001.wav").__dict__, "worksheet": "Log"})
    assert append_rows_openpyxl(path, [row]) == [3]
    assert package_problems(path) == []
    wb = load_workbook(path)
    ws = wb["Log"]
    assert ws.tables["Log"].ref == "A1:E3"
    assert [ws.cell(1, c).value for c in (4, 5)] == ["Collection Event", "Class"]
    assert [ws.cell(3, c).value for c in (1, 3, 4, 5)] == [911, "iq_20261214_074208_0001.wav", "2G", "2G IDLE"]
    wb.close()


def test_backup_names_never_chain():
    chained = "Nemo UL test.crfs-backup-20261209-145405.crfs-backup-20261209-150309.crfs-backup-20261209-162155"
    assert original_stem(chained) == "Nemo UL test"
    assert is_backup_name(Path(chained + ".xlsm"))
    assert not is_backup_name(Path("Nemo UL test.xlsm"))
    assert original_of_backup(Path("C:/x") / (chained + ".xlsm")).name == "Nemo UL test.xlsm"


def test_backup_of_a_backup_is_named_from_the_original(tmp_path):
    book = tmp_path / "Nemo UL test.crfs-backup-20261209-145405.xlsm"
    book.write_bytes(b"x")
    first = backup_path_for(book, "20261214-090000")
    assert first.name == "Nemo UL test.crfs-backup-20261214-090000.xlsm"
    first.write_bytes(b"x")
    assert backup_path_for(book, "20261214-090000").name == "Nemo UL test.crfs-backup-20261214-090000-2.xlsm"


def test_queue_flush_backup_and_valid_package(tmp_path):
    path = protocol_book(tmp_path / "Book.crfs-backup-20261209-145405.xlsm")
    store = ExcelLogStore(tmp_path / "excel_log.json")
    store.enqueue(pending_from_row(workbook=path, row=_row("iq_20261214_074208_0001.wav")))
    assert flush_excel_queue(store) == (1, 0)
    backups = [p.name for p in tmp_path.glob("*.xlsm") if p != path]
    assert len(backups) == 1 and re.fullmatch(r"Book\.crfs-backup-\d{8}-\d{6}\.xlsm", backups[0])
    assert package_problems(path) == []


@pytest.mark.skipif(os.environ.get("CRFS_EXCEL_COM_CHECK") != "1", reason="opens a private hidden Excel; set CRFS_EXCEL_COM_CHECK=1")
def test_excel_opens_written_copy_without_repair(tmp_path):
    """A separate, hidden Excel instance (DispatchEx) opens the written copy; the tables must survive."""
    win32 = pytest.importorskip("win32com.client")
    import pythoncom

    path = protocol_book(tmp_path / "book.xlsm")
    append_rows_openpyxl(path, [_row("iq_20261214_074208_0001.wav"), _row("iq_20261214_080000_0001.wav", 930, 932)])
    copy = tmp_path / "copy.xlsm"
    shutil.copy2(path, copy)
    pythoncom.CoInitialize()
    app = win32.DispatchEx("Excel.Application")
    try:
        app.Visible = False
        app.DisplayAlerts = False
        book = app.Workbooks.Open(str(copy), UpdateLinks=0, ReadOnly=True, CorruptLoad=0)
        try:
            sheet = book.Worksheets("Cellular Protocol")
            assert int(sheet.ListObjects.Count) == 1
            assert str(sheet.ListObjects(1).Range.Address) == "$A$1:$O$7"
            assert int(book.Worksheets("Reference").Shapes.Count) == 1
            assert "Repaired" not in str(book.Name)
        finally:
            book.Close(SaveChanges=False)
    finally:
        app.Quit()
        pythoncom.CoUninitialize()
