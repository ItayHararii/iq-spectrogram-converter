"""Logging into .xlsx workbooks and into any sheet the user picks."""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook, load_workbook

from crfs_iq_recorder.collection_catalog import load_workbook_catalog
from crfs_iq_recorder.excel_log import ExcelLogStore, flush_excel_queue, pending_from_row
from crfs_iq_recorder.excel_writer import ExcelRow, append_rows_openpyxl
from crfs_iq_recorder.frequency import FreqTextStyle

from test_collection_excel import HEADERS
from test_gui_smoke import qapp  # noqa: F401  (fixture)


def _plain_book(path: Path) -> Path:
    wb = Workbook()
    wb.active.title = "Summary"
    wb["Summary"]["A1"] = "Notes only"
    wb.create_sheet("Uplink")
    log = wb.create_sheet("Log")
    log.append(HEADERS)
    log.append(["Park", "LTE", "900 MHz", "910 MHz", "", "", "R100", "", "", "", "", "", ""])
    hidden = wb.create_sheet("Old")
    hidden.sheet_state = "hidden"
    wb.save(path)
    return path


def _row(sheet: str, name: str = "iq_1.wav") -> ExcelRow:
    style = FreqTextStyle("MHz", True)
    return ExcelRow(
        worksheet=sheet,
        collection_event="Rehovot Park",
        target_class="Drone",
        start_hz=901_000_000,
        end_hz=903_000_000,
        start_style=style,
        stop_style=style,
        sensor="R100",
        filename=name,
    )


def test_catalog_lists_every_visible_sheet(tmp_path):
    catalog = load_workbook_catalog(_plain_book(tmp_path / "log.xlsx"))
    assert catalog.sheet_names == ("Summary", "Uplink", "Log")
    assert catalog.worksheets == ("Log",)
    assert [m.target_class for m in catalog.mappings] == ["LTE"]


def test_xlsx_row_written_and_still_opens_as_xlsx(tmp_path):
    path = _plain_book(tmp_path / "log.xlsx")
    append_rows_openpyxl(path, [_row("Log")])
    import zipfile

    with zipfile.ZipFile(path) as archive:
        types = archive.read("[Content_Types].xml").decode()
    assert "macroEnabled" not in types
    wb = load_workbook(path)
    assert wb["Log"].cell(wb["Log"].max_row, 9).value == "iq_1.wav"
    wb.close()


def test_selected_empty_sheet_gets_headers_and_row(tmp_path):
    path = _plain_book(tmp_path / "log.xlsx")
    append_rows_openpyxl(path, [_row("Uplink")])
    wb = load_workbook(path)
    ws = wb["Uplink"]
    header = [cell.value for cell in ws[1] if cell.value]
    assert header[:2] == ["Collection Event", "Class"]
    assert "IQ Recording" in header
    values = {header[i]: ws.cell(2, i + 1).value for i in range(len(header))}
    assert values["Class"] == "Drone"
    assert values["Freq Start"] == "901 MHz"
    assert values["IQ Recording"] == "iq_1.wav"
    assert wb["Log"].max_row == 2
    wb.close()


def test_sheet_with_other_headers_keeps_them(tmp_path):
    path = _plain_book(tmp_path / "log.xlsx")
    append_rows_openpyxl(path, [_row("Summary")])
    wb = load_workbook(path)
    ws = wb["Summary"]
    assert ws["A1"].value == "Notes only"
    assert ws["B1"].value == "Collection Event"
    wb.close()


def test_xlsx_queue_flush_makes_backup(tmp_path):
    path = _plain_book(tmp_path / "log.xlsx")
    store = ExcelLogStore(tmp_path / "excel_log.json")
    store.enqueue(pending_from_row(workbook=path, row=_row("Uplink")))
    written, _left = flush_excel_queue(store)
    assert written == 1
    backups = list(tmp_path.glob("log.crfs-backup-*.xlsx"))
    assert len(backups) == 1
    assert load_workbook(backups[0])["Uplink"].max_row == 1


def test_gui_lists_sheets_and_logs_into_chosen_one(qapp, tmp_path):
    from crfs_iq_recorder.gui import MainWindow

    path = _plain_book(tmp_path / "log.xlsx")
    window = MainWindow(demo=True)
    try:
        assert "xlsm" not in window.excel_check.text()
        window.excel_check.setChecked(True)
        assert window._load_workbook(str(path), quiet=True)
        sheets = [window.sheet_combo.itemText(i) for i in range(window.sheet_combo.count())]
        assert sheets == ["Summary", "Uplink", "Log"]
        assert [window.class_combo.itemText(i) for i in range(window.class_combo.count())] == ["LTE"]
        window.sheet_combo.setCurrentText("Uplink")
        assert window._conn.excel_sheets[str(path)] == "Uplink"
        window._load_workbook(str(path), quiet=True)
        assert window.sheet_combo.currentText() == "Uplink"
        window.class_combo.setCurrentText("Drone")
        window._settle_s = 0
        window._stable_needed = 2
        window._demo_parts = 1
        window.mode_start.setChecked(True)
        window.unit_combo.setCurrentText("MHz")
        window.field_a.setText("1616")
        window.field_b.setText("1626")
        window.time_edit.setText("0.05")
        window._on_start()
        qapp.processEvents()
        window._record_timer.stop()
        if window._recording_active:
            window._on_recording_time_elapsed()
        qapp.processEvents()
        for _ in range(4):
            window._poll_collection_files()
        qapp.processEvents()
        for _ in range(50):
            if window._excel_store.pending_count() == 0:
                break
            qapp.processEvents()
        wb = load_workbook(path)
        ws = wb["Uplink"]
        header = [cell.value for cell in ws[1]]
        assert ws.max_row >= 2
        assert ws.cell(2, header.index("Class") + 1).value == "Drone"
        wb.close()
    finally:
        window._watch_timer.stop()
        window._record_timer.stop()
        window._catalog_watch.stop()
        window.close()
        qapp.processEvents()
