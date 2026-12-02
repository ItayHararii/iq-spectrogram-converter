"""Entry point: python -m crfs_iq_recorder"""

from __future__ import annotations

import sys


def _selftest(out: str) -> int:
    """After an update: load everything the app needs, without a window or touching user files."""
    import os

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication, QWidget

    from . import __version__, gui  # noqa: F401 - importing the window module is part of the check
    from .updates import _core

    core = _core()  # also puts the engine folder on the path when run from source
    import iq_data  # noqa: F401
    import matplotlib  # noqa: F401
    import numpy  # noqa: F401
    import openpyxl  # noqa: F401
    import paramiko  # noqa: F401

    app = QApplication.instance() or QApplication([sys.argv[0]])
    widget = QWidget()
    widget.deleteLater()
    app.processEvents()
    core.write_selftest_result(out, core.RECORDER, __version__)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    from .paths import prepare_runtime

    prepare_runtime()
    from .spectrogram_job import JOB_FLAG

    if args[:1] == [JOB_FLAG]:
        # Background spectrogram conversion started by the running app; no window.
        from .spectrogram_job import main as job_main

        return job_main(args)
    if args[:1] == ["--update-selftest"] and len(args) > 1:
        return _selftest(args[1])
    from .updates import _core

    core = _core()
    if not core.acquire_instance_lock(core.RECORDER):
        from PySide6.QtWidgets import QApplication, QMessageBox

        app = QApplication.instance() or QApplication(sys.argv)
        QMessageBox.information(None, core.RECORDER.display, f"{core.RECORDER.display} is already open.")
        return 0
    from .gui import run

    return run()


if __name__ == "__main__":
    sys.exit(main())
