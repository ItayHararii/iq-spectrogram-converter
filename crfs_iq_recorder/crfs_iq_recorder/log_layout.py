"""Where an IQ log row goes in a user's sheet: header matching, values, template rows.

Collection workbooks name their columns freely ("Freq Start (MHz)",
"Recording Date & Time", "IQ Duration (seconds)"), so headers are matched by
meaning, case/space-insensitively, with the unit in brackets read as the unit
the sheet wants. Shared by the openpyxl and Excel COM writers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from .collection_catalog import (
    HEADER_CLASS,
    HEADER_COLLECTION,
    HEADER_IQ,
    HEADER_PLAY_START,
    HEADER_SENSOR,
    HEADER_START,
    HEADER_STOP,
)
from .frequency import FreqTextStyle, format_freq_text

COLLECTION = "collection"
CLASS = "class"
START = "start"
STOP = "stop"
CENTER = "center"
BANDWIDTH = "bandwidth"
SENSOR = "sensor"
IQ = "iq"
DURATION = "duration"
RECORDED_AT = "recorded_at"
NOTES = "notes"
PLAY_START = "play_start"

_SYNONYMS: dict[str, set[str]] = {
    COLLECTION: {"collection event", "collection", "event", "collection name"},
    CLASS: {"class", "target class", "signal class"},
    START: {"freq start", "frequency start", "start freq", "start frequency", "start", "f start", "fstart", "low freq", "freq low"},
    STOP: {"freq stop", "frequency stop", "stop freq", "stop frequency", "stop", "f stop", "fstop", "freq end", "end freq", "end frequency", "high freq", "freq high"},
    CENTER: {"center frequency", "centre frequency", "center freq", "centre freq", "center", "centre", "fc"},
    BANDWIDTH: {"bandwidth", "bw", "span"},
    SENSOR: {"sensor", "sensor name"},
    IQ: {"iq recording", "iq recordings", "iq file", "iq files", "iq filename", "iq file name", "iq", "recording", "recordings"},
    DURATION: {"iq duration", "duration", "recording duration", "iq length"},
    RECORDED_AT: {"recording date and time", "recording date time", "recording time", "recording date", "date and time", "date time", "recorded at", "timestamp", "time"},
    NOTES: {"notes", "note", "comments", "comment", "remarks"},
    PLAY_START: {"playback start"},
}
# Columns that describe a band (copied from the protocol row whose range holds the recording).
DESCRIPTIVE = {"band", "rat", "technology", "tech", "direction", "duplex", "link", "standard"}
# Headers the writer adds when a sheet has no IQ column at all (an empty or unrelated sheet).
ADD_HEADERS = {
    COLLECTION: HEADER_COLLECTION,
    CLASS: HEADER_CLASS,
    START: HEADER_START,
    STOP: HEADER_STOP,
    SENSOR: HEADER_SENSOR,
    IQ: HEADER_IQ,
}
_FREQ_UNITS = {"hz": 1.0, "khz": 1e3, "mhz": 1e6, "ghz": 1e9}
_SECOND_UNITS = {"s": 1.0, "sec": 1.0, "secs": 1.0, "second": 1.0, "seconds": 1.0, "ms": 1e-3, "min": 60.0, "minutes": 60.0}
_UNIT = re.compile(r"[\(\[]\s*([^\)\]]*?)\s*[\)\]]\s*$")
_STEM_UTC = re.compile(r"(?:^|_)(\d{8})_(\d{6})(?:_|\.|$)")
DATETIME_FORMAT = "yyyy-mm-dd hh:mm:ss"


def split_header(value: Any) -> tuple[str, str]:
    """(meaning, unit): 'Freq Start (MHz)' -> ('freq start', 'mhz')."""
    text = str(value or "").strip()
    unit = ""
    match = _UNIT.search(text)
    if match:
        unit = match.group(1).strip().casefold()
        text = text[: match.start()]
    text = text.casefold().replace("&", " and ")
    text = re.sub(r"[^0-9a-z]+", " ", text)
    return re.sub(r"\s+", " ", text).strip(), unit


def field_of(value: Any) -> str:
    base, _unit = split_header(value)
    if not base:
        return ""
    for name, words in _SYNONYMS.items():
        if base in words:
            return name
    return ""


@dataclass(frozen=True)
class Column:
    col: int
    header: str
    unit: str = ""
    formula: str = ""


@dataclass
class Layout:
    columns: dict[str, Column] = field(default_factory=dict)
    descriptive: list[int] = field(default_factory=list)
    # Fields with data but no column; written into Notes when the sheet has one.
    homeless: list[str] = field(default_factory=list)

    def col(self, name: str) -> int:
        item = self.columns.get(name)
        return item.col if item else 0


def resolve_layout(headers: list[Any], *, first_col: int = 1, last_col: int | None = None, formulas: dict[int, str] | None = None) -> Layout:
    """Match row-1 headers (1-based columns first_col..last_col) to log fields; first match wins."""
    formulas = formulas or {}
    last = len(headers) if last_col is None else min(last_col, len(headers))
    layout = Layout()
    for col in range(max(1, first_col), last + 1):
        value = headers[col - 1]
        if value in (None, ""):
            continue
        name = field_of(value)
        base, unit = split_header(value)
        if name and name not in layout.columns:
            layout.columns[name] = Column(col=col, header=str(value).strip(), unit=unit, formula=formulas.get(col, ""))
        elif not name and base in DESCRIPTIVE:
            layout.descriptive.append(col)
    return layout


def plan_missing(layout: Layout, data: dict[str, Any]) -> list[str]:
    """Headers to add. A sheet without an IQ column gets the standard log columns.

    A sheet that already logs IQ files keeps its own layout: collection event
    and class go into its Notes column instead of new columns; only a sheet
    without Notes gets them as columns.
    """
    if IQ not in layout.columns:
        return [ADD_HEADERS[name] for name in ADD_HEADERS if name not in layout.columns and not _has_freq(layout, name)]
    missing = [name for name in (COLLECTION, CLASS) if name not in layout.columns and data.get(name)]
    if not missing:
        return []
    if NOTES in layout.columns:
        layout.homeless = missing
        return []
    return [ADD_HEADERS[name] for name in missing]


def _has_freq(layout: Layout, name: str) -> bool:
    return name in (START, STOP) and (START in layout.columns or STOP in layout.columns or CENTER in layout.columns)


def capture_start_from_name(filename: str) -> datetime | None:
    """Local wall-clock start from the UTC stamp in a sensor file name (iq_YYYYMMDD_HHMMSS_...)."""
    match = _STEM_UTC.search(str(filename or ""))
    if not match:
        return None
    try:
        utc = datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return utc.astimezone().replace(tzinfo=None)


def _number(value: float) -> float | int:
    rounded = round(value, 6)
    return int(rounded) if abs(rounded - round(rounded)) < 1e-9 else rounded


def freq_value(hz: int, column: Column, style: FreqTextStyle) -> Any:
    scale = _FREQ_UNITS.get(column.unit)
    if scale:
        return _number(hz / scale)
    return format_freq_text(int(hz), style)


def duration_value(seconds: float, column: Column) -> Any:
    scale = _SECOND_UNITS.get(column.unit)
    if scale is None and column.unit:
        return f"{_number(seconds)} seconds"
    return _number(seconds / (scale or 1.0))


def cell_to_hz(value: Any, unit: str) -> float | None:
    """A frequency cell in a column with this unit, in Hz (None when not a number)."""
    if isinstance(value, bool) or value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([kKmMgG]?[hH][zZ])?\s*", str(value))
        if not match:
            return None
        number = float(match.group(1))
        if match.group(2):
            return number * _FREQ_UNITS[match.group(2).casefold()]
    return number * _FREQ_UNITS.get(unit, 1e6 if unit == "" else 1.0)


def row_values(layout: Layout, *, collection: str, target_class: str, start_hz: int, end_hz: int,
               start_style: FreqTextStyle, stop_style: FreqTextStyle, sensor: str,
               duration_s: float | None, recorded_at: datetime | None) -> dict[int, tuple[Any, str | None]]:
    """{column: (value, number format or None)} for a new row. IQ, spectrogram and legacy playback columns are the caller's."""
    out: dict[int, tuple[Any, str | None]] = {}
    cols = layout.columns

    def put(name: str, value: Any, fmt: str | None = None) -> None:
        column = cols.get(name)
        if column is None or value in (None, ""):
            return
        out[column.col] = (value, fmt)

    put(COLLECTION, collection)
    put(CLASS, target_class)
    if START in cols:
        put(START, freq_value(start_hz, cols[START], start_style))
    if STOP in cols:
        put(STOP, freq_value(end_hz, cols[STOP], stop_style))
    for name, hz in ((CENTER, (start_hz + end_hz) / 2), (BANDWIDTH, end_hz - start_hz)):
        column = cols.get(name)
        if column is None:
            continue
        if column.formula:
            out[column.col] = ("=" + column.formula.lstrip("="), None)
        elif hz > 0:
            out[column.col] = (freq_value(int(round(hz)), column, start_style), None)
    put(SENSOR, sensor)
    if DURATION in cols and duration_s is not None:
        put(DURATION, duration_value(float(duration_s), cols[DURATION]))
    if recorded_at is not None:
        put(RECORDED_AT, recorded_at, DATETIME_FORMAT)
    notes = []
    for name in layout.homeless:
        text = collection if name == COLLECTION else target_class if name == CLASS else ""
        if text:
            notes.append(f"{'Collection' if name == COLLECTION else 'Class'}: {text}")
    if notes:
        put(NOTES, " · ".join(notes))
    return out


def template_row(layout: Layout, rows: Iterable[tuple[int, dict[int, Any]]], start_hz: int, end_hz: int) -> int:
    """The narrowest data row whose Freq Start..Stop holds the recording (0 when none)."""
    start, stop = layout.columns.get(START), layout.columns.get(STOP)
    if start is None or stop is None or not layout.descriptive:
        return 0
    best, best_width = 0, None
    for row, values in rows:
        low = cell_to_hz(values.get(start.col), start.unit)
        high = cell_to_hz(values.get(stop.col), stop.unit)
        if low is None or high is None or high < low:
            continue
        if low <= start_hz and end_hz <= high:
            width = high - low
            if best_width is None or width < best_width:
                best, best_width = row, width
    return best


def used(value: Any) -> bool:
    """A cell that holds data (a calculated-column formula alone does not make a row used)."""
    if value in (None, ""):
        return False
    return not (isinstance(value, str) and value.startswith("="))
