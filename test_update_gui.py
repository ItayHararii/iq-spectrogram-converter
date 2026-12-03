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


@pytest.mark.skipif(os.name != "nt", reason="Win32 window styles")
def test_no_window_is_always_on_top_of_other_apps(app):
    import ctypes

    user32 = ctypes.windll.user32
    WS_EX_TOPMOST = 0x8

    def topmost(widget):
        return bool(user32.GetWindowLongW(user32.GetAncestor(widget.winfo_id(), 2), -20) & WS_EX_TOPMOST)

    combos = (app.cmap_combo, app.raw_rate_unit_combo, app.raw_type_combo)
    for combo in combos:
        # What ttk's Post does on Windows, then the close: the popdown must not stay topmost.
        popdown = app.tk.call("ttk::combobox::PopdownWindow", combo)
        combo.event_generate("<ButtonPress-1>")
        _pump(app, 0.1)
        app.tk.call("wm", "attributes", popdown, "-topmost", 1)
        app.tk.call("event", "generate", popdown, "<Unmap>")
        assert app.tk.call("wm", "attributes", popdown, "-topmost") == 0
    # Tk rebuilds the main window's frame on these; a topmost popdown dragged it on top.
    app._set_window_icon()
    app.resizable(True, True)
    app.apply_theme()
    _pump(app, 0.1)
    assert app.wm_attributes("-topmost") == 0
    assert not topmost(app), "the Converter floats above other apps"
    assert not topmost(app._settings_win)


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
    app._start_jobs = lambda paths, **kw: started.append([Path(p).name for p in paths])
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


def test_raw_settings_give_raw_params_and_persist(app):
    import iq_formats

    app.raw_rate_var.set("")
    app.raw_type_var.set("By extension")
    app.raw_centre_var.set("")
    assert app._raw_params() is None
    app.raw_rate_var.set("2.4")
    app.raw_rate_unit_var.set("MHz")
    app.raw_type_var.set("ci16_le")
    app.raw_centre_var.set("915")
    raw = app._raw_params()
    assert isinstance(raw, iq_formats.RawParams)
    assert raw.sample_rate == 2.4e6 and raw.sample_type == "ci16_le" and raw.centre_hz == 915e6
    app.raw_rate_unit_var.set("Hz")
    app.raw_rate_var.set("1000000")
    assert app._raw_params().sample_rate == 1e6
    app._save_settings()
    app.raw_rate_var.set("")
    app.raw_type_var.set("By extension")
    app._load_settings()
    assert app.raw_rate_var.get() == "1000000" and app.raw_type_var.get() == "ci16_le"
    assert app.raw_rate_unit_var.get() == "Hz" and app.raw_centre_var.get() == "915"
    for var in (app.raw_rate_var, app.raw_centre_var):
        var.set("")
    app.raw_type_var.set("By extension")
    app._save_settings()


def test_raw_file_without_rate_says_where_to_set_it(app, tmp_path, monkeypatch):
    raw_file = tmp_path / "capture.cfile"
    raw_file.write_bytes(b"\0" * 64)
    errors = []
    monkeypatch.setattr(app, "_error", lambda title, msg: errors.append(msg))
    app.input_var.set(str(raw_file))
    app.start_conversion()
    assert not errors and "Set the raw sample rate in Settings" in app.file_info_var.get()
    assert app._status_kind == "bad"


def test_folder_options_recurse_mirror_and_skip(app, tmp_path, monkeypatch):
    import iq_gui

    folder = tmp_path / "in"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.wav").write_bytes(b"x" * 100)
    (folder / "sub" / "b.wav").write_bytes(b"x" * 100)
    out = tmp_path / "out"
    (out / "in").mkdir(parents=True)
    done = out / "in" / "sub - b.png"
    done.write_bytes(b"png")
    os.utime(done, (time.time() + 60, time.time() + 60))
    app.output_var.set(str(out))
    app.recursive_var.set(False)
    assert [p.name for p in app._folder_files(folder)] == ["a.wav"]
    app.recursive_var.set(True)
    app.skip_existing_var.set(True)
    app._set_input_file(folder)
    _pump(app)
    assert "with subfolders" in app.file_info_var.get() and "skipped" in app.file_info_var.get()
    captured = {}

    class NoThread:
        def __init__(self, target, args, daemon):
            captured["jobs"] = args[0]

        def start(self):
            pass

    monkeypatch.setattr(iq_gui.threading, "Thread", NoThread)
    monkeypatch.setattr(app, "_schedule_timer", lambda: None)
    app.start_conversion()
    jobs = captured["jobs"]
    assert [(p.name, Path(d), n) for p, d, n in jobs] == [("a.wav", out / "in", "a.png")]
    assert app._job_skipped == 1
    app._converting = False
    app._set_busy(False)
    app.recursive_var.set(False)
    app.skip_existing_var.set(False)
    app._save_settings()


def test_batch_goes_to_one_run_folder_and_opens_the_first_png(app, tmp_path, monkeypatch):
    import iq_gui

    src = tmp_path / "drop"
    src.mkdir()
    files = [src / n for n in ("rec10.wav", "rec2.wav", "rec1.wav")]
    for f in files:
        f.write_bytes(b"x" * 100)
    out = tmp_path / "out"
    app.output_var.set(str(out))
    app.open_when_done_var.set(True)
    app.skip_existing_var.set(False)
    captured = {}

    class NoThread:
        def __init__(self, target, args, daemon):
            captured["jobs"] = args[0]

        def start(self):
            pass

    opened = []
    monkeypatch.setattr(iq_gui.threading, "Thread", NoThread)
    monkeypatch.setattr(app, "_schedule_timer", lambda: None)
    monkeypatch.setattr(app, "_set_preview", lambda path: None)
    monkeypatch.setattr(app, "_open_image", lambda path: opened.append(Path(path)))

    def run():
        app._start_jobs(files)
        jobs = captured["jobs"]
        pngs = []
        for _p, d, n in jobs:
            Path(d).mkdir(parents=True, exist_ok=True)
            (Path(d) / n).write_bytes(b"png")
            pngs.append(Path(d) / n)
        app._conversion_finished(pngs, [], False)
        return jobs, pngs

    jobs, pngs = run()
    run_dir = Path(jobs[0][1])
    assert run_dir.parent == out and run_dir.name.startswith("Batch ")
    assert {Path(d) for _p, d, _n in jobs} == {run_dir}
    assert [n for _p, _d, n in jobs] == ["rec1.png", "rec2.png", "rec10.png"]
    assert opened == [run_dir / "rec1.png"]
    assert f"Run folder: {run_dir}" in app.log.get("1.0", "end")
    assert app._last_run_dir == run_dir

    opened.clear()
    jobs2, _ = run()
    assert Path(jobs2[0][1]) == run_dir.with_name(f"{run_dir.name} (2)"), "a second run never mixes with the first"
    assert len(opened) == 1
    app._set_busy(False)


def test_one_browse_picks_a_file_or_the_folder(app, tmp_path, monkeypatch):
    import iq_gui

    folder = tmp_path / "picked"
    folder.mkdir()
    recording = folder / "a.wav"
    recording.write_bytes(b"RIFF")
    monkeypatch.setattr(iq_gui.sys, "platform", "win32")
    for returned, expected in (
        (recording, recording),
        (folder / iq_gui.FOLDER_PLACEHOLDER, folder),
    ):
        monkeypatch.setattr(iq_gui, "_browse_file_or_folder", lambda *a, r=returned: str(r))
        app.choose_input()
        assert Path(app.input_var.get()) == expected
    monkeypatch.setattr(iq_gui, "_browse_file_or_folder", lambda *a: "")
    app.choose_input()
    assert Path(app.input_var.get()) == folder, "cancel keeps the previous input"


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


def test_header_order_settings_far_right_theme_beside_it(app):
    slaves = app._header_right.pack_slaves()
    assert slaves[0] is app.settings_btn and slaves[1] is app.theme_btn, "right to left: Settings, Light/Dark"
    assert slaves[2] is app._version_label, "version is secondary, left of the controls"
    assert int(app.settings_btn.cget("height")) == int(app.theme_btn.cget("height"))


def test_rbw_presets_are_one_segmented_control_in_sync_with_the_entry(app):
    seg = app.rbw_segments
    assert [label for label, _ in seg._segments] == ["5 kHz", "15 kHz", "30 kHz", "50 kHz"]
    app.rbw_var.set("30000")
    assert seg.selected_index() == 2
    app.rbw_var.set("31000")
    assert seg.selected_index() == -1, "a custom value highlights no preset"
    seg._select(3)
    assert app.rbw_var.get() == "50000" and seg.selected_index() == 3
    seg._step(-1)
    assert app.rbw_var.get() == "30000"
    seg._select(0)
    assert app.rbw_var.get() == "5000"
    seg.configure(state="disabled")
    seg._select(1)
    assert app.rbw_var.get() == "5000", "disabled control ignores input"
    seg.configure(state="normal")
    app.rbw_var.set("15000")


def test_drop_zone_shows_prompt_then_short_summary_and_full_path_tooltip(app, tmp_path):
    zone = app.drop_zone
    app.input_var.set("")
    _pump(app, 0.1)
    assert zone._path == "" and zone.TITLE == "Drop IQ files or a folder here"
    assert zone.browse_button.cget("text") == "Browse"
    deep = tmp_path / ("nested_" * 12) / "recording.wav"
    deep.parent.mkdir(parents=True)
    deep.write_bytes(b"x")
    app.input_var.set(str(deep))
    _pump(app, 0.2)
    assert zone._path == str(deep) and str(deep) in zone._tip.text
    zone._zone_w = int(500 * zone._scale)
    zone._redraw_now()
    shown = zone.itemcget(zone._title_item, "text")
    assert "\u2026" in shown and shown.endswith("recording.wav") and len(shown) < len(str(deep))
    app.input_var.set(str(tmp_path / "missing.wav"))
    _pump(app, 0.1)
    assert zone._info_kind == "warn" and zone._info == "Not found."
    zone._dnd_enter()
    assert zone._visual_state() == "drag"
    zone._dnd_leave()
    app.input_var.set("")


def test_click_on_file_error_copies_the_full_message_with_a_small_toast(app, tmp_path, monkeypatch):
    h5py = pytest.importorskip("h5py")
    path = tmp_path / "spectrum.hdf5"
    with h5py.File(path, "w") as fh:
        ds = fh.create_dataset("Spectrum", shape=(801,), dtype=[("Level_pFk", "<f4"), ("Level_RMS", "<f4")])
        ds.attrs["ITU-R data set class"] = "Spectrum"
    app.input_var.set(str(path))
    end = time.monotonic() + 15
    while "Could not read" not in app.file_info_var.get() and time.monotonic() < end:
        _pump(app, 0.1)
    message = app.file_info_var.get()
    assert "holds spectrum levels (Level_pFk, Level_RMS)" in message and "Found: Spectrum (801,)" in message
    text = app.drop_zone.info_text
    assert text.message() == message and text._kind == "warn"
    import iq_theme

    assert str(text.cget("fg")).lower() == iq_theme.current_palette().danger.lower()
    assert not text.bind("<Button-3>") and str(text.cget("cursor")) == "hand2"
    import tkinter as tk
    from types import SimpleNamespace

    app.clipboard_clear()
    x, y = app.winfo_rootx() + 40, app.winfo_rooty() + 40
    assert text._click_copy(SimpleNamespace(x_root=x, y_root=y)) == "break"
    assert app.clipboard_get() == message
    assert not text.tag_ranges("sel"), "a click copies, it does not start a selection"
    toast = text.toast.window
    assert toast.winfo_exists() and toast.wm_overrideredirect()
    assert not toast.wm_attributes("-topmost")
    assert toast.winfo_toplevel() is toast and toast.master is app
    _pump(app, 1.3)
    assert not toast.winfo_exists(), "the toast closes by itself"

    opened = []
    monkeypatch.setattr(iq_theme.ThemedDialog, "__init__", lambda self, *a, **k: opened.append(a))
    before = {str(w) for w in app.winfo_children() if isinstance(w, tk.Toplevel)}
    app.start_conversion()
    after = {str(w) for w in app.winfo_children() if isinstance(w, tk.Toplevel)}
    assert not opened and after == before and not app._converting
    assert app._status_kind == "bad" and app.status_var.get() == "Invalid file"
    assert "Could not read" in app.file_info_var.get()
    assert "Not started: Could not read" in app.log.get("1.0", "end")
    app.input_var.set("")


def test_theme_switch_slides_only_on_a_user_toggle_and_keeps_state(app, monkeypatch):
    import iq_theme

    monkeypatch.setenv("SENSORZ_REDUCE_MOTION", "0")
    btn = app.theme_btn
    start = iq_theme.current_mode()
    app.rbw_var.set("15000")
    app.input_var.set("")
    app.apply_theme(start)
    assert not btn.animating(), "applying a theme (startup, restore) snaps"
    # a mapped window is needed to animate; the test window is hidden, so check the snap path and the target
    app._toggle_theme()
    assert iq_theme.current_mode() != start and btn.mode() == iq_theme.current_mode()
    assert app.rbw_var.get() == "15000", "switching themes keeps the form state"
    _pump(app, 0.4)
    assert btn._t == (1.0 if btn.mode() == "dark" else 0.0)
    app._toggle_theme()
    _pump(app, 0.4)
    assert iq_theme.current_mode() == start and not btn.animating()


def test_theme_switch_reduced_motion_snaps(monkeypatch):
    import iq_theme

    monkeypatch.setenv("SENSORZ_REDUCE_MOTION", "1")
    assert iq_theme.reduced_motion() is True
    monkeypatch.setenv("SENSORZ_REDUCE_MOTION", "0")
    assert iq_theme.reduced_motion() is False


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
