"""Header controls shared by every window: the Light/Dark switch and the gear button.

``ThemeSwitch`` is a compact pill (64 x 36) holding a sun on the left and a
moon on the right. A round knob sits over the active side and carries that
glyph in full colour; the other glyph stays faint in the track. Switching
slides the knob (and cross-fades the two knob glyphs) in 200 ms, only in
response to a click or key press; nothing is animated while idle, and nothing
at all when the user asked Windows for reduced motion.

``IconButton`` is the matching 36 x 36 square with a vector gear.

The Converter (Tk) draws the same switch in ``iq_theme.py`` from the same
geometry and colours, so both apps look identical.
"""

from __future__ import annotations

import math
import os
import sys

from PySide6.QtCore import (
    QEasingCurve,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QKeyEvent, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import QAbstractButton, QSizePolicy

from .theme import DARK_MODE, LIGHT_MODE, current_palette, mix, normalize_theme

SWITCH_W = 64
SWITCH_H = 36
KNOB = 28
KNOB_INSET = 4
SLIDE_MS = 200
ICON_BUTTON = 36
CONTROL_RADIUS = 10

_SWITCH_COLORS = {
    LIGHT_MODE: {
        "track": "#E8EDF3",
        "border": "#CBD5E1",
        "faint": "#94A3B8",
        "knob": "#FFFFFF",
        "knob_edge": "#D5DDE7",
        "shadow": (15, 23, 42, 46),
        "sun": "#F59E0B",
        "moon": "#0F766E",
    },
    DARK_MODE: {
        "track": "#0F1B33",
        "border": "#334155",
        "faint": "#64748B",
        "knob": "#F8FAFC",
        "knob_edge": "#CBD5E1",
        "shadow": (0, 0, 0, 120),
        "sun": "#F59E0B",
        "moon": "#0D9488",
    },
}


def reduced_motion() -> bool:
    """True when animations should be skipped (Windows setting or SENSORZ_REDUCE_MOTION=1)."""
    flag = os.environ.get("SENSORZ_REDUCE_MOTION", "").strip().lower()
    if flag in {"1", "true", "yes", "on"}:
        return True
    if flag in {"0", "false", "no", "off"}:
        return False
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        enabled = ctypes.c_int(1)
        # SPI_GETCLIENTAREAANIMATION
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return not bool(enabled.value)
    except Exception:  # noqa: BLE001 - a missing API just means "animate"
        pass
    return False


def _lerp_color(a: str, b: str, t: float) -> QColor:
    return QColor(mix(a, b, max(0.0, min(1.0, t))))


def paint_sun(painter: QPainter, center: QPointF, size: float, color: QColor) -> None:
    """Disc with eight round-capped rays; ``size`` is the glyph's outer diameter."""
    pen = QPen(color)
    pen.setWidthF(max(1.4, size * 0.1))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    inner, outer = size * 0.33, size * 0.5
    for index in range(8):
        angle = math.radians(index * 45.0)
        painter.drawLine(
            QPointF(center.x() + inner * math.cos(angle), center.y() + inner * math.sin(angle)),
            QPointF(center.x() + outer * math.cos(angle), center.y() + outer * math.sin(angle)),
        )
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    radius = size * 0.2
    painter.drawEllipse(center, radius, radius)


def paint_moon(painter: QPainter, center: QPointF, size: float, color: QColor, *, star: bool = True) -> None:
    """Crescent (a disc minus an offset disc) with an optional four-point star."""
    cx, cy = center.x(), center.y()
    body = QPainterPath()
    body.addEllipse(QPointF(cx - size * 0.06, cy + size * 0.02), size * 0.4, size * 0.4)
    cut = QPainterPath()
    cut.addEllipse(QPointF(cx + size * 0.14, cy - size * 0.1), size * 0.34, size * 0.34)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPath(body.subtracted(cut))
    if star:
        sx, sy, r = cx + size * 0.26, cy - size * 0.26, size * 0.13
        path = QPainterPath()
        path.moveTo(sx, sy - r)
        path.quadTo(sx, sy, sx + r, sy)
        path.quadTo(sx, sy, sx, sy + r)
        path.quadTo(sx, sy, sx - r, sy)
        path.quadTo(sx, sy, sx, sy - r)
        painter.drawPath(path)


def paint_gear(painter: QPainter, center: QPointF, size: float, color: QColor) -> None:
    """Gear: ring body, eight rounded teeth and a centre hole (even-odd fill)."""
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)
    body = size * 0.31
    path.addEllipse(center, body, body)
    tooth_w, tooth_h = size * 0.17, size * 0.2
    for index in range(8):
        tooth = QPainterPath()
        tooth.addRoundedRect(
            QRectF(-tooth_w / 2, -(body + tooth_h) + size * 0.03, tooth_w, tooth_h + size * 0.03),
            size * 0.04,
            size * 0.04,
        )
        angle = index * 45.0
        tr = QTransform()
        tr.translate(center.x(), center.y())
        tr.rotate(angle)
        path = path.united(tr.map(tooth))
    hole = QPainterPath()
    hole.addEllipse(center, size * 0.15, size * 0.15)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPath(path.subtracted(hole))


class ThemeSwitch(QAbstractButton):
    """Sun | moon pill with a sliding knob. ``clicked`` asks for the other theme."""

    modeChanged = Signal(str)

    def __init__(self, mode: str | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("themeSwitch")
        self.setCheckable(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedSize(SWITCH_W, SWITCH_H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._mode = normalize_theme(mode)
        self._progress = 1.0 if self._mode == DARK_MODE else 0.0
        self._hover = False
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._anim.valueChanged.connect(self._on_anim)

    # ----- state ---------------------------------------------------------
    def mode(self) -> str:
        return self._mode

    def progress(self) -> float:
        return self._progress

    def animating(self) -> bool:
        return self._anim.state() == QVariantAnimation.State.Running

    def set_mode(self, mode: str | None, *, animate: bool = False) -> None:
        """Show ``mode``. Slides only when asked to (a user interaction), never at startup."""
        mode = normalize_theme(mode)
        target = 1.0 if mode == DARK_MODE else 0.0
        changed = mode != self._mode
        self._mode = mode
        self._anim.stop()
        if animate and changed and not reduced_motion() and self.isVisible():
            self._anim.setDuration(SLIDE_MS)
            self._anim.setStartValue(float(self._progress))
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self._progress = target
            self.update()
        if changed:
            self.modeChanged.emit(mode)

    def refresh(self) -> None:
        """Repaint after a palette change (focus ring and hover use the live palette)."""
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(SWITCH_W, SWITCH_H)

    def _on_anim(self, value) -> None:
        self._progress = float(value)
        self.update()

    # ----- events --------------------------------------------------------
    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.isAutoRepeat():
            self.click()
            return
        super().keyPressEvent(event)

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        self.update()
        super().focusOutEvent(event)

    # ----- painting ------------------------------------------------------
    def paintEvent(self, _event) -> None:
        t = max(0.0, min(1.0, self._progress))
        light, dark = _SWITCH_COLORS[LIGHT_MODE], _SWITCH_COLORS[DARK_MODE]
        palette = current_palette()
        track = _lerp_color(light["track"], dark["track"], t)
        border = _lerp_color(light["border"], dark["border"], t)
        faint = _lerp_color(light["faint"], dark["faint"], t)
        knob_color = _lerp_color(light["knob"], dark["knob"], t)
        knob_edge = _lerp_color(light["knob_edge"], dark["knob_edge"], t)
        shadow = QColor(*[round(a + (b - a) * t) for a, b in zip(light["shadow"], dark["shadow"])])
        if self.isEnabled() is False:
            track.setAlphaF(0.6)
        focused = self.hasFocus()
        if self._hover or self.isDown():
            border = QColor(palette.accent_pressed if self.isDown() else palette.accent)
        if focused:
            border = QColor(palette.focus)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(SWITCH_W), float(SWITCH_H)
        bw = 2.0 if focused else 1.0
        rect = QRectF(bw / 2, bw / 2, w - bw, h - bw)
        radius = rect.height() / 2
        painter.setPen(QPen(border, bw))
        painter.setBrush(track)
        painter.drawRoundedRect(rect, radius, radius)

        # Faint glyphs rest in the track on both sides; the knob covers the active one.
        left_c = QPointF(KNOB_INSET + KNOB / 2, h / 2)
        right_c = QPointF(w - KNOB_INSET - KNOB / 2, h / 2)
        painter.setOpacity(0.75)
        paint_sun(painter, left_c, 15, faint)
        paint_moon(painter, right_c, 15, faint, star=False)
        painter.setOpacity(1.0)

        travel = (w - 2 * KNOB_INSET - KNOB) * t
        kc = QPointF(left_c.x() + travel, h / 2)
        pressed = 1.0 if self.isDown() else 0.0
        kd = KNOB + pressed * 2.0
        # restrained shadow: one soft offset disc under the knob
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shadow)
        painter.drawEllipse(QPointF(kc.x(), kc.y() + 1.2), kd / 2, kd / 2)
        painter.setPen(QPen(knob_edge, 1.0))
        painter.setBrush(knob_color)
        painter.drawEllipse(kc, kd / 2 - 0.5, kd / 2 - 0.5)

        # Knob glyphs cross-fade while the knob travels.
        sun_alpha, moon_alpha = 1.0 - t, t
        if sun_alpha > 0.01:
            painter.setOpacity(sun_alpha)
            paint_sun(painter, kc, 17, QColor(light["sun"]))
        if moon_alpha > 0.01:
            painter.setOpacity(moon_alpha)
            paint_moon(painter, kc, 17, QColor(dark["moon"]), star=True)
        painter.end()


class IconButton(QAbstractButton):
    """36 x 36 rounded square with a vector icon (``gear``); same hover/press/focus language."""

    def __init__(self, kind: str = "gear", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("iconButton")
        self._kind = kind
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedSize(ICON_BUTTON, ICON_BUTTON)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def sizeHint(self) -> QSize:
        return QSize(ICON_BUTTON, ICON_BUTTON)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.isAutoRepeat():
            self.click()
            return
        super().keyPressEvent(event)

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        self.update()
        super().focusOutEvent(event)

    def paintEvent(self, _event) -> None:
        p = current_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        focused = self.hasFocus()
        bw = 2.0 if focused else 1.0
        if self.isDown():
            face, edge = QColor(p.border), QColor(p.accent_pressed)
        elif self._hover:
            face, edge = QColor(p.button_hover), QColor(p.accent)
        else:
            face, edge = QColor(p.surface), QColor(p.border)
        if focused:
            edge = QColor(p.focus)
        rect = QRectF(bw / 2, bw / 2, ICON_BUTTON - bw, ICON_BUTTON - bw)
        painter.setPen(QPen(edge, bw))
        painter.setBrush(face)
        painter.drawRoundedRect(rect, CONTROL_RADIUS, CONTROL_RADIUS)
        color = QColor(p.accent if self._hover or self.isDown() else p.text)
        if not self.isEnabled():
            color = QColor(p.muted)
        center = QPointF(ICON_BUTTON / 2, ICON_BUTTON / 2)
        if self._kind == "gear":
            paint_gear(painter, center, 20, color)
        painter.end()
