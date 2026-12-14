"""Open the sensor's web site and sign in with the saved HTTP account.

The address in the header is only a link. The browser's own sign-in window is
filled from Settings; the password is never put in the address or the activity log.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QEnterEvent, QMouseEvent
from PySide6.QtWidgets import QLabel

from .connection_state import ConnectionState
from .validation import ValidationError, parse_connection

_fill_lock = threading.Lock()
_filling = False

# The browser shows this text; the field names are the ones on its sign-in window.
_SIGNIN_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class SensorzFg {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
}
'@

$siteHost = $env:SENSORZ_SITE_HOST
$origin = $env:SENSORZ_SITE_ORIGIN
$user = $env:SENSORZ_SITE_USER
$pass = $env:SENSORZ_SITE_PASS
if (-not $siteHost -or -not $user) { exit 0 }

$children = [System.Windows.Automation.TreeScope]::Children
$windowType = [System.Windows.Automation.ControlType]::Window

function Set-Field($el, [string]$value) {
  try {
    $pattern = $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
    $pattern.SetValue($value)
    return $true
  } catch { return $false }
}

function Test-HostText([string]$name) {
  if (-not $name) { return $false }
  if ($name.IndexOf($siteHost, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) { return $true }
  if ($origin -and $name.IndexOf($origin, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) { return $true }
  return $false
}

function Get-Nodes($root, [int]$limit) {
  $walker = [System.Windows.Automation.TreeWalker]::RawViewWalker
  $found = New-Object System.Collections.Generic.List[object]
  $stack = New-Object System.Collections.Stack
  $stack.Push($root)
  while ($stack.Count -gt 0 -and $found.Count -lt $limit) {
    $el = $stack.Pop()
    [void]$found.Add($el)
    $child = $walker.GetFirstChild($el)
    $pending = New-Object System.Collections.Generic.List[object]
    while ($child) {
      $pending.Add($child)
      $child = $walker.GetNextSibling($child)
    }
    for ($i = $pending.Count - 1; $i -ge 0; $i--) { $stack.Push($pending[$i]) }
  }
  return $found
}

function Get-SignInCard($root) {
  $nodes = Get-Nodes $root 2500
  $walker = [System.Windows.Automation.TreeWalker]::RawViewWalker
  foreach ($el in $nodes) {
    $name = [string]$el.Current.Name
    if ($name -ne 'Username' -and $name -ne 'User Name') { continue }
    $current = $el
    for ($i = 0; $i -lt 6; $i++) {
      $parent = $walker.GetParent($current)
      if (-not $parent) { break }
      $cardNodes = Get-Nodes $parent 80
      $edits = @($cardNodes | Where-Object { [string]$_.Current.ControlType.ProgrammaticName -eq 'ControlType.Edit' })
      $button = $null
      foreach ($node in $cardNodes) {
        $nodeName = [string]$node.Current.Name
        $kind = [string]$node.Current.ControlType.ProgrammaticName
        if ($kind -eq 'ControlType.Button' -and ($nodeName -eq 'Sign in' -or $nodeName -eq 'Log in' -or $nodeName -eq 'OK')) {
          $button = $node
          break
        }
      }
      $blob = ((@($cardNodes) | ForEach-Object { [string]$_.Current.Name }) -join "`n")
      if ($edits.Count -ge 1 -and $button -and ((Test-HostText $blob) -or (Test-HostText ([string]$parent.Current.Name)))) {
        return @{ Edits = $edits; Button = $button }
      }
      $current = $parent
    }
  }
  return $null
}

function Try-Fill($root) {
  if (-not $root) { return $false }
  $card = Get-SignInCard $root
  if (-not $card) { return $false }
  $edits = @($card.Edits)
  $userEdit = $null
  $passEdit = $null
  foreach ($ed in $edits) {
    $name = [string]$ed.Current.Name
    if ($name -match 'pass') { $passEdit = $ed }
    elseif ($name -match 'user') { $userEdit = $ed }
  }
  if (-not $userEdit) { $userEdit = $edits[0] }
  if (-not $passEdit -and $edits.Count -ge 2) { $passEdit = $edits[1] }
  if (-not (Set-Field $userEdit $user)) { return $false }
  if ($passEdit -and -not (Set-Field $passEdit $pass)) { return $false }
  try { $card.Button.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() } catch {}
  return $true
}

$deadline = (Get-Date).AddSeconds(12)
while ((Get-Date) -lt $deadline) {
  $root = [System.Windows.Automation.AutomationElement]::RootElement
  $fg = [SensorzFg]::GetForegroundWindow()
  if ($fg -ne [IntPtr]::Zero) {
    $fgEl = [System.Windows.Automation.AutomationElement]::FromHandle($fg)
    if (Try-Fill $fgEl) { exit 0 }
  }
  $wins = $root.FindAll($children, (New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $windowType)))
  foreach ($win in $wins) {
    $rect = $win.Current.BoundingRectangle
    $small = $rect.Width -gt 40 -and $rect.Width -lt 900 -and $rect.Height -gt 40 -and $rect.Height -lt 700
    $named = [string]$win.Current.Name -eq 'Sign in'
    if ($small -or $named) {
      if (Try-Fill $win) { exit 0 }
    }
  }
  Start-Sleep -Milliseconds 400
}
exit 0
"""


class SensorAddressLabel(QLabel):
    """The sensor address. Underlined only while the pointer is on the text."""

    activated = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__("—", parent)
        self.setObjectName("sensorFactValue")
        self.setMouseTracking(True)
        self._host = ""
        self._set_underline(False)

    def set_host(self, host: str) -> None:
        self._host = (host or "").strip()
        self.setText(self._host or "not set")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if self._host else Qt.FocusPolicy.NoFocus)
        self.setToolTip("Open the sensor site" if self._host else "")
        self._set_hot(False)

    def enterEvent(self, event: QEnterEvent) -> None:  # noqa: N802
        self._set_hot(self._over_text(event.position()))
        super().enterEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._set_hot(self._over_text(event.position()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        self._set_hot(False)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._over_text(event.position()) and event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self._host and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activated.emit()
            return
        super().keyPressEvent(event)

    def _over_text(self, pos: QPointF) -> bool:
        if not self._host:
            return False
        return 0 <= pos.x() <= self.fontMetrics().horizontalAdvance(self.text()) and 0 <= pos.y() <= self.height()

    def _set_hot(self, on: bool) -> None:
        self._set_underline(on and bool(self._host))
        self.setCursor(Qt.CursorShape.PointingHandCursor if on and self._host else Qt.CursorShape.ArrowCursor)

    def _set_underline(self, on: bool) -> None:
        font = self.font()
        font.setUnderline(on)
        self.setFont(font)
        self.setStyleSheet("text-decoration: underline;" if on else "")


def sensor_site_url(state: ConnectionState) -> str | None:
    """http(s) origin of the sensor, or None when the address cannot be opened."""
    try:
        target = parse_connection(
            state.host,
            state.http_port,
            use_https=bool(state.use_https),
            username=(state.username or "").strip() or "user",
            timeout_text=(state.timeout or "").strip() or "30",
        )
    except ValidationError:
        return None
    return f"{target.origin}/"


def open_sensor_site(
    state: ConnectionState,
    *,
    opener: Callable[[str], bool] | None = None,
    filler: Callable[[str, str, str], None] | None = None,
) -> bool:
    """Open the site. When it asks to sign in, use the HTTP account from Settings."""
    url = sensor_site_url(state)
    if not url:
        return False
    if not (opener or _open_browser)(url):
        return False
    user = (state.username or "").strip()
    if user:
        (filler or _fill_signin_later)(url, user, state.http_password or "")
    return True


def _open_browser(url: str) -> bool:
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    return bool(QDesktopServices.openUrl(QUrl(url)))


def _fill_signin_later(url: str, user: str, password: str) -> None:
    global _filling
    if sys.platform != "win32":
        return
    with _fill_lock:
        if _filling:
            return
        _filling = True

    def run() -> None:
        global _filling
        try:
            _fill_signin(url, user, password)
        finally:
            with _fill_lock:
                _filling = False

    threading.Thread(target=run, name="sensor-site-signin", daemon=True).start()


def _fill_signin(url: str, user: str, password: str) -> None:
    parsed = urlparse(url)
    host = parsed.hostname or ""
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else ""
    script = Path(tempfile.gettempdir()) / "sensorz-site-signin.ps1"
    env = os.environ.copy()
    env["SENSORZ_SITE_HOST"] = host
    env["SENSORZ_SITE_ORIGIN"] = origin
    env["SENSORZ_SITE_USER"] = user
    env["SENSORZ_SITE_PASS"] = password
    try:
        script.write_text(_SIGNIN_SCRIPT, encoding="utf-8")
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    finally:
        try:
            script.unlink(missing_ok=True)
        except OSError:
            pass


__all__ = ["SensorAddressLabel", "open_sensor_site", "sensor_site_url"]
