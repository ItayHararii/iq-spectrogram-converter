"""Automatic updates in the Recorder window: never installed during work, installed on close or restart when idle."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


class FakeStaged:
    version = "9.9.9"
    kind = "portable"


class FakeUpdater:
    supported = True

    def __init__(self, staged=True, auto=True, elevation=False):
        self._auto = auto
        self._staged = FakeStaged() if staged else None
        self.elevation = elevation
        self.installs: list[bool] = []

    @property
    def auto(self):
        return self._auto

    def set_auto(self, enabled):
        self._auto = bool(enabled)

    def staged(self):
        return self._staged

    def describe_install(self):
        return "portable"

    def due(self):
        return False

    def needs_elevation(self):
        return self.elevation

    def consume_outcome(self):
        return None

    def state(self):
        return {}

    def prepare_install(self, staged, *, restart, helper_source, backup=(), app_pid=None, app_args=()):
        self.installs.append(restart)
        assert any(Path(p).name.endswith(".json") for p in backup) or backup == []
        return Path("plan.json")

    def launch_helper(self, plan):
        pass


def _window(qapp, monkeypatch, tmp_path, updater):
    monkeypatch.setattr("crfs_iq_recorder.paths.user_config_dir", lambda: tmp_path)
    from crfs_iq_recorder.gui import MainWindow
    from crfs_iq_recorder.updates import UpdateController

    window = MainWindow(demo=True)
    window._updates = UpdateController(window, [], updater=updater)
    window._updates.changed.connect(window._sync_update_button)
    window._updates.changed.emit()
    return window


def test_restart_waits_for_a_recording_and_installs_when_idle(qapp, monkeypatch, tmp_path):
    updater = FakeUpdater()
    window = _window(qapp, monkeypatch, tmp_path, updater)
    try:
        window._recording_active = True
        controller = window._updates
        assert not controller.can_restart()
        assert "the recording" in controller.blocked_text()
        assert controller.restart_and_update() and updater.installs == []
        window._sync_update_button()
        assert window.update_btn.isVisibleTo(window) and not window.update_btn.isEnabled()
        window._recording_active = False
        assert controller.can_restart()
        assert controller.restart_and_update() is None
        assert updater.installs == [True]
    finally:
        window._updates._applying = True
        window.close()


def test_scheduled_collection_and_downloads_block_installing(qapp, monkeypatch, tmp_path):
    from crfs_iq_recorder.cellular_runner import S_WAITING_SCHEDULE

    updater = FakeUpdater()
    window = _window(qapp, monkeypatch, tmp_path, updater)
    try:
        window._cellular.state = S_WAITING_SCHEDULE
        assert any("Excel Collection" in r for r in window.update_blockers())
        window._updates.on_close()
        assert updater.installs == [], "a scheduled pass is never cut off by an update"
        window._cellular.state = "idle"
        window._excel_flush_in_flight = True
        assert "the Excel update" in window.update_blockers()
        window._excel_flush_in_flight = False

        class Transfer:
            def remote_paths(self):
                return ["/mnt/1/remdata/x.wav"]

        monkeypatch.setattr("crfs_iq_recorder.worker_threads.tracked_workers", lambda: [Transfer()])
        assert "the download" in window.update_blockers()
    finally:
        window._updates._applying = True
        window.close()


def test_closing_an_idle_window_installs_only_with_automatic_updates(qapp, monkeypatch, tmp_path):
    updater = FakeUpdater(auto=False)
    window = _window(qapp, monkeypatch, tmp_path, updater)
    window.close()
    assert updater.installs == [], "manual mode: installed only by Restart and update"
    updater = FakeUpdater(auto=True, elevation=True)
    window = _window(qapp, monkeypatch, tmp_path, updater)
    window.close()
    assert updater.installs == [], "no permission prompt appears by itself on exit"
    updater = FakeUpdater(auto=True)
    window = _window(qapp, monkeypatch, tmp_path, updater)
    window.close()
    assert updater.installs == [False], "installed on exit, without restarting"


def test_settings_dialog_has_the_updates_section(qapp, monkeypatch, tmp_path):
    from crfs_iq_recorder.connection_dialog import ConnectionDialog

    updater = FakeUpdater(auto=False)
    window = _window(qapp, monkeypatch, tmp_path, updater)
    try:
        dialog = ConnectionDialog(window._conn, window, updates=window._updates)
        section = dialog.updates_section
        assert section is not None
        assert "Installed version:" in section.version_label.text() and "portable" in section.version_label.text()
        assert not section.auto_check.isChecked()
        section.auto_check.setChecked(True)
        assert updater.auto is True
        assert section.restart_btn.isVisibleTo(section) and section.restart_btn.isEnabled()
        window._recording_active = True
        section.refresh()
        assert not section.restart_btn.isEnabled() and "the recording" in section.status_label.text()
        dialog.reject()
    finally:
        window._updates._applying = True
        window._recording_active = False
        window.close()
