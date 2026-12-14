"""Append IQ rows to a collection workbook with openpyxl. Preserves VBA."""

from __future__ import annotations

import os
import re
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from openpyxl.worksheet.worksheet import Worksheet

from . import log_layout
from .collection_catalog import (
    HEADER_PLAY_END,
    HEADER_PLAY_TIME,
)
from .frequency import FreqTextStyle
from .recording_history import join_iq_filenames, sort_iq_filenames, split_iq_filenames

_BACKUP_SUFFIX = re.compile(r"(?:\.crfs-backup-\d{8}-\d{6}(?:-\d+)?)+$", re.IGNORECASE)


def original_stem(stem: str) -> str:
    """'Book.crfs-backup-20261209-145405.crfs-backup-...' -> 'Book'."""
    return _BACKUP_SUFFIX.sub("", stem) or stem


def is_backup_name(path: Path | str) -> bool:
    return bool(_BACKUP_SUFFIX.search(Path(path).stem))


def original_of_backup(path: Path | str) -> Path:
    """The workbook a backup copy was made from (same folder, backup stamps removed)."""
    file = Path(path)
    return file.with_name(f"{original_stem(file.stem)}{file.suffix}")


def backup_path_for(workbook: Path, stamp: str) -> Path:
    """A fresh backup name built from the original stem, so backups never chain names."""
    stem = original_stem(workbook.stem)
    target = workbook.with_name(f"{stem}.crfs-backup-{stamp}{workbook.suffix}")
    serial = 1
    while target.exists():
        serial += 1
        target = workbook.with_name(f"{stem}.crfs-backup-{stamp}-{serial}{workbook.suffix}")
    return target


def iq_column(headers: list[Any]) -> int:
    """1-based IQ file-name column of a header row (0 when none)."""
    return log_layout.resolve_layout(list(headers)).col(log_layout.IQ)


class ExcelBusyError(Exception):
    """Workbook is locked, Excel is busy, or the file cannot be saved now."""


def _load_workbook(path: Path, **kwargs):
    # openpyxl (plus numpy, which it imports) takes ~0.7 s to load. Import it
    # only when a workbook is actually read so the main window opens first.
    from openpyxl import load_workbook

    return load_workbook(path, **kwargs)


@dataclass(frozen=True)
class ExcelRow:
    worksheet: str
    collection_event: str
    target_class: str
    start_hz: int
    end_hz: int
    start_style: FreqTextStyle
    stop_style: FreqTextStyle
    sensor: str
    filename: str
    local_path: str = ""
    remote_path: str = ""
    sensor_id: str = ""
    duration_s: float | None = None
    record_id: str = ""
    group_key: str = ""
    # Local wall-clock start (ISO). Empty: taken from the UTC stamp in the file name.
    recorded_at: str = ""


def backup_workbook(path: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    from shutil import copy2

    copy2(path, dest)
    return dest


def _header_map(ws: Worksheet) -> dict[str, int]:
    found: dict[str, int] = {}
    for col in range(1, (ws.max_column or 1) + 1):
        name = ws.cell(1, col).value
        text = str(name).strip() if name is not None else ""
        if text and text not in found:
            found[text] = col
    return found


# Consecutive empty rows after which a streamed (read-only) scan stops. A
# workbook whose used range was dragged to row 1,048,576 by stray formatting
# must not cost a million-row walk on every flush.
EMPTY_ROW_RUN_LIMIT = 2000


def _populated_cells(ws: Worksheet) -> list[tuple[int, int, Any]]:
    """(row, col, value) for cells that hold a value, without creating cells.

    ``ws.cell(row, col)`` materialises a Cell for every coordinate it touches,
    so walking ``range(1, ws.max_row + 1)`` on a sheet whose used range reaches
    the bottom of Excel creates ~14 million objects and takes tens of seconds.
    openpyxl keeps the loaded cells in ``ws._cells``; fall back to the slow walk
    only when that attribute is missing (foreign worksheet implementations).
    """
    cells = getattr(ws, "_cells", None)
    if isinstance(cells, dict):
        return [
            (row, col, cell.value)
            for (row, col), cell in cells.items()
            if cell.value not in (None, "")
        ]
    out: list[tuple[int, int, Any]] = []
    for row in range(1, (ws.max_row or 1) + 1):
        for col in range(1, (ws.max_column or 1) + 1):
            value = ws.cell(row, col).value
            if value not in (None, ""):
                out.append((row, col, value))
    return out


def _last_used_row(ws: Worksheet, columns: int) -> int:
    last = 1
    for row, col, _value in _populated_cells(ws):
        if col <= columns and row > last:
            last = row
    return last


def existing_iq_names(ws: Worksheet, headers: dict[str, int]) -> set[str]:
    iq_col = iq_column(_header_values(headers))
    if not iq_col:
        return set()
    names: set[str] = set()
    for row, col, value in _populated_cells(ws):
        if col != iq_col or row < 2:
            continue
        for name in split_iq_filenames(value):
            names.add(name)
    return names


def _copy_row_style(ws: Worksheet, src_row: int, dest_row: int, columns: int) -> None:
    src_dim = ws.row_dimensions[src_row]
    dest_dim = ws.row_dimensions[dest_row]
    if src_dim.height:
        dest_dim.height = src_dim.height
    for col in range(1, columns + 1):
        src = ws.cell(src_row, col)
        dest = ws.cell(dest_row, col)
        if src.has_style:
            dest.font = copy(src.font)
            dest.border = copy(src.border)
            dest.fill = copy(src.fill)
            dest.number_format = src.number_format
            dest.protection = copy(src.protection)
            dest.alignment = copy(src.alignment)


def _set_iq_cell(cell, filename: str, local_path: str) -> None:
    from openpyxl.styles import Alignment

    names = split_iq_filenames(filename)
    cell.value = join_iq_filenames(names) if names else filename
    align = copy(cell.alignment) if cell.has_style else Alignment()
    align.wrap_text = True
    align.vertical = "center"
    cell.alignment = align
    local = Path(local_path) if local_path else None
    if len(names) <= 1 and local is not None and local.is_file():
        cell.hyperlink = str(local.resolve())
    elif cell.hyperlink:
        cell.hyperlink = None


def _fit_iq_row(ws: Worksheet, row: int, filename: str) -> None:
    """Make the row tall enough for one line per part, never shorter than the
    sheet's own rows (the template row copied into it may be taller)."""
    lines = max(1, len(split_iq_filenames(filename) or [filename]))
    current = ws.row_dimensions[row].height or 0
    ws.row_dimensions[row].height = max(18, 16 * lines + 4, current)


def format_playback_duration(duration_s: float | None) -> str | None:
    """Plain text for Playback Start, for example '2 seconds'."""
    if duration_s is None:
        return None
    try:
        value = float(duration_s)
    except (TypeError, ValueError):
        return None
    if value != value or value < 0:
        return None
    if abs(value - round(value)) < 1e-6:
        number = str(int(round(value)))
    else:
        number = f"{value:g}"
    return f"{number} seconds"


def _set_iq_duration_cell(cell, duration_s: float | None) -> None:
    text = format_playback_duration(duration_s)
    if text is None:
        return
    cell.value = text
    cell.number_format = "General"


def _header_values(headers: dict[str, int]) -> list[Any]:
    values: list[Any] = [None] * (max(headers.values()) if headers else 0)
    for text, col in headers.items():
        values[col - 1] = text
    return values


def find_row_with_iq_names(ws: Worksheet, names: list[str]) -> int | None:
    iq_col = iq_column(_header_values(_header_map(ws)))
    if not iq_col:
        return None
    wanted = {name.casefold() for name in names if name}
    if not wanted:
        return None
    hits = [
        row
        for row, col, value in _populated_cells(ws)
        if col == iq_col and row >= 2
        and any(name.casefold() in wanted for name in split_iq_filenames(value))
    ]
    return min(hits) if hits else None


def missing_log_headers(headers: dict[str, int]) -> list[str]:
    """Standard log columns the header row has no column for (matched by meaning, not exact text)."""
    texts = list(headers)
    layout = log_layout.resolve_layout(texts)
    return log_layout.plan_missing(layout, {})


def _ranges_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def header_table(ws: Worksheet):
    """The Excel Table whose header row is row 1 (the sheet's log table), else None."""
    from openpyxl.utils.cell import range_boundaries

    for table in ws.tables.values():
        try:
            min_col, min_row, _max_col, _max_row = range_boundaries(str(table.ref))
        except (TypeError, ValueError):
            continue
        if min_row == 1 and (table.headerRowCount is None or int(table.headerRowCount) > 0):
            return table
    return None


def _table_formulas(table, min_col: int) -> dict[int, str]:
    out: dict[int, str] = {}
    for offset, column in enumerate(table.tableColumns or []):
        formula = getattr(column, "calculatedColumnFormula", None)
        text = getattr(formula, "attr_text", None) if formula is not None else None
        if text:
            out[min_col + offset] = str(text)
    return out


def _add_table_column(ws: Worksheet, table, name: str) -> int | None:
    """Widen the table by one column titled ``name``; None when the cell right of it is taken."""
    from openpyxl.utils import get_column_letter
    from openpyxl.utils.cell import range_boundaries
    from openpyxl.worksheet.table import TableColumn

    min_col, min_row, max_col, max_row = range_boundaries(str(table.ref))
    col = max_col + 1
    for row in range(min_row, max_row + 1):
        if ws.cell(row, col).value not in (None, ""):
            return None
    new_box = (min_col, min_row, col, max_row)
    for other in ws.tables.values():
        if other is not table and _ranges_overlap(new_box, range_boundaries(str(other.ref))):
            return None
    taken = {str(c.name).casefold() for c in table.tableColumns}
    if name.casefold() in taken:
        return None
    ws.cell(min_row, col).value = name
    header = ws.cell(min_row, max_col)
    if header.has_style:
        target = ws.cell(min_row, col)
        target.font = copy(header.font)
        target.fill = copy(header.fill)
        target.border = copy(header.border)
        target.alignment = copy(header.alignment)
    next_id = max((int(c.id) for c in table.tableColumns), default=0) + 1
    table.tableColumns.append(TableColumn(id=next_id, name=name))
    _set_table_ref(table, f"{get_column_letter(min_col)}{min_row}:{get_column_letter(col)}{max_row}")
    return col


def _set_table_ref(table, ref: str) -> None:
    table.ref = ref
    if table.autoFilter is not None:
        table.autoFilter.ref = ref


def _clear_filter_over_tables(ws: Worksheet) -> None:
    """A sheet AutoFilter may not overlap a table: Excel 'repairs' the file by deleting the table."""
    from openpyxl.utils.cell import range_boundaries

    ref = str(getattr(ws.auto_filter, "ref", "") or "")
    if not ref:
        return
    try:
        box = range_boundaries(ref)
    except (TypeError, ValueError):
        ws.auto_filter.ref = None
        return
    if any(_ranges_overlap(box, range_boundaries(str(t.ref))) for t in ws.tables.values()):
        ws.auto_filter.ref = None
        ws.auto_filter.filterColumn = []
        ws.auto_filter.sortState = None


def ensure_log_headers(ws: Worksheet, data: dict[str, Any] | None = None) -> dict[str, int]:
    """Exact-text header map of row 1 after adding the log columns this sheet lacks.

    A sheet without an IQ column (an empty one included) gets the standard
    columns in empty row-1 cells, as new table columns when row 1 is an Excel
    Table's header. Nothing is overwritten.
    """
    _layout, _table = _prepare_layout(ws, data or {})
    return _header_map(ws)


def _prepare_layout(ws: Worksheet, data: dict[str, Any]) -> tuple[log_layout.Layout, Any]:
    from openpyxl.utils.cell import range_boundaries

    table = header_table(ws)
    first_col, last_col, formulas = 1, None, {}
    if table is not None:
        first_col, _r, last_col, _r2 = range_boundaries(str(table.ref))
        formulas = _table_formulas(table, first_col)
    headers = [ws.cell(1, col).value for col in range(1, (ws.max_column or 1) + 1)]
    layout = log_layout.resolve_layout(headers, first_col=first_col, last_col=last_col, formulas=formulas)
    missing = log_layout.plan_missing(layout, data)
    if not missing:
        return layout, table
    for name in missing:
        col = _add_table_column(ws, table, name) if table is not None else None
        if col is None:
            col = max([c.col for c in layout.columns.values()] + [first_col - 1, *_filled_header_cols(ws)])
            col += 1
            while ws.cell(1, col).value not in (None, ""):
                col += 1
            ws.cell(1, col).value = name
        if table is not None:
            first_col, _r, last_col, _r2 = range_boundaries(str(table.ref))
            last_col = max(last_col, col)
    headers = [ws.cell(1, col).value for col in range(1, (ws.max_column or 1) + 1)]
    layout = log_layout.resolve_layout(headers, first_col=first_col, last_col=last_col, formulas=formulas)
    log_layout.plan_missing(layout, data)
    return layout, table


def _filled_header_cols(ws: Worksheet) -> list[int]:
    return [col for col in range(1, (ws.max_column or 1) + 1) if ws.cell(1, col).value not in (None, "")]


def _row_cells(ws: Worksheet, first_row: int, last_row: int, cols: list[int]) -> list[tuple[int, dict[int, Any]]]:
    out: list[tuple[int, dict[int, Any]]] = []
    if last_row < first_row or not cols:
        return out
    wanted = set(cols)
    for row in ws.iter_rows(min_row=first_row, max_row=last_row, min_col=min(cols), max_col=max(cols)):
        values = {cell.column: cell.value for cell in row if cell.column in wanted}
        out.append((row[0].row, values))
    return out


def _append_target(ws: Worksheet, table, layout: log_layout.Layout) -> int:
    """Row for a new record: the first free row of the log table (widened when full), else after the last used row."""
    from openpyxl.utils import get_column_letter
    from openpyxl.utils.cell import range_boundaries

    if table is None:
        columns = max([c.col for c in layout.columns.values()] + [1])
        return _last_used_row(ws, columns) + 1
    min_col, min_row, max_col, max_row = range_boundaries(str(table.ref))
    formula_cols = {c.col for c in layout.columns.values() if c.formula}
    cols = [col for col in range(min_col, max_col + 1) if col not in formula_cols]
    last = min_row
    for row, col, value in _populated_cells(ws):
        if row > last and col in cols and log_layout.used(value):
            last = row
    dest = last + 1
    if dest > max_row:
        box = (min_col, min_row, max_col, dest)
        clash = any(other is not table and _ranges_overlap(box, range_boundaries(str(other.ref))) for other in ws.tables.values())
        if not clash:
            _set_table_ref(table, f"{get_column_letter(min_col)}{min_row}:{get_column_letter(max_col)}{dest}")
    return dest


def append_iq_row(ws: Worksheet, row_data: ExcelRow) -> int:
    from openpyxl.utils import get_column_letter

    data = {log_layout.COLLECTION: row_data.collection_event, log_layout.CLASS: row_data.target_class}
    layout, table = _prepare_layout(ws, data)
    iq_col = layout.col(log_layout.IQ)
    columns = max(c.col for c in layout.columns.values())
    incoming = split_iq_filenames(row_data.filename) or [row_data.filename]
    found = find_row_with_iq_names(ws, incoming)
    if found:
        dest = found
        existing = split_iq_filenames(ws.cell(dest, iq_col).value)
        merged = join_iq_filenames(existing + incoming)
    else:
        dest = _append_target(ws, table, layout)
        style_from = dest - 1 if dest - 1 >= 2 else 1
        width = columns
        if table is not None:
            from openpyxl.utils.cell import range_boundaries

            width = max(width, range_boundaries(str(table.ref))[2])
        _copy_row_style(ws, style_from, dest, width)
        merged = join_iq_filenames(incoming)
        if layout.descriptive:
            first = 2
            rows = _row_cells(ws, first, dest - 1, [layout.col(log_layout.START), layout.col(log_layout.STOP), *layout.descriptive])
            template = log_layout.template_row(layout, rows, row_data.start_hz, row_data.end_hz)
            if template:
                for col in layout.descriptive:
                    value = ws.cell(template, col).value
                    if log_layout.used(value) and ws.cell(dest, col).value in (None, ""):
                        ws.cell(dest, col).value = value
        values = log_layout.row_values(
            layout,
            collection=row_data.collection_event,
            target_class=row_data.target_class,
            start_hz=row_data.start_hz,
            end_hz=row_data.end_hz,
            start_style=row_data.start_style,
            stop_style=row_data.stop_style,
            sensor=row_data.sensor,
            duration_s=row_data.duration_s,
            recorded_at=row_recorded_at(row_data),
        )
        for col, (value, fmt) in values.items():
            cell = ws.cell(dest, col)
            cell.value = value
            if fmt:
                cell.number_format = fmt
        headers = _header_map(ws)
        if HEADER_PLAY_END in headers:
            ws.cell(dest, headers[HEADER_PLAY_END]).value = None
        if HEADER_PLAY_TIME in headers:
            ws.cell(dest, headers[HEADER_PLAY_TIME]).value = None
    _set_iq_cell(ws.cell(dest, iq_col), merged, row_data.local_path)
    _fit_iq_row(ws, dest, merged)
    play = layout.col(log_layout.PLAY_START)
    if play and log_layout.DURATION not in layout.columns:
        _set_iq_duration_cell(ws.cell(dest, play), row_data.duration_s)
    if ws.tables:
        _clear_filter_over_tables(ws)
    else:
        ws.auto_filter.ref = f"A1:{get_column_letter(columns)}{dest if dest > 1 else _last_used_row(ws, columns)}"
    return dest


def row_recorded_at(row_data: ExcelRow):
    if row_data.recorded_at:
        from datetime import datetime

        try:
            return datetime.fromisoformat(row_data.recorded_at)
        except ValueError:
            pass
    names = split_iq_filenames(row_data.filename) or [row_data.filename]
    starts = [s for s in (log_layout.capture_start_from_name(n) for n in names) if s is not None]
    return min(starts) if starts else None


def workbook_has_iq_filename(path: Path, sheet: str, filename: str) -> bool:
    workbook = _load_workbook(path, read_only=True, data_only=True, keep_vba=False)
    try:
        if sheet not in workbook.sheetnames:
            return False
        ws = workbook[sheet]
        first = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None)
        if not first:
            return False
        iq_col = iq_column(list(first))
        if not iq_col:
            return False
        wanted = {name.casefold() for name in (split_iq_filenames(filename) or [filename]) if name}
        if not wanted:
            return False
        empty_run = 0
        for row in ws.iter_rows(min_row=2, min_col=iq_col, max_col=iq_col, values_only=True):
            value = row[0] if row else None
            if value in (None, ""):
                empty_run += 1
                if empty_run >= EMPTY_ROW_RUN_LIMIT:
                    break
                continue
            empty_run = 0
            names = split_iq_filenames(value)
            if any(name.casefold() in wanted for name in names):
                return True
        return False
    finally:
        workbook.close()


def append_rows_openpyxl(path: Path, rows: list[ExcelRow]) -> list[int]:
    if not rows:
        return []
    from .openpyxl_links import load_workbook_keeping_links

    try:
        # Spectrogram thumbnails (and any other linked picture) keep their click links.
        # keep_vba on a .xlsx makes openpyxl save it with the macro content type, which Excel refuses to open.
        workbook = load_workbook_keeping_links(path, keep_vba=path.suffix.casefold() == ".xlsm")
    except PermissionError as exc:
        raise ExcelBusyError(f"Could not open {path.name}. It may be open in Excel.") from exc
    try:
        written: list[int] = []
        for row in rows:
            if row.worksheet not in workbook.sheetnames:
                raise ValueError(f"Workbook has no worksheet named {row.worksheet!r}.")
            written.append(append_iq_row(workbook[row.worksheet], row))
        temp = path.with_name(f"{path.stem}.crfs-tmp-{os.getpid()}{path.suffix}")
        try:
            workbook.save(temp)
            os.replace(temp, path)
        except PermissionError as exc:
            raise ExcelBusyError(f"Could not save {path.name}. Excel may have it open.") from exc
        finally:
            try:
                if temp.exists():
                    temp.unlink()
            except OSError:
                pass
        return written
    finally:
        vba = getattr(workbook, "vba_archive", None)
        if vba is not None:
            try:
                vba.close()
            except Exception:
                pass
            workbook.vba_archive = None
        workbook.close()
