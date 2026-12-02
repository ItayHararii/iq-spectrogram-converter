"""Automatic updates in the Converter window (never shown): installed on close or restart only when no conversion runs."""

from __future__ import annotations

import os
from pathlib import Path

os.environ["SENSORZ_TEST_OFFSCREEN"] = "1"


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

    def prepare_install(self, staged, *, restart, helper_source, backup=(), app_pid=None, app_args=()):
        self.installs.append(restart)
        return Path("plan.json")

    def launch_helper(self, plan):
        pass


def test_updates_wait_for_conversions_and_install_on_close(tmp_path, monkeypatch):
    # One window for the whole test: Tk with drag-and-drop does not start twice in one process.
    monkeypatch.setenv("IQ_GUI_SETTINGS", str(tmp_path / "settings.json"))
    import iq_gui

    updater = FakeUpdater(auto=False)
    app = iq_gui.IQConverterGUI()
    app._updater = updater
    app._update_staged = updater.staged()
    app._sync_update_ui()
    assert "version 9.9.9 ready" in app.update_summary_var.get()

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
