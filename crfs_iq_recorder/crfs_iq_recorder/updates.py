"""Automatic updates in the Recorder: background checks, the Settings section, install on exit or restart.

The update logic itself (feed, signed manifest, download, helper) is the shared
``app_update`` module beside the Converter engine; this file only connects it to
the window. Installing waits for a moment when nothing is in progress
(``MainWindow.update_blockers``): no recording, collection or schedule, download,
spectrogram, merge, Excel write or sensor clock change.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import __version__
from .diagnostic_log import diag


def _core():
    if not getattr(sys, "frozen", False):
        root = Path(__file__).resolve().parents[2]
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
    import app_update

    return app_update


def _env_seconds(name: str, default: float) -> float:
    try:
        return max(1.0, float(os.environ.get(name, "")))
    except ValueError:
        return default


class UpdateController(QObject):
    """One per main window. ``changed`` fires whenever the status text, offer or staged update changes."""

    changed = Signal()
    _done = Signal(object)
    _progress = Signal(int, int)

    def __init__(self, window, argv: list[str] | None = None, *, updater=None) -> None:
        super().__init__(window)
        self.window = window
        self.core = _core()
        self.updater = updater or self.core.Updater(self.core.RECORDER, __version__, log=lambda text: diag("update", text))
        self.argv = list(argv or [])
        self.status = ""
        self.checking = False
        self.staged = self.updater.staged() if self.updater.supported else None
        self._applying = False
        self._announced = ""
        self._cancel = threading.Event()
        self._done.connect(self._on_done)
        self._progress.connect(self._on_progress)
        self._first = QTimer(self)
        self._first.setSingleShot(True)
        self._first.timeout.connect(lambda: self._auto_check())
        self._hourly = QTimer(self)
        self._hourly.setInterval(int(_env_seconds("SENSORZ_UPDATE_TICK_S", 3600) * 1000))
        self._hourly.timeout.connect(lambda: self._auto_check())
        self._idle = QTimer(self)
        self._idle.setInterval(15 * 1000)
        self._idle.timeout.connect(self._on_idle_tick)
        self.test_action = os.environ.get("SENSORZ_UPDATE_TEST_ACTION", "").strip().lower()
        if self.staged is not None:
            self.status = self._ready_text(self.staged.version)

    # ------------------------------------------------------------------ lifecycle
    def _show_outcome(self) -> None:
        """The helper's result, once (after a restart it arrives a few seconds after the window opens)."""
        outcome = self.updater.consume_outcome() if self.updater.supported else None
        if outcome is not None:
            text, error = self.core.outcome_text(outcome, self.core.RECORDER.display)
            self.status = text
            self.window.log(text, level="error" if error else "info")
            self.window.statusBar().showMessage(text, 20000)
            diag("update_outcome", outcome.result, **{"from": outcome.from_version, "to": outcome.to_version, "message": outcome.message})
            self.staged = self.updater.staged()

    def start(self) -> None:
        self._show_outcome()
        self.core.note_started(self.argv, self.core.RECORDER, __version__)
        if not self.updater.supported:
            return
        self._first.start(int(_env_seconds("SENSORZ_UPDATE_FIRST_CHECK_S", self.core.FIRST_CHECK_DELAY_S) * 1000))
        self._hourly.start()
        self._idle.start()
        self.changed.emit()

    def shutdown(self) -> None:
        self._cancel.set()
        for timer in (self._first, self._hourly, self._idle):
            timer.stop()

    # ------------------------------------------------------------------ settings
    @property
    def auto(self) -> bool:
        return self.updater.auto

    def set_auto(self, enabled: bool) -> None:
        self.updater.set_auto(enabled)
        diag("update", "automatic updates " + ("on" if enabled else "off"))
        if enabled and self.updater.due():
            self._first.start(5000)
        self.changed.emit()

    def installed_text(self) -> str:
        return f"{__version__} ({self.updater.describe_install()})"

    # ------------------------------------------------------------------ checks
    def _auto_check(self) -> None:
        if self.updater.auto and self.updater.due():
            self.check_now(manual=False)

    def check_now(self, *, manual: bool = True) -> None:
        if self.checking or self._applying:
            return
        if not self.updater.supported:
            self.status = "Updates are installed for the packaged app only."
            self.changed.emit()
            return
        self.checking = True
        self._cancel.clear()
        if manual:
            self.status = "Checking for updates…"
            self.changed.emit()

        def work() -> None:
            try:
                result = self.updater.check(manual=manual, progress=lambda done, total: self._progress.emit(done, total),
                                            cancel=self._cancel)
            except Exception as exc:  # noqa: BLE001 - a check must never break the app
                result = self.core.CheckResult(f"The update check failed ({type(exc).__name__}).",
                                               error=self.core.UpdateError("http", str(exc)))
            result.manual = manual
            self._done.emit(result)

        threading.Thread(target=work, name="update-check", daemon=True).start()

    def _on_progress(self, done: int, total: int) -> None:
        if total:
            self.status = f"Downloading the update… {done * 100 // total}%"
            self.changed.emit()

    def _on_done(self, result) -> None:
        self.checking = False
        manual = getattr(result, "manual", False)
        if result.error is not None:
            diag("update_check", result.message, kind=result.error.kind)
            if manual or result.error.kind in ("invalid", "disk"):
                self.status = result.message
            elif not self.staged:
                self.status = ""
        else:
            self.status = result.message if (manual or not result.quiet) else self.status
        if result.staged is not None:
            self.staged = result.staged
            self.status = self._ready_text(result.staged.version)
            if self._announced != result.staged.version:
                self._announced = result.staged.version
                self.window.log(self.status)
        self.changed.emit()
        self._on_idle_tick()

    def _ready_text(self, version: str) -> str:
        if self.updater.auto and not self.updater.needs_elevation():
            return f"Version {version} is ready. It is installed when you close the app, or now with Restart and update."
        return f"Version {version} is ready. Use Restart and update to install it."

    # ------------------------------------------------------------------ install
    def blockers(self) -> list[str]:
        try:
            return list(self.window.update_blockers())
        except Exception:  # noqa: BLE001 - when in doubt, do not install
            return ["the app's current work"]

    def can_restart(self) -> bool:
        return self.staged is not None and not self.checking and not self._applying and not self.blockers()

    def blocked_text(self) -> str:
        reasons = self.blockers()
        return "Restart and update waits until " + ", ".join(reasons) + (" finishes." if len(reasons) == 1 else " finish.") if reasons else ""

    def _on_idle_tick(self) -> None:
        if self.updater.supported and self.updater.state().get("pending"):
            self._show_outcome()
        self.changed.emit()
        if self.test_action and self.can_restart():
            action, self.test_action = self.test_action, ""
            if action == "restart":
                self.restart_and_update()
            elif action == "exit":
                self.window.close()

    def _backup_files(self) -> list[Path]:
        from .paths import user_config_dir

        folder = user_config_dir()
        files = [p for p in folder.glob("*.json")]
        files += [p for p in (folder / "cellular").glob("*.json")] if (folder / "cellular").is_dir() else []
        return files

    def _start_install(self, *, restart: bool) -> str | None:
        staged = self.staged
        if staged is None:
            return "No update is ready."
        try:
            plan = self.updater.prepare_install(
                staged,
                restart=restart,
                helper_source=self.core.helper_source(),
                backup=self._backup_files(),
                app_pid=os.getpid(),
            )
            self.updater.launch_helper(plan)
        except self.core.UpdateError as exc:
            diag("update_install", exc.message, kind=exc.kind)
            self.staged = self.updater.staged()
            return exc.message
        except OSError as exc:
            diag("update_install", f"{type(exc).__name__}: {exc}")
            return f"The update could not be started ({exc.strerror or exc})."
        self._applying = True
        diag("update_install", "helper started", to=staged.version, restart=restart)
        return None

    def restart_and_update(self) -> str | None:
        reasons = self.blocked_text()
        if reasons:
            self.status = reasons
            self.changed.emit()
            return reasons
        error = self._start_install(restart=True)
        if error:
            self.status = error
            self.changed.emit()
            return error
        self.status = "Installing the update…"
        self.changed.emit()
        self.window.close()
        return None

    def on_close(self) -> None:
        """Called first in the window's closeEvent: install a ready update when nothing is in progress."""
        self.shutdown()
        if self._applying or self.staged is None or not self.updater.auto:
            return
        if self.blockers() or self.updater.needs_elevation():
            return
        self._start_install(restart=False)


class UpdatesSection(QWidget):
    """The Updates part of the Settings dialog."""

    def __init__(self, controller: UpdateController, parent=None) -> None:
        super().__init__(parent)
        self.controller = controller
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.version_label = QLabel(f"Installed version: {controller.installed_text()}")
        layout.addWidget(self.version_label)
        self.auto_check = QCheckBox("Automatic updates")
        self.auto_check.setToolTip(
            "Look for a new version shortly after start and once a day, download it, and install it when you close "
            "the app (never during a recording, collection, download or conversion)."
        )
        self.auto_check.setChecked(controller.auto)
        self.auto_check.toggled.connect(controller.set_auto)
        layout.addWidget(self.auto_check)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        self.check_btn = QPushButton("Check for updates")
        self.check_btn.setObjectName("ghost")
        self.check_btn.clicked.connect(lambda: controller.check_now(manual=True))
        self.restart_btn = QPushButton("Restart and update")
        self.restart_btn.setObjectName("accent")
        self.restart_btn.clicked.connect(self._restart)
        row.addWidget(self.check_btn)
        row.addWidget(self.restart_btn)
        row.addStretch(1)
        layout.addLayout(row)
        self.status_label = QLabel("")
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        controller.changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        c = self.controller
        supported = c.updater.supported
        self.auto_check.setEnabled(supported)
        self.check_btn.setEnabled(supported and not c.checking)
        self.restart_btn.setVisible(c.staged is not None)
        self.restart_btn.setEnabled(c.can_restart())
        blocked = c.blocked_text() if c.staged is not None else ""
        text = c.status or ("" if supported else "Updates are installed for the packaged app only.")
        if blocked and not c.checking:
            text = f"{text} {blocked}".strip()
        if c.staged is not None and c.updater.needs_elevation():
            text += " Windows will ask for permission to install it."
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))

    def _restart(self) -> None:
        controller = self.controller
        if not controller.can_restart():
            controller.restart_and_update()  # says what it waits for
            return
        dialog = self.window()
        if dialog is not None and dialog is not controller.window and hasattr(dialog, "reject"):
            dialog.reject()
        QTimer.singleShot(0, controller.restart_and_update)
