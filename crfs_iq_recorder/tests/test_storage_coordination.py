"""Captures and downloads share the sensor's storage (Node 100-18: a USB 2.0 stick).

Hardware, 6 Nov 2026, 2110-2170 MHz at 125 MS/s, 5 s: idle 4.869 s; requested 11 s after the previous
file was final, with 247 MB of it still unwritten, 4.634 s; with a download reading the stick 4.835 s.
The capture timing does not depend on either, so since 1.23.0 captures run back to back: listing and
downloads of confirmed captures continue in the background (one download while capturing, two when
idle), and the only storage guard is a cap of about two captures still to be written out.
"""

from __future__ import annotations

import pytest

import crfs_iq_recorder.cellular_runner as cr
from crfs_iq_recorder.cellular_runner import DL_PENDING, S_PAUSED, S_RUNNING, S_WAITING, T_SUBMITTING
from crfs_iq_recorder.cellular_scheduler import MODE_NOW, Schedule
from crfs_iq_recorder.sftp_client import DemoSftpBrowser, SftpBrowser, parse_mem_total_bytes, parse_writeback_bytes
from operator_rules import problems
from test_cellular_runner import FakeHost, _plan, _pump, _runner, _settings, qapp  # noqa: F401 - fixture

MB = 1024 * 1024


class _Thread:
    def quit(self):
        pass

    def deleteLater(self):
        pass


class _Worker:
    def __init__(self, name):
        self._name = name

    def abort(self):
        pass

    def deleteLater(self):
        pass


class _Browser:
    def __init__(self, readings):
        self.readings = list(readings)
        self.closed = False

    def pending_writeback_bytes(self):
        return self.readings.pop(0) if len(self.readings) > 1 else self.readings[0]

    def close(self):
        self.closed = True


def _unlisted(*_a, **_k):
    raise OSError("not listed in this test")


def _waiting_runner(app, tmp_path, **settings):
    """A runner whose first capture is confirmed and whose wait between recordings is over."""
    host = FakeHost()
    runner = _runner(tmp_path, host)
    logs: list[str] = []
    runner.log.connect(lambda message, _level: logs.append(message))
    assert runner.start_session(_plan(tmp_path), Schedule(mode=MODE_NOW), _settings(wait_s=60.0, **settings)) is None
    host.finish(host.requests[0])
    _pump(app)
    assert runner.state == S_WAITING
    runner._wait_deadline = 0.0
    return host, runner, logs


def _held_downloads_runner(app, tmp_path, monkeypatch):
    """auto_download on; started downloads stay active until the test clears them."""
    monkeypatch.setattr(cr, "FINALIZE_SETTLE_S", 0.01)
    monkeypatch.setattr("crfs_iq_recorder.sftp_window._open_browser", _unlisted)
    host = FakeHost()
    runner = _runner(tmp_path, host)
    started: list[tuple[str, bool, int]] = []

    def start(task_key, round_id, item):
        started.append((item["name"], runner._capture_in_flight, len(runner._downloads_active)))
        runner._downloads_active.append((_Thread(), _Worker(item["name"]), task_key, round_id))

    runner._start_download = start
    return host, runner, started


def test_meminfo_dirty_and_writeback_are_added_in_bytes():
    text = "MemTotal:        3932160 kB\nDirty:            247000 kB\nWriteback:          1024 kB\n"
    assert parse_writeback_bytes(text) == (247000 + 1024) * 1024
    assert parse_writeback_bytes("MemTotal: 1 kB\n") is None
    assert parse_writeback_bytes("") is None
    assert SftpBrowser().pending_writeback_bytes() is None, "a connection that cannot tell says so"
    assert DemoSftpBrowser().pending_writeback_bytes() == 0
    assert parse_mem_total_bytes("MemTotal:        3932160 kB\nDirty: 1 kB\n") == 3932160 * 1024
    assert parse_mem_total_bytes("Dirty: 1 kB\n") is None
    assert SftpBrowser().memory_total_bytes() is None


def test_the_next_capture_starts_while_the_previous_download_is_still_running(qapp, tmp_path, monkeypatch):  # noqa: F811
    host, runner, started = _held_downloads_runner(qapp, tmp_path, monkeypatch)
    runner.start_session(_plan(tmp_path), Schedule(mode=MODE_NOW), _settings(auto_download=True, wait_s=0.0))
    host.finish(host.requests[0])
    _pump(qapp, 0.05)
    runner._tick()
    assert len(host.requests) == 2, "the next request does not wait for the re-listing"
    _pump(qapp, 0.3)
    assert [name for name, _c, _n in started] == ["file_000001_0001.wav"], "listed and downloaded in the background"
    assert started[0][1] is True, "the download runs while the next capture is in flight"
    host.finish(host.requests[1])
    _pump(qapp, 0.3)
    runner._tick()
    assert len(host.requests) == 3, "a running download never holds the next request"


def test_at_most_one_download_while_capturing_and_two_when_idle(qapp, tmp_path, monkeypatch):  # noqa: F811
    host, runner, started = _held_downloads_runner(qapp, tmp_path, monkeypatch)
    runner.start_session(_plan(tmp_path), Schedule(mode=MODE_NOW), _settings(auto_download=True, wait_s=0.0))
    for index in range(3):
        host.finish(host.requests[index])
        _pump(qapp, 0.3)
        runner._tick()
        runner._drain_downloads()
        assert len(runner._downloads_active) <= cr.MAX_DOWNLOADS_WHILE_CAPTURING or not runner._capture_in_flight
    assert all(active == 0 for _name, in_flight, active in started if in_flight), started
    assert not runner._capture_in_flight and runner._next_queued() is None
    runner._drain_downloads()
    assert len(runner._downloads_active) == cr.MAX_DOWNLOADS == 2, "idle: two downloads at once"
    assert cr.MAX_DOWNLOADS_WHILE_CAPTURING == 1


def test_a_running_download_does_not_hold_the_next_recording(qapp, tmp_path):  # noqa: F811
    host, runner, logs = _waiting_runner(qapp, tmp_path)
    runner._downloads_active.append((_Thread(), _Worker("a.wav"), "k", "r"))
    runner._tick()
    assert len(host.requests) == 2
    assert not [m for m in logs if "finish downloading" in m]
    runner._downloads_active.clear()


def test_downloads_in_the_sensor_files_window_do_not_hold_the_next_recording(qapp, tmp_path):  # noqa: F811
    host, runner, _logs = _waiting_runner(qapp, tmp_path)

    class Window:
        def downloads_running(self):
            return 2

    host._sftp_win = Window()
    assert runner._downloads_reading() == 2
    runner._tick()
    assert len(host.requests) == 2

    class Closed:
        def downloads_running(self):
            raise RuntimeError("Internal C++ object already deleted.")

    host._sftp_win = Closed()
    assert runner._downloads_reading() == 0


def test_the_next_recording_waits_while_the_backlog_is_over_the_cap(qapp, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cr, "STORAGE_SETTLE_POLL_S", 0.01)
    browser = _Browser([1500 * MB, 1200 * MB, 800 * MB])
    monkeypatch.setattr("crfs_iq_recorder.sftp_window._open_browser", lambda *_a, **_k: browser)
    host, runner, logs = _waiting_runner(qapp, tmp_path)
    host._conn.demo = False
    runner._tick()
    assert browser.readings == [800 * MB] and browser.closed, "polled over one connection, then closed"
    assert len(host.requests) == 2
    line = next(m for m in logs if m.startswith("Waited "))
    assert line == "Waited 1 s for the sensor to finish writing the previous recording to its storage."
    assert problems(line) == []
    assert runner._storage_settled is False, "each request needs its own check"


def test_the_storage_wait_is_bounded_and_says_the_recording_starts_anyway(qapp, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cr, "STORAGE_SETTLE_POLL_S", 0.01)
    monkeypatch.setattr(cr, "STORAGE_SETTLE_MAX_S", 0.05)
    monkeypatch.setattr("crfs_iq_recorder.sftp_window._open_browser", lambda *_a, **_k: _Browser([1500 * MB]))
    host, runner, logs = _waiting_runner(qapp, tmp_path)
    host._conn.demo = False
    runner._tick()
    assert len(host.requests) == 2, "a slow storage never stops the collection"
    line = next(m for m in logs if m.startswith("The sensor was still writing"))
    assert line == "The sensor was still writing to its storage after 1 s. The next recording starts anyway."
    assert problems(line) == []


@pytest.mark.parametrize("failure", ["unreadable", "no connection"])
def test_when_the_storage_cannot_be_read_the_request_goes_ahead_quietly(qapp, tmp_path, monkeypatch, failure):  # noqa: F811
    if failure == "unreadable":
        monkeypatch.setattr("crfs_iq_recorder.sftp_window._open_browser", lambda *_a, **_k: _Browser([None]))
    else:
        def refused(*_a, **_k):
            raise OSError("refused")

        monkeypatch.setattr("crfs_iq_recorder.sftp_window._open_browser", refused)
    host, runner, logs = _waiting_runner(qapp, tmp_path)
    host._conn.demo = False
    runner._tick()
    assert len(host.requests) == 2
    assert not [m for m in logs if "storage" in m], logs


def test_a_storage_wait_cut_short_by_closing_sends_nothing(qapp, tmp_path, monkeypatch):  # noqa: F811
    jobs = []
    monkeypatch.setattr("crfs_iq_recorder.sftp_window._open_browser", lambda *_a, **_k: _Browser([8 * MB]))
    host, runner, _logs = _waiting_runner(qapp, tmp_path)
    host._conn.demo = False
    host._start_job = lambda work, apply: jobs.append((work, apply))
    runner._tick()
    assert len(jobs) == 1 and runner._storage_settle_pending
    assert runner.status()["text"].startswith("Waiting for the sensor to finish writing to its storage")
    runner.shutdown()
    work, apply = jobs[0]
    apply(work())
    assert len(host.requests) == 1


def test_constants_cap_the_backlog_at_about_two_captures():
    assert cr.STORAGE_BACKLOG_CAP == 1024 * MB
    assert cr.SENSOR_SAFE_BACKLOG == 1536 * MB and cr.SENSOR_SAFE_BACKLOG_FRACTION == 0.45
    assert not hasattr(cr, "STORAGE_BACKLOG_LIMIT")
    assert cr.FINALIZE_SETTLE_S == 2.0 and cr.FINALIZE_POLLS == 3
    assert cr.STORAGE_SETTLE_MAX_S == 180.0


def test_a_backlog_under_the_cap_does_not_wait(qapp, tmp_path, monkeypatch):  # noqa: F811
    browser = _Browser([900 * MB])
    monkeypatch.setattr("crfs_iq_recorder.sftp_window._open_browser", lambda *_a, **_k: browser)
    host, runner, logs = _waiting_runner(qapp, tmp_path)
    host._conn.demo = False
    runner._tick()
    assert len(host.requests) == 2
    assert not [m for m in logs if "storage" in m], logs


def test_the_cap_is_bounded_by_the_sensors_memory():
    ram = int(3.9 * 1024 * MB)
    big = int(2.3 * 1024 * MB)
    cap = cr.storage_backlog_cap(big, ram)
    assert cap <= int(1.9 * 1024 * MB) and cap < big, "a 2.3 GB capture on a 3.9 GB sensor"
    assert cr.storage_backlog_cap(300 * MB, ram) == 1024 * MB, "a small capture: 1 GiB"
    assert cr.storage_backlog_cap(300 * MB, None) == 1024 * MB
    assert cr.storage_backlog_cap(big, None) == cr.SENSOR_SAFE_BACKLOG == 1536 * MB, "no MemTotal: the constant"
    assert cr.storage_backlog_cap(1200 * MB, None) == 1200 * MB, "between 1 GiB and the safe share: one capture"


class _SensorBrowser(_Browser):
    def __init__(self, readings, mem_total):
        super().__init__(readings)
        self.mem_total = mem_total

    def memory_total_bytes(self):
        return self.mem_total


def _big_capture_runner(app, tmp_path, monkeypatch, browser):
    import dataclasses

    jobs = []
    monkeypatch.setattr(cr, "STORAGE_SETTLE_POLL_S", 0.01)
    monkeypatch.setattr("crfs_iq_recorder.sftp_window._open_browser", lambda *_a, **_k: browser)
    host, runner, logs = _waiting_runner(app, tmp_path)
    host._conn.demo = False
    host._start_job = lambda work, apply: jobs.append((work, apply))
    plan = runner.session.plan
    plan.tasks[:] = [dataclasses.replace(t, estimated_bytes=int(2.3 * 1024 * MB)) for t in plan.tasks]
    runner._tick()
    assert len(jobs) == 1 and len(host.requests) == 1
    return host, runner, logs, jobs[0]


def test_a_big_capture_on_a_small_sensor_blocks_at_2_gb(qapp, tmp_path, monkeypatch):  # noqa: F811
    browser = _SensorBrowser([2048 * MB, 1900 * MB, 1700 * MB], mem_total=int(3.9 * 1024 * MB))
    host, runner, logs, (work, apply) = _big_capture_runner(qapp, tmp_path, monkeypatch, browser)
    result = work()
    assert result["limit"] <= int(1.9 * 1024 * MB)
    assert result["last"] == 1700 * MB and browser.readings == [1700 * MB], "2 GB backlog waited for"
    apply(result)
    assert len(host.requests) == 2
    assert any(m.startswith("Waited ") for m in logs)


def test_a_capture_larger_than_the_cap_never_deadlocks(qapp, tmp_path, monkeypatch):  # noqa: F811
    # 2.3 GB capture, cap 1.5 GiB (no MemTotal): it waits for the backlog to go under the cap, not under 2.3 GB.
    browser = _Browser([1400 * MB])
    host, runner, logs, (work, apply) = _big_capture_runner(qapp, tmp_path, monkeypatch, browser)
    result = work()
    assert result["limit"] == cr.SENSOR_SAFE_BACKLOG and result["waited_s"] < 1.0
    apply(result)
    assert len(host.requests) == 2
    assert not [m for m in logs if "storage" in m]


def test_a_backlog_over_the_cap_blocks_until_it_drains(qapp, tmp_path, monkeypatch):  # noqa: F811
    jobs = []
    browser = _Browser([1600 * MB, 1300 * MB, 1100 * MB, 1000 * MB])
    monkeypatch.setattr(cr, "STORAGE_SETTLE_POLL_S", 0.01)
    monkeypatch.setattr("crfs_iq_recorder.sftp_window._open_browser", lambda *_a, **_k: browser)
    host, runner, logs = _waiting_runner(qapp, tmp_path)
    host._conn.demo = False
    host._start_job = lambda work, apply: jobs.append((work, apply))
    runner._tick()
    runner._tick()
    assert len(jobs) == 1 and len(host.requests) == 1, "blocked while the check runs"
    work, apply = jobs[0]
    result = work()
    assert result["last"] == 1000 * MB and browser.readings == [1000 * MB], "polled until under 1 GiB"
    apply(result)
    assert len(host.requests) == 2
    assert any(m.startswith("Waited ") for m in logs)


def _pipeline_runner(app, tmp_path, monkeypatch):
    """Capture 1 confirmed; its listing and download run in the background, the storage check is outstanding."""
    jobs = []
    monkeypatch.setattr(cr, "FINALIZE_SETTLE_S", 0.01)
    monkeypatch.setattr("crfs_iq_recorder.sftp_window._open_browser", lambda *_a, **_k: _Browser([300 * MB, 8 * MB]))
    host = FakeHost()
    runner = _runner(tmp_path, host)
    started = []

    def start(task_key, round_id, item):
        started.append(item["name"])
        runner._downloads_active.append((_Thread(), _Worker(item["name"]), task_key, round_id))

    runner._start_download = start
    runner.start_session(_plan(tmp_path), Schedule(mode=MODE_NOW), _settings(auto_download=True, wait_s=0.0))
    assert len(host.requests) == 1
    host._conn.demo = False
    host._start_job = lambda work, apply: jobs.append((work, apply))
    host.finish(host.requests[0])
    _pump(app, 0.05)
    runner._tick()
    _pump(app, 0.1)
    storage = jobs[0]
    assert runner._storage_settle_pending and storage[0].__qualname__.startswith("CellularRunner._begin_storage_settle")
    while len(jobs) > 1:
        work, apply = jobs.pop(1)
        apply(work())
    return host, runner, jobs, started


def test_the_storage_check_alone_holds_the_request_not_the_download(qapp, tmp_path, monkeypatch):  # noqa: F811
    host, runner, jobs, started = _pipeline_runner(qapp, tmp_path, monkeypatch)
    assert started == ["file_000001_0001.wav"]
    assert len(host.requests) == 1, "the storage check holds the request"
    work, apply = jobs.pop(0)
    apply(work())
    assert len(host.requests) == 2 and runner._downloads_active, "the request goes with the download still running"
    runner._downloads_active.clear()


@pytest.mark.parametrize("action", ["pause", "stop"])
def test_pause_or_stop_in_the_pipeline_sends_nothing_and_keeps_confirmed_downloads(qapp, tmp_path, monkeypatch, action):  # noqa: F811
    host, runner, jobs, started = _pipeline_runner(qapp, tmp_path, monkeypatch)
    getattr(runner, action)()
    work, apply = jobs.pop(0)
    apply(work())
    assert len(host.requests) == 1, "nothing else was sent"
    assert started == ["file_000001_0001.wav"], "the confirmed capture's download was not dropped"
    assert runner.background_jobs() >= 1, "the handover waits for the download"
    if action == "pause":
        assert runner.state == S_PAUSED
    runner._downloads_active.clear()
    runner._tick()
    assert len(host.requests) == 1


def test_downloads_queued_during_a_capture_wait_their_turn(qapp, tmp_path, monkeypatch):  # noqa: F811
    host, runner, started = _held_downloads_runner(qapp, tmp_path, monkeypatch)
    runner.start_session(_plan(tmp_path), Schedule(mode=MODE_NOW), _settings(auto_download=True, wait_s=0.0))
    host.finish(host.requests[0])
    _pump(qapp, 0.3)
    runner._tick()
    host.finish(host.requests[1])
    _pump(qapp, 0.3)
    runner._tick()
    assert runner._capture_in_flight and len(runner._downloads_active) == 1
    waiting = [item for _k, _r, item in runner._downloads_pending]
    assert [item["name"] for item in waiting] == ["file_000002_0001.wav"], "plan order, held while capturing"
    assert all(item["download_status"] == DL_PENDING for item in waiting)
    assert runner.state == S_RUNNING and runner.current_tasks()[2].status == T_SUBMITTING
    runner._downloads_active.clear()
