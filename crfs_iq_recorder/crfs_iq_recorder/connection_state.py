"""In-memory connection and last-used recording settings. Passwords are stored protected, not in logs."""

from __future__ import annotations

from dataclasses import dataclass, field

from .constants import (
    DEFAULT_BANDWIDTH_HZ,
    DEFAULT_CENTER_HZ,
    DEFAULT_END_HZ,
    DEFAULT_FREQ_UNIT,
    DEFAULT_PASSWORD,
    DEFAULT_RECORDED_TIME_S,
    DEFAULT_REPEAT_WAIT_S,
    DEFAULT_REPEAT_WAIT_UNIT,
    DEFAULT_RECORDING_FORMAT,
    DEFAULT_SFTP_PASSWORD,
    DEFAULT_SFTP_PORT,
    DEFAULT_SFTP_USERNAME,
    DEFAULT_START_HZ,
    DEFAULT_USERNAME,
    FORMAT_BY_ID,
    FREQ_UNITS,
)
from .frequency import FrequencyError, FrequencyPlan, from_center_bandwidth, from_start_end
from .paths import default_download_dir, is_cloud_path, remap_legacy_download_dir


def _persisted_download_dir(stored: str) -> str:
    folder = (stored or "").strip()
    if folder and is_cloud_path(folder):
        return str(default_download_dir())
    folder = remap_legacy_download_dir(folder) or str(default_download_dir())
    if is_cloud_path(folder):
        return str(default_download_dir())
    return folder


def _as_int(data: dict, key: str, default: int) -> int:
    try:
        return int(data.get(key, default))
    except (TypeError, ValueError):
        return default


def _as_float(data: dict, key: str, default: float) -> float:
    try:
        value = float(data.get(key, default))
    except (TypeError, ValueError):
        return default
    if value != value or value in (float("inf"), float("-inf")) or value <= 0:
        return default
    return value


def _as_wait_s(data: dict, key: str, default: float) -> float:
    try:
        value = float(data.get(key, default))
    except (TypeError, ValueError):
        return default
    if value != value or value in (float("inf"), float("-inf")) or value < 0:
        return default
    return value


@dataclass
class ConnectionState:
    host: str = ""
    http_port: str = ""
    use_https: bool = False
    username: str = DEFAULT_USERNAME
    http_password: str = DEFAULT_PASSWORD
    timeout: str = "30"
    sftp_port: str = str(DEFAULT_SFTP_PORT)
    sftp_username: str = DEFAULT_SFTP_USERNAME
    sftp_password: str = DEFAULT_SFTP_PASSWORD
    sftp_same_as_http: bool = False
    demo: bool = False
    download_dir: str = ""
    freq_unit: str = DEFAULT_FREQ_UNIT
    freq_mode: str = "center"
    center_hz: int = DEFAULT_CENTER_HZ
    bandwidth_hz: int = DEFAULT_BANDWIDTH_HZ
    start_hz: int = DEFAULT_START_HZ
    end_hz: int = DEFAULT_END_HZ
    recorded_time_s: float = DEFAULT_RECORDED_TIME_S
    recording_format: str = DEFAULT_RECORDING_FORMAT
    ui_theme: str = "light"
    ui_tab: str = "manual"  # "manual" or "excel": the workflow tab shown at start
    excel_enabled: bool = False
    excel_workbook: str = ""
    collection_event: str = ""
    # Worksheet the user picked for each logging workbook (path -> sheet name).
    excel_sheets: dict = field(default_factory=dict)
    repeat_mode: str = "off"
    repeat_count: int = 2
    repeat_wait_s: float = DEFAULT_REPEAT_WAIT_S
    repeat_wait_unit: str = DEFAULT_REPEAT_WAIT_UNIT
    # Off by default: the sensor's split WAVE parts are left as they are unless
    # the operator asks for one merged file per recording.
    merge_parts: bool = False
    # Manual recordings are copied off the sensor when they finish. Older
    # settings files have no key: that means on, so the Last recording card
    # does not show a download button.
    auto_download: bool = True

    def sftp_user(self) -> str:
        return (self.sftp_username or DEFAULT_SFTP_USERNAME).strip()

    def sftp_pass(self) -> str:
        return self.sftp_password

    def frequency_plan(self) -> FrequencyPlan:
        try:
            if self.freq_mode == "start_end":
                return from_start_end(int(self.start_hz), int(self.end_hz))
            return from_center_bandwidth(int(self.center_hz), int(self.bandwidth_hz))
        except (FrequencyError, TypeError, ValueError):
            return from_center_bandwidth(DEFAULT_CENTER_HZ, DEFAULT_BANDWIDTH_HZ)

    def persistable(self) -> dict:
        from .secrets_store import protect_secret

        wait_unit = self.repeat_wait_unit if self.repeat_wait_unit in {"seconds", "minutes"} else "seconds"
        wait_s = float(self.repeat_wait_s)
        if wait_s != wait_s or wait_s < 0:
            wait_s = DEFAULT_REPEAT_WAIT_S
        return {
            "host": self.host,
            "http_port": self.http_port,
            "use_https": self.use_https,
            "username": self.username,
            "timeout": self.timeout,
            "sftp_port": self.sftp_port,
            "sftp_username": self.sftp_username,
            "sftp_same_as_http": False,
            "download_dir": _persisted_download_dir(self.download_dir),
            "freq_unit": self.freq_unit if self.freq_unit in FREQ_UNITS else DEFAULT_FREQ_UNIT,
            "freq_mode": self.freq_mode if self.freq_mode in {"center", "start_end"} else "center",
            "center_hz": int(self.center_hz),
            "bandwidth_hz": int(self.bandwidth_hz),
            "start_hz": int(self.start_hz),
            "end_hz": int(self.end_hz),
            "recorded_time_s": float(self.recorded_time_s),
            "recording_format": self.recording_format,
            "ui_theme": "dark" if self.ui_theme == "dark" else "light",
            "ui_tab": "excel" if self.ui_tab == "excel" else "manual",
            "excel_enabled": bool(self.excel_enabled),
            "excel_workbook": self.excel_workbook,
            "collection_event": self.collection_event,
            "excel_sheets": {str(k): str(v) for k, v in (self.excel_sheets or {}).items() if k and v},
            "repeat_mode": self.repeat_mode if self.repeat_mode in {"off", "count", "until"} else "off",
            "repeat_count": int(self.repeat_count) if int(self.repeat_count) > 0 else 2,
            "repeat_wait_s": wait_s,
            "repeat_wait_unit": wait_unit,
            "merge_parts": bool(self.merge_parts),
            "auto_download": bool(self.auto_download),
            "http_secret": protect_secret(self.http_password),
            "sftp_secret": protect_secret(self.sftp_password),
        }

    @classmethod
    def from_settings(cls, data: dict, *, demo: bool = False) -> ConnectionState:
        state = cls(demo=demo)
        state.host = str(data.get("host") or "")
        port = data.get("http_port", data.get("port", ""))
        state.http_port = "" if port in (None, "") else str(port)
        state.use_https = bool(data.get("use_https", False))
        state.username = str(data.get("username") or DEFAULT_USERNAME)
        state.timeout = str(data.get("timeout") or "30")
        state.sftp_port = str(data.get("sftp_port") or DEFAULT_SFTP_PORT)
        saved_user = str(data.get("sftp_username") or "")
        used_http_login_for_sftp = bool(data.get("sftp_same_as_http")) or saved_user in ("", DEFAULT_USERNAME)
        state.sftp_same_as_http = False
        if used_http_login_for_sftp:
            # Older builds reused the HTTP username for SFTP. SSH is a different account.
            state.sftp_username = DEFAULT_SFTP_USERNAME
        else:
            state.sftp_username = saved_user
        from .secrets_store import unprotect_secret

        if "http_secret" in data:
            recovered = unprotect_secret(str(data.get("http_secret") or ""))
            state.http_password = recovered if recovered is not None else DEFAULT_PASSWORD
        else:
            state.http_password = DEFAULT_PASSWORD
        if "sftp_secret" in data:
            recovered = unprotect_secret(str(data.get("sftp_secret") or ""))
            state.sftp_password = recovered if recovered is not None else DEFAULT_SFTP_PASSWORD
        else:
            state.sftp_password = DEFAULT_SFTP_PASSWORD
        if demo and not state.host:
            state.host = "192.0.2.10"
        stored = str(data.get("download_dir") or "").strip()
        if stored and is_cloud_path(stored):
            stored = ""
        elif stored:
            stored = remap_legacy_download_dir(stored)
        state.download_dir = stored
        unit = str(data.get("freq_unit") or DEFAULT_FREQ_UNIT)
        state.freq_unit = unit if unit in FREQ_UNITS else DEFAULT_FREQ_UNIT
        mode = str(data.get("freq_mode") or "center")
        state.freq_mode = mode if mode in {"center", "start_end"} else "center"
        state.center_hz = _as_int(data, "center_hz", DEFAULT_CENTER_HZ)
        state.bandwidth_hz = _as_int(data, "bandwidth_hz", DEFAULT_BANDWIDTH_HZ)
        state.start_hz = _as_int(data, "start_hz", DEFAULT_START_HZ)
        state.end_hz = _as_int(data, "end_hz", DEFAULT_END_HZ)
        state.recorded_time_s = _as_float(data, "recorded_time_s", DEFAULT_RECORDED_TIME_S)
        fmt = str(data.get("recording_format") or DEFAULT_RECORDING_FORMAT).strip()
        info = FORMAT_BY_ID.get(fmt)
        state.recording_format = fmt if info is not None and info.emp_verified else DEFAULT_RECORDING_FORMAT
        theme = str(data.get("ui_theme") or "light").strip().casefold()
        state.ui_theme = "dark" if theme == "dark" else "light"
        state.ui_tab = "excel" if str(data.get("ui_tab") or "").strip().casefold() == "excel" else "manual"
        state.excel_enabled = bool(data.get("excel_enabled", False))
        state.excel_workbook = str(data.get("excel_workbook") or "")
        state.collection_event = str(data.get("collection_event") or "")
        sheets = data.get("excel_sheets")
        state.excel_sheets = (
            {str(k): str(v) for k, v in sheets.items() if k and v} if isinstance(sheets, dict) else {}
        )
        mode = str(data.get("repeat_mode") or "off").strip().casefold()
        state.repeat_mode = mode if mode in {"off", "count", "until"} else "off"
        try:
            count = int(data.get("repeat_count", 2))
        except (TypeError, ValueError):
            count = 2
        state.repeat_count = count if count > 0 else 2
        state.repeat_wait_s = _as_wait_s(data, "repeat_wait_s", DEFAULT_REPEAT_WAIT_S)
        wait_unit = str(data.get("repeat_wait_unit") or DEFAULT_REPEAT_WAIT_UNIT).strip().casefold()
        state.repeat_wait_unit = wait_unit if wait_unit in {"seconds", "minutes"} else DEFAULT_REPEAT_WAIT_UNIT
        state.merge_parts = bool(data.get("merge_parts", False))
        if "auto_download" in data:
            state.auto_download = bool(data.get("auto_download"))
        else:
            state.auto_download = True
        return state
