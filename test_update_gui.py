"""The Converter window (never shown): folder input, Settings window, and updates waiting for conversions.

One window for the whole module: Tk with drag-and-drop does not start twice in one process.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import pytest

os.environ["SENSORZ_TEST_OFFSCREEN"] = "1"
HERE = Path(__file__).resolve().parent


class FakeStaged:
    version = "9.9.9"


class FakeUpdater:
    supported = True

    def __init__(self, auto=True):
        self.auto = auto
        self.installs = []

    def set_auto(self, enabled):
        self.auto = enabled

    def staged(self):
        return FakeStaged()

    def describe_install(self):
        return "portable"

    def due(self):
        return False

    def needs_elevation(self):
        return False

    def state(self):
        return {}

    def consume_outcome(self):
        return None

    def prepare_install(self, staged, *, restart, helper_source, backup=(), app_pid=None, app_args=()):
        self.installs.append(restart)
        return Path("plan.json")

    def launch_helper(self, plan):
        pass


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    os.environ["IQ_GUI_SETTINGS"] = str(tmp_path_factory.mktemp("settings") / "settings.json")
    import iq_gui

    window = iq_gui.IQConverterGUI()
    yield window
    try:
        window.destroy()
    except Exception:
        pass


def _pump(app, seconds=0.3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.update()
        time.sleep(0.02)


def test_name_has_no_sensor_brand(app):
    import iq_gui

    assert iq_gui.APP_NAME == "IQ Spectrogram Converter"
    assert app.title() == "IQ Spectrogram Converter" and "CRFS" not in app._settings_win.title()
    assert not hasattr(app, "folder_button"), "Convert folder is replaced by the folder input"


def test_a_folder_is_an_input_and_converts_every_recording(app, tmp_path):
    folder = tmp_path / "recordings עברית"
    folder.mkdir()
    for name in ("a.wav", "b.ncp"):
        (folder / name).write_bytes(b"x" * 1000)
    (folder / "notes.txt").write_text("not a recording", encoding="utf-8")
    app._set_input_file(folder)
    _pump(app)
    info = app.file_info_var.get()
    assert "2 IQ recordings (1 NCP, 1 WAVE)" in info and "one PNG per recording" in info
    assert app.convert_button.cget("text") == "Convert 2 recordings"
    started = []
    app._start_jobs = lambda paths: started.append([Path(p).name for p in paths])
    app.start_conversion()
    assert started == [["a.wav", "b.ncp"]]

    class Drop:  # tkdnd hands over forward slashes, braces around a path with spaces
        data = "{" + folder.as_posix() + "}"

    app.input_var.set("")
    app._on_drop(Drop())
    assert app.input_var.get() == str(folder), "a dropped folder becomes the input, Convert converts it"
    empty = tmp_path / "empty"
    empty.mkdir()
    app._set_input_file(empty)
    _pump(app)
    assert "No IQ recordings" in app.file_info_var.get() and app.convert_button.cget("text") == "Convert"
    del app._start_jobs


def test_display_and_updates_are_in_the_settings_window(app):
    assert str(app.cmap_combo.winfo_toplevel()) == str(app._settings_win)
    assert str(app.auto_update_check.winfo_toplevel()) == str(app._settings_win)
    win = app._settings_win
    assert win.state() == "withdrawn", "closed until the Settings button is pressed"
    # Tk keeps a window owned by the hidden test window withdrawn, so the calls are recorded instead.
    calls = []
    win.deiconify = lambda: calls.append("show")
    app._open_settings()
    assert calls == ["show"] and win.winfo_reqwidth() > 100
    app._close_settings()
    assert win.state() == "withdrawn"
    del win.deiconify


def test_updates_wait_for_conversions_and_install_on_close(app):
    updater = FakeUpdater(auto=False)
    app._updater = updater
    app._update_staged = updater.staged()
    app._sync_update_ui()
    assert "version 9.9.9 ready" in app.update_summary_var.get()
    assert app.update_restart_btn.winfo_manager() == "pack", "Restart and update appears in the header"

    app._converting = True
    app._update_restart()
    assert updater.installs == [] and "waits until the conversion finishes" in app.update_status_var.get()
    updater.auto = True
    assert not app._install_on_close_allowed(), "a conversion is never cut off to install"
    app._converting = False
    updater.auto = False
    assert not app._install_on_close_allowed(), "manual mode installs only with Restart and update"

    closed = []
    real_close = app._on_close
    app._on_close = lambda: closed.append(True)
    app._update_restart()
    assert updater.installs == [True] and closed == [True]

    app._update_applying = False
    updater.auto = True
    assert app._install_on_close_allowed()
    app._on_close = real_close
    app._on_close()
    assert updater.installs == [True, False], "installed on exit, without restarting"
