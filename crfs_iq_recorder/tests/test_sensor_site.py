"""The sensor address opens its site; the saved HTTP account is not part of the address."""

from __future__ import annotations

import os

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QEnterEvent, QMouseEvent

from crfs_iq_recorder.connection_state import ConnectionState
from crfs_iq_recorder.sensor_site import SensorAddressLabel, open_sensor_site, sensor_site_url


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from crfs_iq_recorder.gui import configure_appearance

    app = QApplication.instance() or QApplication([])
    configure_appearance(app)
    yield app


def _state(**kwargs) -> ConnectionState:
    base = dict(host="10.100.102.31", username="admin", http_password="secret-pass", timeout="30")
    base.update(kwargs)
    return ConnectionState(**base)


def test_sensor_site_url_uses_the_saved_scheme_and_port_and_not_the_password():
    assert sensor_site_url(_state()) == "http://10.100.102.31/"
    assert sensor_site_url(_state(http_port="8080")) == "http://10.100.102.31:8080/"
    assert sensor_site_url(_state(use_https=True, http_port="443")) == "https://10.100.102.31/"
    assert sensor_site_url(_state(host="")) is None
    url = sensor_site_url(_state())
    assert url is not None and "secret-pass" not in url and "admin" not in url


def test_opening_the_site_asks_the_browser_and_the_signin_filler_separately():
    seen: dict = {}

    def opener(url: str) -> bool:
        seen["url"] = url
        return True

    def filler(url: str, user: str, password: str) -> None:
        seen["fill"] = (url, user, password)

    assert open_sensor_site(_state(), opener=opener, filler=filler) is True
    assert seen["url"] == "http://10.100.102.31/"
    assert seen["fill"] == ("http://10.100.102.31/", "admin", "secret-pass")
    assert "secret-pass" not in seen["url"]


def test_a_failed_browser_does_not_try_to_sign_in():
    filled: list = []
    assert open_sensor_site(_state(), opener=lambda _url: False, filler=lambda *args: filled.append(args)) is False
    assert filled == []


def test_the_address_is_underlined_only_while_the_pointer_is_on_it(qapp):
    label = SensorAddressLabel()
    label.set_host("")
    assert label.text() == "not set"
    assert label.toolTip() == ""
    assert "underline" not in label.styleSheet()

    label.set_host("10.100.102.31")
    label.resize(400, 28)
    assert label.text() == "10.100.102.31"
    assert label.toolTip() == "Open the sensor site"
    assert not label.font().underline()
    label.enterEvent(QEnterEvent(QPointF(1, 1), QPointF(1, 1), QPointF(1, 1)))
    qapp.processEvents()
    assert label.font().underline()
    assert "underline" in label.styleSheet()
    past = label.fontMetrics().horizontalAdvance(label.text()) + 30
    label.mouseMoveEvent(
        QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(past, 8),
            QPointF(past, 8),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    assert not label.font().underline()
    label.leaveEvent(QEvent(QEvent.Type.Leave))
    qapp.processEvents()
    assert not label.font().underline()
    assert "underline" not in label.styleSheet()


def test_clicking_the_address_opens_the_site_from_the_main_window(qapp, monkeypatch):
    from crfs_iq_recorder.gui import MainWindow

    seen: list = []
    monkeypatch.setattr(
        "crfs_iq_recorder.sensor_site.open_sensor_site",
        lambda state: seen.append((state.host, state.username, state.http_password)) or True,
    )
    window = MainWindow(demo=True)
    try:
        window._conn.host = "10.100.102.31"
        window._conn.username = "admin"
        window._conn.http_password = "secret-pass"
        window._sync_connection_label()
        assert window.conn_label.text() == "10.100.102.31"
        window.resize(1600, 800)
        window.show()
        qapp.processEvents()
        assert abs(window.conn_label.width() - window.model_value.width()) <= 4
        gap = window.model_value.mapTo(window, QPoint(0, 0)).x() - window.conn_label.mapTo(window, QPoint(0, 0)).x()
        assert gap > window.conn_label.fontMetrics().horizontalAdvance(window.conn_label.text()) + 40
        window.conn_label.setGeometry(0, 0, 200, 30)
        window.conn_label.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                QPointF(2, 2),
                QPointF(2, 2),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        qapp.processEvents()
        assert seen == [("10.100.102.31", "admin", "secret-pass")]
        assert "Opened the sensor site." in window.log_edit.toPlainText()
        assert "secret-pass" not in window.log_edit.toPlainText()
    finally:
        window.close()
        qapp.processEvents()
