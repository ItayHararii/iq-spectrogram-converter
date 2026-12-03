"""Visual system for the IQ Spectrogram Converter.

Colour tokens, type sizes, spacing, and control language are copied from
CRFS IQ Recorder (`crfs_iq_recorder/crfs_iq_recorder/theme.py`, PySide6):
slate surfaces, teal accent, Segoe UI 13px body / 18px header, 36px theme
toggle with the same sun/moon glyph, dark log panel, surface status bar.
The Recorder is Qt; this app is Tk, so pixel sizes are expressed in points
(13px = 10pt at 96 DPI) and scale with the monitor DPI.
"""

from __future__ import annotations

import math
import os
import sys
import time
import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk

LIGHT_MODE = "light"
DARK_MODE = "dark"


@dataclass(frozen=True)
class Palette:
    bg: str
    surface: str
    text: str
    muted: str
    accent: str
    accent_hover: str
    accent_pressed: str
    border: str
    focus: str
    danger: str
    ok_fg: str
    log_bg: str
    log_text: str
    primary_disabled_bg: str
    primary_disabled_fg: str
    button_hover: str
    scrollbar: str
    info: str


# Copied from CRFS IQ Recorder LIGHT / DARK palettes (teal-on-slate).
LIGHT = Palette(
    bg="#F4F6F8",
    surface="#FFFFFF",
    text="#0F172A",
    muted="#64748B",
    accent="#0F766E",
    accent_hover="#0D9488",
    accent_pressed="#115E59",
    border="#E2E8F0",
    focus="#0F766E",
    danger="#B91C1C",
    ok_fg="#065F46",
    log_bg="#F8FAFC",
    log_text="#334155",
    primary_disabled_bg="#99F6E4",
    primary_disabled_fg="#0F766E",
    button_hover="#E2E8F0",
    scrollbar="#CBD5E1",
    info="#0F766E",
)

DARK = Palette(
    bg="#0B1220",
    surface="#1E293B",
    text="#F8FAFC",
    muted="#94A3B8",
    accent="#14B8A6",
    accent_hover="#2DD4BF",
    accent_pressed="#0F766E",
    border="#334155",
    focus="#2DD4BF",
    danger="#F87171",
    ok_fg="#6EE7B7",
    log_bg="#0F172A",
    log_text="#CBD5E1",
    primary_disabled_bg="#134E4A",
    primary_disabled_fg="#5EEAD4",
    button_hover="#334155",
    scrollbar="#475569",
    info="#5EEAD4",
)

THEMES = {LIGHT_MODE: LIGHT, DARK_MODE: DARK}

FONT_UI = "Segoe UI"
FONT_UI_SEMIBOLD = "Segoe UI Semibold"
FONT_LOG = "Consolas"

_current_mode = LIGHT_MODE


def normalize_theme(mode: str | None) -> str:
    return DARK_MODE if str(mode or "").strip().casefold() == DARK_MODE else LIGHT_MODE


def current_mode() -> str:
    return _current_mode


def current_palette() -> Palette:
    return THEMES[_current_mode]


def set_current_mode(mode: str | None) -> str:
    global _current_mode
    _current_mode = normalize_theme(mode)
    return _current_mode


def theme_toggle_tooltip(mode: str | None = None) -> str:
    current = normalize_theme(mode or current_mode())
    if current == DARK_MODE:
        return "Switch to Light Mode"
    return "Switch to Dark Mode"


def ui_scale(root: tk.Misc) -> float:
    """Pixels per CSS pixel: 1.0 at 96 DPI, 1.5 at 150 % display scaling."""
    try:
        return max(0.75, min(4.0, float(root.winfo_fpixels("1i")) / 96.0))
    except tk.TclError:
        return 1.0


def px(root: tk.Misc, value: float) -> int:
    """Scale a 96-DPI pixel size (as used in the Recorder stylesheet) to this screen."""
    return max(1, int(round(value * ui_scale(root))))


# Recorder stylesheet sizes (px at 96 DPI) expressed as Tk points.
PT_BODY = 10          # 13px body text
PT_SMALL = 9          # 12px headerSub / status bar / log
PT_HINT = 8           # 11px captions
PT_SECTION = 11       # 14px sectionTitle (bold)
PT_HEADER = 13        # 18px headerTitle (bold)
PT_PRIMARY = 11       # 14px primary button (bold)


_checkbox_elements: dict[tuple, str] = {}
_checkbox_images: list = []  # keep PhotoImage references alive


def _checkbox_indicator_element(style: ttk.Style, p: Palette, box: str, size: int, gap: int) -> str | None:
    """Create (once per palette/size) an image-based check indicator like Qt Fusion's.

    ttk cannot restyle an existing element, so each palette gets its own
    element name and apply_ttk_styles swaps the layout between them.
    """
    try:
        from PIL import Image, ImageDraw, ImageTk
    except ImportError:
        return None
    # One Tcl interpreter per Tk root: images from a destroyed root must not be reused.
    try:
        interp = style.master.tk.interpaddr()
    except Exception:
        interp = id(style.master)
    key = (interp, p.accent, p.border, box, size)
    if key in _checkbox_elements:
        return _checkbox_elements[key]

    def make(fill, outline, tick, tick_color="#FFFFFF"):
        ss = 4
        r = size * ss
        img = Image.new("RGBA", (r, r), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((0, 0, r - 1, r - 1), radius=int(r * 0.18), fill=fill, outline=outline, width=ss)
        if tick:
            pts = [(r * 0.26, r * 0.53), (r * 0.44, r * 0.71), (r * 0.76, r * 0.33)]
            d.line(pts, fill=tick_color, width=max(ss, int(r * 0.11)), joint="curve")
        photo = ImageTk.PhotoImage(img.resize((size, size), Image.Resampling.LANCZOS), master=style.master)
        _checkbox_images.append(photo)
        return photo

    unchecked = make(box, p.border, False)
    hover = make(box, p.accent, False)
    checked = make(p.accent, p.accent, True)
    checked_hover = make(p.accent_hover, p.accent_hover, True)
    disabled = make(box, p.border, False)
    disabled_checked = make(p.border, p.border, True, p.muted)
    name = f"IQCheck.{len(_checkbox_elements)}.{abs(hash(key)) % 100000}.indicator"
    try:
        style.element_create(
            name,
            "image",
            unchecked,
            ("disabled", "selected", disabled_checked),
            ("disabled", disabled),
            ("selected", "active", checked_hover),
            ("selected", checked),
            ("active", hover),
            sticky="",
            padding=(0, 0, gap, 0),
        )
    except tk.TclError:
        return None
    _checkbox_elements[key] = name
    return name


def apply_ttk_styles(style: ttk.Style, p: Palette) -> None:
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    # ttk paddings are device pixels; scale them like the Recorder's px values.
    try:
        k = ui_scale(style.master)
    except Exception:
        k = 1.0

    def sp(value: float) -> int:
        return max(1, int(round(value * k)))

    style.configure(".", font=(FONT_UI, PT_BODY))

    style.configure("App.TFrame", background=p.bg)
    style.configure("Surface.TFrame", background=p.surface)
    style.configure("Header.TFrame", background=p.surface)

    style.configure(
        "HeaderTitle.TLabel",
        background=p.surface,
        foreground=p.text,
        font=(FONT_UI, PT_HEADER, "bold"),
    )
    style.configure(
        "HeaderSub.TLabel",
        background=p.surface,
        foreground=p.muted,
        font=(FONT_UI, PT_SMALL),
    )
    style.configure(
        "SectionTitle.TLabel",
        background=p.surface,
        foreground=p.text,
        font=(FONT_UI, PT_SECTION, "bold"),
    )
    style.configure(
        "Muted.TLabel",
        background=p.surface,
        foreground=p.muted,
        font=(FONT_UI, PT_BODY),
    )
    style.configure(
        "Field.TLabel",
        background=p.surface,
        foreground=p.text,
        font=(FONT_UI, PT_BODY),
    )
    style.configure(
        "Hint.TLabel",
        background=p.surface,
        foreground=p.muted,
        font=(FONT_UI, PT_HINT),
    )
    style.configure(
        "StatusBar.TLabel",
        background=p.surface,
        foreground=p.muted,
        font=(FONT_UI, PT_SMALL, "bold"),
    )
    style.configure(
        "StatusBarOk.TLabel",
        background=p.surface,
        foreground=p.ok_fg,
        font=(FONT_UI, PT_SMALL, "bold"),
    )
    style.configure(
        "StatusBarBusy.TLabel",
        background=p.surface,
        foreground=p.accent,
        font=(FONT_UI, PT_SMALL, "bold"),
    )
    style.configure(
        "StatusBarBad.TLabel",
        background=p.surface,
        foreground=p.danger,
        font=(FONT_UI, PT_SMALL, "bold"),
    )
    style.configure("StatusBar.TFrame", background=p.surface)
    style.configure(
        "App.TSizegrip",
        background=p.surface,
    )
    style.configure(
        "Info.TLabel",
        background=p.surface,
        foreground=p.info,
        font=(FONT_UI, PT_HINT),
    )
    style.configure(
        "Warn.TLabel",
        background=p.surface,
        foreground=p.danger,
        font=(FONT_UI, PT_HINT),
    )
    style.configure(
        "Status.TLabel",
        background=p.bg,
        foreground=p.text,
        font=(FONT_UI, PT_SMALL),
    )
    style.configure(
        "Time.TLabel",
        background=p.bg,
        foreground=p.muted,
        font=(FONT_UI_SEMIBOLD, PT_SMALL),
    )
    style.configure(
        "DisplayToggle.TLabel",
        background=p.surface,
        foreground=p.text,
        font=(FONT_UI_SEMIBOLD, PT_BODY),
    )

    # Recorder QLineEdit: 1px border, 8px radius (not available in Tk), 7px 10px padding.
    entry_kw = dict(
        fieldbackground=p.surface,
        background=p.surface,
        foreground=p.text,
        bordercolor=p.border,
        lightcolor=p.border,
        darkcolor=p.border,
        insertcolor=p.text,
        padding=(sp(10), sp(7)),
        relief="flat",
        borderwidth=1,
    )
    style.configure("App.TEntry", **entry_kw)
    style.map(
        "App.TEntry",
        fieldbackground=[("disabled", p.bg), ("focus", p.surface)],
        foreground=[("disabled", p.muted)],
        bordercolor=[("focus", p.focus), ("disabled", p.border)],
        lightcolor=[("focus", p.focus), ("disabled", p.border)],
        darkcolor=[("focus", p.focus), ("disabled", p.border)],
    )

    style.configure(
        "App.TCombobox",
        fieldbackground=p.surface,
        background=p.surface,
        foreground=p.text,
        arrowcolor=p.text,
        bordercolor=p.border,
        lightcolor=p.border,
        darkcolor=p.border,
        insertcolor=p.text,
        padding=(sp(10), sp(6)),
        relief="flat",
        borderwidth=1,
        arrowsize=sp(14),
    )
    style.map(
        "App.TCombobox",
        fieldbackground=[
            ("disabled", p.bg),
            ("readonly", p.surface),
            ("focus", p.surface),
        ],
        background=[
            ("disabled", p.bg),
            ("readonly", p.surface),
            ("active", p.button_hover),
        ],
        foreground=[("disabled", p.muted), ("readonly", p.text)],
        arrowcolor=[("disabled", p.muted), ("readonly", p.text)],
        bordercolor=[("focus", p.focus), ("hover", p.accent), ("disabled", p.border)],
        lightcolor=[("focus", p.focus), ("disabled", p.border)],
        darkcolor=[("focus", p.focus), ("disabled", p.border)],
        selectbackground=[("readonly", p.surface), ("!readonly", p.accent)],
        selectforeground=[("readonly", p.text), ("!readonly", "#FFFFFF")],
    )

    btn_common = dict(
        background=p.surface,
        foreground=p.text,
        bordercolor=p.border,
        lightcolor=p.border,
        darkcolor=p.border,
        focusthickness=1,
        focuscolor=p.focus,
        relief="flat",
        borderwidth=1,
    )
    # Recorder QPushButton: 13px weight 600, 8px 14px padding, 32px tall.
    btn_pad = (sp(14), sp(7))
    style.configure("Browse.TButton", font=(FONT_UI_SEMIBOLD, PT_BODY), padding=btn_pad, **btn_common)
    style.configure("Secondary.TButton", font=(FONT_UI_SEMIBOLD, PT_BODY), padding=btn_pad, **btn_common)
    style.configure("Preset.TButton", font=(FONT_UI, PT_SMALL), padding=(sp(10), sp(5)), **btn_common)
    style.configure(
        "PresetSelected.TButton",
        font=(FONT_UI_SEMIBOLD, PT_SMALL),
        padding=(sp(10), sp(5)),
        background=p.accent,
        foreground="#FFFFFF",
        bordercolor=p.accent,
        lightcolor=p.accent,
        darkcolor=p.accent,
        focusthickness=1,
        focuscolor=p.focus,
        relief="flat",
        borderwidth=1,
    )
    # Recorder QPushButton#ghost: transparent face, 1px border.
    style.configure(
        "Ghost.TButton",
        font=(FONT_UI_SEMIBOLD, PT_BODY),
        padding=btn_pad,
        background=p.bg,
        foreground=p.text,
        bordercolor=p.border,
        lightcolor=p.border,
        darkcolor=p.border,
        focusthickness=1,
        focuscolor=p.focus,
        relief="flat",
        borderwidth=1,
    )
    for name in ("Browse.TButton", "Secondary.TButton", "Preset.TButton", "Ghost.TButton"):
        style.map(
            name,
            background=[
                ("disabled", p.bg),
                ("pressed", p.border),
                ("active", p.button_hover),
            ],
            foreground=[("disabled", p.muted)],
            bordercolor=[("focus", p.focus), ("disabled", p.border), ("active", p.border)],
            lightcolor=[("focus", p.focus), ("active", p.border)],
            darkcolor=[("focus", p.focus), ("active", p.border)],
        )
    style.map(
        "Ghost.TButton",
        background=[("disabled", p.bg), ("pressed", p.border), ("active", p.button_hover)],
        foreground=[("disabled", p.muted)],
    )
    style.map(
        "PresetSelected.TButton",
        background=[
            ("disabled", p.primary_disabled_bg),
            ("pressed", p.accent_pressed),
            ("active", p.accent_hover),
        ],
        foreground=[("disabled", p.primary_disabled_fg)],
        bordercolor=[("focus", p.focus), ("active", p.accent_hover)],
    )

    # Recorder QCheckBox (Fusion): 16px box, 8px gap; teal fill + white tick when checked.
    for name, face, box in (
        ("App.TCheckbutton", p.bg, p.surface),
        ("Surface.TCheckbutton", p.surface, p.bg),
    ):
        style.configure(
            name,
            background=face,
            foreground=p.text,
            font=(FONT_UI, PT_BODY),
            focuscolor=face,
            indicatorsize=sp(16),
            indicatormargin=(0, 0, sp(8), 0),
            indicatorbackground=box,
            indicatorforeground="#FFFFFF",
            upperbordercolor=p.border,
            lowerbordercolor=p.border,
            padding=sp(2),
        )
        style.map(
            name,
            background=[("active", face)],
            foreground=[("disabled", p.muted)],
            indicatorbackground=[
                ("disabled", p.border),
                ("pressed", p.accent_pressed),
                ("selected", p.accent),
                ("!selected", box),
            ],
            indicatorforeground=[("disabled", p.muted), ("selected", "#FFFFFF")],
            upperbordercolor=[("selected", p.accent), ("active", p.accent)],
            lowerbordercolor=[("selected", p.accent), ("active", p.accent)],
        )
        element = _checkbox_indicator_element(style, p, box, sp(16), sp(8))
        if element:
            style.layout(
                name,
                [
                    (
                        "Checkbutton.padding",
                        {
                            "sticky": "nswe",
                            "children": [
                                (element, {"side": "left", "sticky": ""}),
                                (
                                    "Checkbutton.focus",
                                    {
                                        "side": "left",
                                        "sticky": "w",
                                        "children": [("Checkbutton.label", {"sticky": "nswe"})],
                                    },
                                ),
                            ],
                        },
                    )
                ],
            )

    # Recorder QProgressBar: bg trough, 1px border, accent chunk, 12px tall.
    style.configure(
        "App.Horizontal.TProgressbar",
        troughcolor=p.bg,
        background=p.accent,
        bordercolor=p.border,
        lightcolor=p.accent,
        darkcolor=p.accent,
        thickness=sp(12),
    )

    style.configure(
        "Card.TLabelframe",
        background=p.surface,
        bordercolor=p.border,
        lightcolor=p.border,
        darkcolor=p.border,
        relief="solid",
        borderwidth=1,
    )
    style.configure(
        "Card.TLabelframe.Label",
        background=p.surface,
        foreground=p.text,
        font=(FONT_UI_SEMIBOLD, 10),
    )
    style.configure(
        "Log.TLabelframe",
        background=p.surface,
        bordercolor=p.border,
        lightcolor=p.border,
        darkcolor=p.border,
        relief="solid",
        borderwidth=1,
    )
    style.configure(
        "Log.TLabelframe.Label",
        background=p.surface,
        foreground=p.muted,
        font=(FONT_UI, 9),
    )

    style.configure(
        "App.Vertical.TScrollbar",
        background=p.scrollbar,
        troughcolor=p.bg,
        bordercolor=p.bg,
        lightcolor=p.scrollbar,
        darkcolor=p.scrollbar,
        arrowcolor=p.text,
        relief="flat",
        borderwidth=0,
    )
    style.map(
        "App.Vertical.TScrollbar",
        background=[("active", p.muted), ("disabled", p.border)],
        arrowcolor=[("disabled", p.muted)],
    )


def apply_option_db(root: tk.Misc, p: Palette) -> None:
    """Theme Combobox listboxes (ttk popdowns) without native black chrome."""
    for pattern, value in (
        ("*TCombobox*Listbox.background", p.surface),
        ("*TCombobox*Listbox.foreground", p.text),
        ("*TCombobox*Listbox.selectBackground", p.accent),
        ("*TCombobox*Listbox.selectForeground", "#FFFFFF"),
        ("*TCombobox*Listbox.activeStyle", "none"),
        ("*TCombobox*Listbox.relief", "flat"),
        ("*TCombobox*Listbox.borderWidth", 0),
        ("*TCombobox*Listbox.highlightThickness", 0),
        ("*TCombobox*Listbox.font", f"{{{FONT_UI}}} 10"),
    ):
        try:
            root.option_add(pattern, value, 80)
        except tk.TclError:
            pass


def unpin_combobox_popdown(combo: ttk.Combobox, popdown: str | None = None) -> None:
    """Undo ttk's `-topmost 1` on the popdown, now and after every close.

    A topmost popdown pulls its owner, the app window, into the always-on-top band whenever Tk
    rebuilds that window's frame (icon, resizable); the popdown is owned, so it still opens above
    the app.
    """
    try:
        if popdown is None:
            popdown = combo.tk.call("ttk::combobox::PopdownWindow", combo)
        combo.tk.call("wm", "attributes", popdown, "-topmost", 0)
        if not combo.tk.call("bind", popdown, "<Unmap>"):
            combo.tk.call("bind", popdown, "<Unmap>", f"+catch {{wm attributes {popdown} -topmost 0}}")
    except tk.TclError:
        pass


def color_combobox_popdown(combo: ttk.Combobox, p: Palette) -> None:
    try:
        popdown = combo.tk.call("ttk::combobox::PopdownWindow", combo)
    except tk.TclError:
        return
    unpin_combobox_popdown(combo, popdown)
    try:
        combo.tk.call(
            popdown,
            "configure",
            "-background",
            p.border,
            "-highlightbackground",
            p.border,
            "-highlightcolor",
            p.border,
        )
    except tk.TclError:
        pass
    try:
        combo.tk.call(f"{popdown}.f", "configure", "-background", p.surface, "-bd", 0)
    except tk.TclError:
        pass
    try:
        combo.tk.call(
            f"{popdown}.f.l",
            "configure",
            "-background",
            p.surface,
            "-foreground",
            p.text,
            "-selectbackground",
            p.accent,
            "-selectforeground",
            "#FFFFFF",
            "-borderwidth",
            0,
            "-highlightthickness",
            0,
            "-relief",
            "flat",
            "-font",
            f"{{{FONT_UI}}} 10",
        )
    except tk.TclError:
        pass


def hook_combobox_popdown(combo: ttk.Combobox, palette_getter) -> None:
    if getattr(combo, "_iq_popup_hooked", False):
        return

    def _open(_event=None):
        p = palette_getter()
        combo.after(1, lambda: color_combobox_popdown(combo, p))
        combo.after(20, lambda: color_combobox_popdown(combo, p))

    combo.bind("<ButtonPress-1>", _open, add="+")
    combo.bind("<KeyPress-Down>", _open, add="+")
    combo.bind("<KeyPress-space>", _open, add="+")
    combo.bind("<<ComboboxSelected>>", lambda e: None, add="+")
    combo._iq_popup_hooked = True  # type: ignore[attr-defined]


def available_workarea(root: tk.Misc | None = None) -> tuple[int, int, int, int]:
    try:
        import ctypes

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        rect = RECT()
        if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    except Exception:
        pass
    if root is not None:
        try:
            return 0, 0, int(root.winfo_screenwidth()), int(root.winfo_screenheight())
        except tk.TclError:
            pass
    return 0, 0, 1280, 720


def fit_window_to_screen(
    root: tk.Tk,
    width: int,
    height: int,
    *,
    min_width: int = 640,
    min_height: int = 520,
    margin: int = 24,
) -> None:
    """Open inside the usable desktop (taskbar / DPI), still resizable."""
    try:
        root.update_idletasks()
    except tk.TclError:
        return
    left, top, aw, ah = available_workarea(root)
    max_w = max(320, aw - margin)
    max_h = max(280, ah - margin)
    min_w = min(min_width, max_w)
    min_h = min(min_height, max_h)
    try:
        root.minsize(min_w, min_h)
        root.resizable(True, True)
    except tk.TclError:
        return
    w = min(max(int(width), min_w), max_w)
    h = min(max(int(height), min_h), max_h)
    x = left + max(0, (aw - w) // 2)
    y = top + max(0, (ah - h) // 2)
    try:
        root.geometry(f"{w}x{h}+{x}+{y}")
    except tk.TclError:
        pass


def apply_windows_titlebar(root: tk.Misc, dark: bool) -> None:
    if root.tk.call("tk", "windowingsystem") != "win32":
        return
    try:
        import ctypes

        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        value = ctypes.c_int(1 if dark else 0)
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Win 11 / late Win 10)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:
        pass


def _keep_above_owner(window: tk.Toplevel, owner: tk.Misc) -> None:
    """Make `owner` the Windows owner of `window`, so it stays above that window and no other.

    Tk ignores `wm transient` for override-redirect windows, so the owner is set directly.
    """
    if window.tk.call("tk", "windowingsystem") != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        window.update_idletasks()
        child = user32.GetParent(window.winfo_id()) or window.winfo_id()
        parent = user32.GetParent(owner.winfo_id()) or owner.winfo_id()
        set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
        set_long(child, -8, parent)  # GWLP_HWNDPARENT: the owner
        # HWND_TOP, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
        user32.SetWindowPos(child, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
    except Exception:
        pass


class Tooltip:
    """Small overlay tooltip; follows the current palette."""

    def __init__(self, widget: tk.Widget, text: str, palette_getter=current_palette, delay_ms: int = 420):
        self.widget = widget
        self.text = text
        self._palette_getter = palette_getter
        self._delay_ms = delay_ms
        self._tip: tk.Toplevel | None = None
        self._after: str | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        # Switching to another app does not always send <Leave>; a tip left open would float there.
        top = widget.winfo_toplevel()
        top.bind("<FocusOut>", self._hide, add="+")
        top.bind("<Unmap>", self._hide, add="+")

    def _schedule(self, _event=None) -> None:
        self._cancel()
        try:
            self._after = self.widget.after(self._delay_ms, self._show)
        except tk.TclError:
            self._after = None

    def _cancel(self) -> None:
        if self._after is not None:
            try:
                self.widget.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None

    def _show(self) -> None:
        self._after = None
        if self._tip is not None:
            return
        try:
            if not self.widget.winfo_ismapped():
                return
        except tk.TclError:
            return
        p = self._palette_getter()
        try:
            x = self.widget.winfo_rootx() + 10
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        except tk.TclError:
            return
        tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        # Owned by the app window, so it shows above that window only, never above other apps.
        try:
            tw.transient(self.widget.winfo_toplevel())
        except tk.TclError:
            pass
        wrap = tk.Frame(tw, bg=p.border, bd=0, highlightthickness=0)
        wrap.pack()
        inner = tk.Frame(wrap, bg=p.text, bd=0, padx=9, pady=6)
        inner.pack(padx=1, pady=1)
        tk.Label(
            inner,
            text=self.text,
            bg=p.text,
            fg=p.surface,
            font=(FONT_UI, 9),
            justify="left",
            wraplength=280,
        ).pack()
        tw.geometry(f"+{x}+{y}")
        _keep_above_owner(tw, self.widget.winfo_toplevel())
        self._tip = tw


# ----------------------------------------------------------------------------- header controls
# Same design and geometry as crfs_iq_recorder/header_controls.py (Qt): a 64x36 pill with a sun on
# the left and a moon on the right, a round knob over the active side carrying that glyph in full
# colour, the other glyph faint in the track. Drawn with PIL at 3x and downsampled, because Tk
# canvas primitives are not anti-aliased.

SWITCH_W = 64
SWITCH_H = 36
SWITCH_KNOB = 28
SWITCH_INSET = 4
SLIDE_MS = 200
FRAME_MS = 10
ICON_BUTTON = 36
CONTROL_RADIUS = 10
_SS = 3  # supersampling factor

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
    except Exception:
        pass
    return False


def _hex_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _mix_rgb(a: str, b: str, t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    ca, cb = _hex_rgb(a), _hex_rgb(b)
    return tuple(int(round(x + (y - x) * t)) for x, y in zip(ca, cb))  # type: ignore[return-value]


def _glyph_layer(size, kind: str, cx: float, cy: float, glyph: float, rgb, alpha: float, k: float, *, star=True):
    """RGBA layer with a sun / moon / gear of outer size ``glyph`` centred at (cx, cy), all in logical px."""
    from PIL import Image, ImageDraw

    mask = Image.new("L", size, 0)
    d = ImageDraw.Draw(mask)
    cx, cy, g = cx * k, cy * k, glyph * k
    if kind == "sun":
        inner, outer, width = g * 0.33, g * 0.5, max(1.4 * k, g * 0.1)
        for index in range(8):
            ang = math.radians(index * 45.0)
            x1, y1 = cx + inner * math.cos(ang), cy + inner * math.sin(ang)
            x2, y2 = cx + outer * math.cos(ang), cy + outer * math.sin(ang)
            d.line((x1, y1, x2, y2), fill=255, width=int(round(width)))
            r = width / 2
            for x, y in ((x1, y1), (x2, y2)):
                d.ellipse((x - r, y - r, x + r, y + r), fill=255)
        r = g * 0.2
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
    elif kind == "moon":
        r = g * 0.4
        bx, by = cx - g * 0.06, cy + g * 0.02
        d.ellipse((bx - r, by - r, bx + r, by + r), fill=255)
        r2 = g * 0.34
        qx, qy = cx + g * 0.14, cy - g * 0.1
        d.ellipse((qx - r2, qy - r2, qx + r2, qy + r2), fill=0)
        if star:
            sx, sy, sr = cx + g * 0.26, cy - g * 0.26, g * 0.14
            pts = [
                (sx + sr * math.cos(t) ** 3, sy + sr * math.sin(t) ** 3)
                for t in (i * math.pi / 12 for i in range(24))
            ]
            d.polygon(pts, fill=255)
    elif kind == "gear":
        body = g * 0.31
        d.ellipse((cx - body, cy - body, cx + body, cy + body), fill=255)
        tw, th = g * 0.17, g * 0.2
        for index in range(8):
            ang = math.radians(index * 45.0)
            ca, sa = math.cos(ang), math.sin(ang)
            corners = [(-tw / 2, -(body + th)), (tw / 2, -(body + th)), (tw / 2, -body + g * 0.06), (-tw / 2, -body + g * 0.06)]
            d.polygon([(cx + x * ca - y * sa, cy + x * sa + y * ca) for x, y in corners], fill=255)
        h = g * 0.15
        d.ellipse((cx - h, cy - h, cx + h, cy + h), fill=0)
    if alpha < 1.0:
        mask = mask.point(lambda v: int(v * alpha))
    layer = Image.new("RGBA", size, rgb + (0,))
    layer.putalpha(mask)
    return layer


def render_theme_switch(t: float, scale: float, accent: str, focus: str, *, hover=False, pressed=False, focused=False):
    """The switch at slide position ``t`` (0 = light/sun side, 1 = dark/moon side) as an RGBA PIL image."""
    from PIL import Image, ImageDraw, ImageFilter

    t = max(0.0, min(1.0, t))
    k = scale * _SS
    size = (int(round(SWITCH_W * k)), int(round(SWITCH_H * k)))
    light, dark = _SWITCH_COLORS[LIGHT_MODE], _SWITCH_COLORS[DARK_MODE]

    def mix(key):
        a, b = light[key], dark[key]
        return _mix_rgb(a, b, t)

    track, border, faint = mix("track"), mix("border"), mix("faint")
    knob, knob_edge = mix("knob"), mix("knob_edge")
    shadow = tuple(int(round(a + (b - a) * t)) for a, b in zip(light["shadow"], dark["shadow"]))
    if focused:
        border = _hex_rgb(focus)
    elif hover or pressed:
        border = _hex_rgb(accent)
    bw = (2.0 if focused else 1.0) * k
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=size[1] / 2, fill=border + (255,))
    d.rounded_rectangle(
        (bw, bw, size[0] - 1 - bw, size[1] - 1 - bw), radius=(size[1] - 2 * bw) / 2, fill=track + (255,)
    )
    h = SWITCH_H / 2
    left_x = SWITCH_INSET + SWITCH_KNOB / 2
    right_x = SWITCH_W - SWITCH_INSET - SWITCH_KNOB / 2
    img.alpha_composite(_glyph_layer(size, "sun", left_x, h, 15, faint, 0.75, k))
    img.alpha_composite(_glyph_layer(size, "moon", right_x, h, 15, faint, 0.75, k, star=False))

    kx = left_x + (right_x - left_x) * t
    kd = SWITCH_KNOB + (2.0 if pressed else 0.0)
    r = kd / 2 * k
    cx, cy = kx * k, h * k
    sh = Image.new("RGBA", size, shadow[:3] + (0,))
    sd = ImageDraw.Draw(sh)
    sd.ellipse((cx - r, cy + 1.2 * k - r, cx + r, cy + 1.2 * k + r), fill=shadow)
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(0.6 * k)))
    d = ImageDraw.Draw(img)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=knob_edge + (255,))
    r_in = r - 1.0 * k
    d.ellipse((cx - r_in, cy - r_in, cx + r_in, cy + r_in), fill=knob + (255,))
    if 1.0 - t > 0.01:
        img.alpha_composite(_glyph_layer(size, "sun", kx, h, 17, _hex_rgb(light["sun"]), 1.0 - t, k))
    if t > 0.01:
        img.alpha_composite(_glyph_layer(size, "moon", kx, h, 17, _hex_rgb(dark["moon"]), t, k))
    return img.resize((int(round(SWITCH_W * scale)), int(round(SWITCH_H * scale))), Image.Resampling.LANCZOS)


def render_icon_button(kind: str, scale: float, p: "Palette", *, hover=False, pressed=False, focused=False, enabled=True):
    from PIL import Image, ImageDraw

    k = scale * _SS
    side = int(round(ICON_BUTTON * k))
    img = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    if pressed:
        face, edge = p.border, p.accent_pressed
    elif hover:
        face, edge = p.button_hover, p.accent
    else:
        face, edge = p.surface, p.border
    if focused:
        edge = p.focus
    bw = (2.0 if focused else 1.0) * k
    d = ImageDraw.Draw(img)
    radius = CONTROL_RADIUS * k
    d.rounded_rectangle((0, 0, side - 1, side - 1), radius=radius, fill=_hex_rgb(edge) + (255,))
    d.rounded_rectangle((bw, bw, side - 1 - bw, side - 1 - bw), radius=radius - bw, fill=_hex_rgb(face) + (255,))
    color = p.muted if not enabled else p.accent if (hover or pressed) else p.text
    img.alpha_composite(_glyph_layer((side, side), kind, ICON_BUTTON / 2, ICON_BUTTON / 2, 20, _hex_rgb(color), 1.0, k))
    out = int(round(ICON_BUTTON * scale))
    return img.resize((out, out), Image.Resampling.LANCZOS)


class _HeaderCanvas(tk.Canvas):
    """Shared plumbing: one image item, hover / press / focus tracking, Return / Space activation."""

    _width_px = SWITCH_W
    _height_px = SWITCH_H

    def __init__(self, master, command, **kwargs):
        from PIL import ImageTk

        self._scale = ui_scale(master)
        kwargs.setdefault("width", int(round(self._width_px * self._scale)))
        kwargs.setdefault("height", int(round(self._height_px * self._scale)))
        kwargs.setdefault("highlightthickness", 0)
        kwargs.setdefault("bd", 0)
        kwargs.setdefault("cursor", "hand2")
        kwargs.setdefault("takefocus", 1)
        super().__init__(master, **kwargs)
        self._command = command
        self._p = LIGHT
        self._hover = False
        self._pressed = False
        self._focused = False
        self._photo = ImageTk.PhotoImage(
            _blank(int(round(self._width_px * self._scale)), int(round(self._height_px * self._scale))), master=self
        )
        self._item = self.create_image(0, 0, image=self._photo, anchor="nw")
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Return>", self._activate)
        self.bind("<KP_Enter>", self._activate)
        self.bind("<space>", self._activate)
        self.bind("<Enter>", lambda e: self._set(hover=True))
        self.bind("<Leave>", lambda e: self._set(hover=False, pressed=False))
        self.bind("<FocusIn>", lambda e: self._set(focused=True))
        self.bind("<FocusOut>", lambda e: self._set(focused=False))

    def _set(self, **changes) -> None:
        for key, value in changes.items():
            setattr(self, "_" + key, value)
        self._redraw()

    def _on_press(self, _event=None):
        self.focus_set()
        self._set(pressed=True)

    def _on_release(self, event):
        was_pressed = self._pressed
        self._set(pressed=False)
        inside = 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()
        if was_pressed and inside and self._command:
            self._command()

    def _activate(self, _event=None):
        if self._command:
            self._command()
        return "break"

    def _show(self, image) -> None:
        try:
            self._photo.paste(image)
        except tk.TclError:
            pass

    def _redraw(self) -> None:  # pragma: no cover - overridden
        raise NotImplementedError


def _blank(w: int, h: int):
    from PIL import Image

    return Image.new("RGBA", (w, h), (0, 0, 0, 0))


class ThemeSwitch(_HeaderCanvas):
    """Sun | moon pill with a sliding knob; ``command`` asks for the other theme."""

    _width_px = SWITCH_W
    _height_px = SWITCH_H

    def __init__(self, master, command, **kwargs):
        super().__init__(master, command, **kwargs)
        self._mode = LIGHT_MODE
        self._t = 0.0
        self._anim_job = None
        self._anim_from = 0.0
        self._anim_to = 0.0
        self._anim_start = 0.0
        self.bind("<Destroy>", lambda e: self._stop_anim() if e.widget is self else None, add="+")
        self._redraw()

    def mode(self) -> str:
        return self._mode

    def animating(self) -> bool:
        return self._anim_job is not None

    def set_state(self, mode: str, palette: Palette, animate: bool = False) -> None:
        """Show ``mode``. Slides only when ``animate`` (a user interaction), never at startup."""
        mode = normalize_theme(mode)
        changed = mode != self._mode
        self._mode = mode
        self._p = palette
        try:
            self.configure(bg=palette.surface)
        except tk.TclError:
            return
        target = 1.0 if mode == DARK_MODE else 0.0
        self._stop_anim()
        if animate and changed and not reduced_motion() and self.winfo_ismapped():
            self._anim_from, self._anim_to = self._t, target
            self._anim_start = time.monotonic()
            self._tick()
        else:
            self._t = target
            self._redraw()

    def _tick(self) -> None:
        elapsed = (time.monotonic() - self._anim_start) * 1000.0
        x = min(1.0, elapsed / SLIDE_MS)
        eased = 4 * x**3 if x < 0.5 else 1 - ((-2 * x + 2) ** 3) / 2  # in-out cubic
        self._t = self._anim_from + (self._anim_to - self._anim_from) * eased
        self._redraw()
        if x >= 1.0:
            self._anim_job = None
            return
        try:
            self._anim_job = self.after(FRAME_MS, self._tick)
        except tk.TclError:
            self._anim_job = None

    def _stop_anim(self) -> None:
        if self._anim_job is not None:
            try:
                self.after_cancel(self._anim_job)
            except tk.TclError:
                pass
            self._anim_job = None

    def _redraw(self) -> None:
        p = self._p
        try:
            self.configure(bg=p.surface)
        except tk.TclError:
            return
        self._show(
            render_theme_switch(
                self._t, self._scale, p.accent, p.focus, hover=self._hover, pressed=self._pressed, focused=self._focused
            )
        )


class IconButton(_HeaderCanvas):
    """36x36 rounded square with a vector icon (``gear``); same hover / press / focus language."""

    _width_px = ICON_BUTTON
    _height_px = ICON_BUTTON

    def __init__(self, master, command, kind: str = "gear", **kwargs):
        self._kind = kind
        super().__init__(master, command, **kwargs)
        self._enabled = True
        self._redraw()

    def set_palette(self, palette: Palette) -> None:
        self._p = palette
        self._redraw()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self.configure(cursor="hand2" if enabled else "arrow", takefocus=1 if enabled else 0)
        self._redraw()

    def _activate(self, _event=None):
        return super()._activate() if self._enabled else "break"

    def _on_release(self, event):
        if self._enabled:
            super()._on_release(event)

    def _redraw(self) -> None:
        p = self._p
        try:
            self.configure(bg=p.surface)
        except tk.TclError:
            return
        self._show(
            render_icon_button(
                self._kind,
                self._scale,
                p,
                hover=self._hover and self._enabled,
                pressed=self._pressed,
                focused=self._focused,
                enabled=self._enabled,
            )
        )


# Compatibility: older code (the extractor window) still imports ThemeToggle.
ThemeToggle = ThemeSwitch


# ----------------------------------------------------------------------------- drop zone / segmented control
PANEL_RADIUS = 16  # panels 14-18 px
ZONE_H = 92
SEG_H = 36
SEG_W = 70


def _mix_hex(a: str, b: str, t: float) -> str:
    r, g, b_ = _mix_rgb(a, b, t)
    return f"#{r:02X}{g:02X}{b_:02X}"


def _stroke(draw, pts, width, fill=255, closed=False):
    """Polyline with round joins and caps (PIL's own line joins are square)."""
    seq = list(pts) + ([pts[0]] if closed else [])
    for (x1, y1), (x2, y2) in zip(seq, seq[1:]):
        draw.line((x1, y1, x2, y2), fill=fill, width=int(round(width)))
    r = width / 2
    for x, y in seq:
        draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)


def _zone_glyph(kind: str, size, cx, cy, g, rgb, k):
    """upload / folder / file glyph (outline style, matching the sun and gear) as an RGBA layer."""
    from PIL import Image, ImageDraw

    mask = Image.new("L", size, 0)
    d = ImageDraw.Draw(mask)
    cx, cy, g = cx * k, cy * k, g * k
    w = max(1.6 * k, g * 0.09)
    if kind == "upload":
        top, bot = cy - g * 0.34, cy + g * 0.12
        _stroke(d, [(cx, bot), (cx, top)], w)
        _stroke(d, [(cx - g * 0.2, top + g * 0.2), (cx, top), (cx + g * 0.2, top + g * 0.2)], w)
        tray = cy + g * 0.34
        _stroke(d, [(cx - g * 0.36, cy + g * 0.12), (cx - g * 0.36, tray), (cx + g * 0.36, tray), (cx + g * 0.36, cy + g * 0.12)], w)
    elif kind == "folder":
        x0, x1, y0, y1 = cx - g * 0.4, cx + g * 0.4, cy - g * 0.26, cy + g * 0.3
        pts = [(x0, y1), (x0, y0), (cx - g * 0.1, y0), (cx + g * 0.02, y0 + g * 0.12), (x1, y0 + g * 0.12), (x1, y1)]
        _stroke(d, pts, w, closed=True)
    else:  # file
        x0, x1, y0, y1 = cx - g * 0.28, cx + g * 0.28, cy - g * 0.4, cy + g * 0.4
        fold = g * 0.2
        _stroke(d, [(x0, y0), (x1 - fold, y0), (x1, y0 + fold), (x1, y1), (x0, y1)], w, closed=True)
        _stroke(d, [(x1 - fold, y0), (x1 - fold, y0 + fold), (x1, y0 + fold)], w)
        _stroke(d, [(x0 + g * 0.14, cy + g * 0.02), (x1 - g * 0.14, cy + g * 0.02)], w * 0.8)
        _stroke(d, [(x0 + g * 0.14, cy + g * 0.2), (x1 - g * 0.14, cy + g * 0.2)], w * 0.8)
    layer = Image.new("RGBA", size, rgb + (0,))
    layer.putalpha(mask)
    return layer


def _rounded_outline_points(w, h, r, step):
    """Points along a rounded rectangle's outline, ``step`` apart (for dashing)."""
    pts = []
    corners = [
        (w - r, r, -90, 0),
        (w - r, h - r, 0, 90),
        (r, h - r, 90, 180),
        (r, r, 180, 270),
    ]
    arc_n = max(6, int(math.pi * r / 2 / step))
    for index, (cx, cy, a0, a1) in enumerate(corners):
        for i in range(arc_n + 1):
            a = math.radians(a0 + (a1 - a0) * i / arc_n)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    pts.append(pts[0])
    return pts


def _dashed(draw, pts, width, dash, gap, fill):
    r = width / 2
    on, left = True, dash
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        length = math.hypot(x2 - x1, y2 - y1)
        if length == 0:
            continue
        pos = 0.0
        while pos < length:
            seg = min(left, length - pos)
            if on:
                ax, ay = x1 + (x2 - x1) * pos / length, y1 + (y2 - y1) * pos / length
                bx, by = x1 + (x2 - x1) * (pos + seg) / length, y1 + (y2 - y1) * (pos + seg) / length
                draw.line((ax, ay, bx, by), fill=fill, width=int(round(width)))
                draw.ellipse((ax - r, ay - r, ax + r, ay + r), fill=fill)
                draw.ellipse((bx - r, by - r, bx + r, by + r), fill=fill)
            pos += seg
            left -= seg
            if left <= 1e-6:
                on = not on
                left = dash if on else gap


def _drop_zone_look(p: "Palette", state: str):
    """(fill, border, dashed, border width) of the drop zone panel for ``state``."""
    base = _mix_hex(p.surface, p.bg, 0.55) if p.surface != p.bg else p.surface
    if state == "drag":
        return _mix_hex(p.surface, p.accent, 0.12), p.accent, False, 2.0
    if state == "hover":
        return _mix_hex(p.surface, p.accent, 0.05), p.accent, True, 1.5
    if state == "focus":
        return base, p.focus, True, 2.0
    if state == "selected":
        return base, p.border, False, 1.0
    if state == "disabled":
        return p.bg, p.border, False, 1.0
    return base, _mix_hex(p.border, p.muted, 0.35), True, 1.5


def render_drop_zone(w, h, scale, p: "Palette", *, state: str, icon: str):
    """Panel background + border + icon disc. state: idle | hover | drag | selected | disabled | focus."""
    from PIL import Image, ImageDraw

    k = scale * _SS
    size = (max(8, int(round(w * k))), max(8, int(round(h * k))))
    fill, border, dashed, bw = _drop_zone_look(p, state)
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    radius = PANEL_RADIUS * k
    d.rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=_hex_rgb(fill) + (255,))
    if dashed:
        inset = bw * k / 2 + 0.5 * k
        pts = _rounded_outline_points(size[0] - 2 * inset, size[1] - 2 * inset, radius - inset, k)
        pts = [(x + inset, y + inset) for x, y in pts]
        _dashed(d, pts, bw * k, 7 * k, 5 * k, _hex_rgb(border) + (255,))
    else:
        d.rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, outline=_hex_rgb(border) + (255,), width=int(round(bw * k)))
    disc = 48
    dx, dy = 16 + disc / 2, h / 2
    disc_fill = p.accent if state == "drag" else _mix_hex(p.surface, p.accent, 0.16)
    r = disc / 2 * k
    d.ellipse((dx * k - r, dy * k - r, dx * k + r, dy * k + r), fill=_hex_rgb(disc_fill) + (255,))
    glyph_rgb = _hex_rgb("#FFFFFF" if state == "drag" else p.accent)
    img.alpha_composite(_zone_glyph(icon, size, dx, dy, 26, glyph_rgb, k))
    return img.resize((int(round(w * scale)), int(round(h * scale))), Image.Resampling.LANCZOS)


def _elide_middle(text: str, font, max_px: int) -> str:
    if max_px <= 0 or font.measure(text) <= max_px:
        return text
    ell = "…"
    keep_tail = min(len(text) - 1, max(8, len(text) // 2))
    head = len(text) - keep_tail
    # shrink alternately until it fits
    while head > 1 or keep_tail > 4:
        candidate = text[:head] + ell + text[len(text) - keep_tail :]
        if font.measure(candidate) <= max_px:
            return candidate
        if head > keep_tail * 0.6 and head > 1:
            head -= 1
        elif keep_tail > 4:
            keep_tail -= 1
        else:
            head -= 1
    return ell + text[len(text) - 4 :]


def copy_to_clipboard(widget: tk.Misc, text: str) -> None:
    try:
        widget.clipboard_clear()
        widget.clipboard_append(text)
    except tk.TclError:
        pass


class CopiedToast:
    """Tiny "Copied" label at a screen point; owned by the app window, never topmost."""

    def __init__(self, widget: tk.Widget, x_root: int, y_root: int, palette_getter=current_palette,
                 text: str = "Copied", duration_ms: int = 900):
        p = palette_getter()
        owner = widget.winfo_toplevel()
        tw = tk.Toplevel(owner)
        tw.withdraw()
        tw.wm_overrideredirect(True)
        try:
            tw.transient(owner)
        except tk.TclError:
            pass
        tk.Label(
            tw, text=text, bg=p.surface, fg=p.muted,
            font=(FONT_UI, 8), padx=6, pady=1, bd=0, highlightthickness=1,
            highlightbackground=p.border, highlightcolor=p.border,
        ).pack()
        tw.geometry(f"+{x_root + 8}+{y_root - 22}")
        tw.deiconify()
        _keep_above_owner(tw, owner)
        self.window = tw
        tw.after(duration_ms, self.close)

    def close(self) -> None:
        try:
            self.window.destroy()
        except tk.TclError:
            pass


def make_text_copyable(text: tk.Text, palette_getter=current_palette) -> None:
    """Read-only Text (state disabled) stays selectable: Ctrl+C copies the selection
    (or everything), Ctrl+A selects all."""

    def selected() -> str:
        try:
            return text.get("sel.first", "sel.last")
        except tk.TclError:
            return ""

    def everything() -> str:
        return text.get("1.0", "end-1c").rstrip("\n")

    def copy(_event=None):
        chosen = selected() or everything()
        if chosen:
            copy_to_clipboard(text, chosen)
        return "break"

    def select_all(_event=None):
        text.tag_add("sel", "1.0", "end-1c")
        return "break"

    text.bind("<Button-1>", lambda e: text.focus_set(), add="+")
    for seq in ("<Control-c>", "<Control-C>", "<Control-Insert>"):
        text.bind(seq, copy)
    for seq in ("<Control-a>", "<Control-A>"):
        text.bind(seq, select_all)
    text.copy_selection = copy
    text.select_everything = select_all
    text.copy_all = lambda: copy_to_clipboard(text, everything())


class SelectableMessage(tk.Text):
    """A borderless read-only Text that looks like a label; a left click copies the whole
    message and shows a small "Copied" toast. Wraps to its width and grows to fit (up to ``max_lines``)."""

    def __init__(self, master, *, font, max_lines: int = 6, palette_getter=current_palette, bg=None):
        super().__init__(
            master,
            height=1,
            wrap="word",
            relief="flat",
            bd=0,
            padx=0,
            pady=0,
            font=font,
            highlightthickness=0,
            cursor="hand2",
            takefocus=0,
            state="disabled",
            exportselection=False,
        )
        self._max_lines = max_lines
        self._palette_getter = palette_getter
        self._bg = bg
        self._kind = "hint"
        self.toast: CopiedToast | None = None
        self.bind("<Button-1>", self._click_copy)
        for seq in ("<B1-Motion>", "<Double-Button-1>", "<Triple-Button-1>", "<Shift-Button-1>"):
            self.bind(seq, lambda e: "break")
        for seq in ("<Control-c>", "<Control-C>", "<Control-Insert>"):
            self.bind(seq, lambda e: (copy_to_clipboard(self, self.message()), "break")[1])
        self.bind("<Configure>", lambda e: self._fit(), add="+")
        self.set_palette()

    def set_message(self, message: str, kind: str = "hint") -> None:
        self._kind = kind
        self.configure(state="normal")
        self.delete("1.0", "end")
        self.insert("1.0", message)
        self.configure(state="disabled")
        self.set_palette()
        self._fit()

    def message(self) -> str:
        return self.get("1.0", "end-1c")

    def _click_copy(self, event) -> str:
        message = self.message().strip()
        if message:
            copy_to_clipboard(self, message)
            if self.toast is not None:
                self.toast.close()
            try:
                self.toast = CopiedToast(self, event.x_root, event.y_root, self._palette_getter)
            except tk.TclError:
                self.toast = None
        return "break"

    def set_palette(self, bg: str | None = None) -> None:
        if bg is not None:
            self._bg = bg
        p = self._palette_getter()
        colour = {"warn": p.danger, "error": p.danger, "info": p.info}.get(self._kind, p.muted)
        try:
            self.configure(
                bg=self._bg or p.surface,
                fg=colour,
                insertbackground=colour,
                selectbackground=p.accent,
                selectforeground="#FFFFFF",
                inactiveselectbackground=p.accent,
            )
        except tk.TclError:
            pass

    def _fit(self) -> None:
        try:
            lines = self.count("1.0", "end", "displaylines")
            lines = (lines[0] if isinstance(lines, tuple) else lines) or 1
            want = max(1, min(self._max_lines, lines))
            if int(self.cget("height")) != want:
                self.configure(height=want)
        except tk.TclError:
            pass


class DropZone(tk.Canvas):
    """Drag-and-drop target for IQ files or a folder, with a visible Browse button.

    Empty: icon, "Drop IQ files or a folder here", and the formats. After a choice: the
    path (shortened in the middle, full path in a tooltip) and a short summary line.
    """

    TITLE = "Drop IQ files or a folder here"

    def __init__(self, master, browse_command, on_drop=None, *, palette_getter=current_palette, dnd_files=None, root=None):
        from PIL import ImageTk
        import tkinter.font as tkfont

        self._scale = ui_scale(master)
        self._palette_getter = palette_getter
        self._browse_command = browse_command
        self._on_drop = on_drop
        self._h = int(round(ZONE_H * self._scale))
        super().__init__(master, height=self._h, highlightthickness=0, bd=0, cursor="hand2", takefocus=1)
        self._zone_w = 600
        self._hover = False
        self._drag = False
        self._focused = False
        self._disabled = False
        self._path = ""
        self._kind_icon = "upload"
        self._info = ""
        self._info_kind = "hint"
        self._subtitle = ""
        self._title_font = tkfont.Font(family=FONT_UI_SEMIBOLD, size=PT_SECTION)
        self._path_font = tkfont.Font(family=FONT_UI_SEMIBOLD, size=PT_BODY)
        self._sub_font = tkfont.Font(family=FONT_UI, size=PT_SMALL)
        self._photo = ImageTk.PhotoImage(_blank(8, 8), master=self)
        self._bg_item = self.create_image(0, 0, image=self._photo, anchor="nw")
        self._title_item = self.create_text(0, 0, anchor="w", text=self.TITLE, font=self._title_font)
        self._sub_item = self.create_text(0, 0, anchor="nw", text="", font=self._sub_font)
        self.browse_button = ttk.Button(self, text="Browse", style="Browse.TButton", width=9, command=self._browse)
        self._button_window = self.create_window(0, 0, window=self.browse_button, anchor="e")
        self.info_text = SelectableMessage(self, font=self._sub_font, max_lines=2, palette_getter=palette_getter)
        self._info_window = self.create_window(0, 0, window=self.info_text, anchor="nw", state="hidden")
        self._tip = Tooltip(self, "Drop IQ files or a folder here, or choose Browse.", palette_getter)
        self._redraw_job = None
        self.bind("<Configure>", self._on_configure, add="+")
        self.bind("<Enter>", lambda e: self._set(_hover=True), add="+")
        self.bind("<Leave>", lambda e: self._set(_hover=False), add="+")
        self.bind("<FocusIn>", lambda e: self._set(_focused=True))
        self.bind("<FocusOut>", lambda e: self._set(_focused=False))
        self.bind("<ButtonRelease-1>", self._on_click, add="+")
        self.bind("<Return>", lambda e: self._browse() or "break")
        self.bind("<space>", lambda e: self._browse() or "break")
        self.bind("<Destroy>", lambda e: self._cancel_redraw() if e.widget is self else None, add="+")
        self._dnd_files = dnd_files
        self._dnd_root = root
        self._register_dnd()
        self._redraw_now()

    # ----- drag and drop -------------------------------------------------
    def _register_dnd(self) -> None:
        if not self._dnd_files:
            return
        try:
            self.drop_target_register(self._dnd_files)
            self.dnd_bind("<<DropEnter>>", self._dnd_enter)
            self.dnd_bind("<<DropLeave>>", self._dnd_leave)
            self.dnd_bind("<<Drop>>", self._dnd_drop)
            root = self._dnd_root
            if root is not None:
                root.dnd_bind("<<DropEnter>>", self._dnd_enter)
                root.dnd_bind("<<DropLeave>>", self._dnd_leave)
        except Exception:
            pass

    def _dnd_enter(self, event=None):
        if not self._disabled:
            self._set(_drag=True)
        return getattr(event, "action", "copy")

    def _dnd_leave(self, event=None):
        self._set(_drag=False)
        return getattr(event, "action", "copy")

    def _dnd_drop(self, event=None):
        self._set(_drag=False)
        if self._on_drop is not None and event is not None:
            self._on_drop(event)
        return getattr(event, "action", "copy")

    # ----- public state --------------------------------------------------
    def set_enabled(self, enabled: bool) -> None:
        self._disabled = not enabled
        try:
            self.browse_button.configure(state="normal" if enabled else "disabled")
            self.configure(cursor="hand2" if enabled else "arrow", takefocus=1 if enabled else 0)
        except tk.TclError:
            return
        self._redraw()

    def set_content(self, path: str, info: str, kind: str, is_dir: bool = False) -> None:
        """``path`` empty shows the empty prompt; ``kind``: hint | info | warn."""
        self._path = path
        self._info = info
        self._info_kind = kind
        self._kind_icon = "upload" if not path else "folder" if is_dir else "file"
        if self.info_text.message() != info or self.info_text._kind != kind:
            self.info_text.set_message(info, kind)
        full = path if not path else (path + ("\n" + info if info else ""))
        self._tip.text = full or "Drop IQ files or a folder here, or choose Browse."
        self._redraw()

    def set_palette(self) -> None:
        self._redraw()

    # ----- internals -----------------------------------------------------
    def _set(self, **changes) -> None:
        for key, value in changes.items():
            setattr(self, key, value)
        self._redraw()

    def _browse(self):
        if not self._disabled and self._browse_command:
            self._browse_command()

    def _on_click(self, event):
        if self._disabled:
            return
        self.focus_set()
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self._browse()

    def _on_configure(self, event) -> None:
        if abs(event.width - self._zone_w) > 1:
            self._zone_w = max(120, event.width)
            self._redraw()

    def _cancel_redraw(self) -> None:
        if self._redraw_job is not None:
            try:
                self.after_cancel(self._redraw_job)
            except tk.TclError:
                pass
            self._redraw_job = None

    def _redraw(self) -> None:
        if self._redraw_job is None:
            try:
                self._redraw_job = self.after_idle(self._redraw_now)
            except tk.TclError:
                pass

    def _visual_state(self) -> str:
        if self._disabled:
            return "disabled"
        if self._drag:
            return "drag"
        if self._hover:
            return "hover"
        if self._focused:
            return "focus"
        return "selected" if self._path else "idle"

    def _redraw_now(self) -> None:
        self._redraw_job = None
        p = self._palette_getter()
        w, h = self._zone_w, self._h
        try:
            self.configure(bg=p.surface)
            from PIL import ImageTk

            image = render_drop_zone(w / self._scale, h / self._scale, self._scale, p, state=self._visual_state(), icon=self._kind_icon)
            self._photo = ImageTk.PhotoImage(image, master=self)
            self.itemconfigure(self._bg_item, image=self._photo)
            s = self._scale
            text_x = int((16 + 48 + 16) * s)
            button_w = max(self.browse_button.winfo_reqwidth(), int(80 * s))
            right = w - int(16 * s)
            self.coords(self._button_window, right, h // 2)
            max_text = max(40, right - button_w - int(14 * s) - text_x)
            fg = p.muted if self._disabled else p.text
            if not self._path:
                self.itemconfigure(self._title_item, text=self.TITLE, font=self._title_font, fill=fg)
                self.coords(self._title_item, text_x, h // 2 - int(11 * s))
                self.itemconfigure(
                    self._sub_item,
                    text=f"{iq_formats_text()} · or click Browse",
                    fill=p.muted,
                    width=max_text,
                )
                self.coords(self._sub_item, text_x, h // 2 + int(4 * s))
                self.itemconfigure(self._sub_item, state="normal")
                self.itemconfigure(self._info_window, state="hidden")
            else:
                shown = _elide_middle(self._path, self._path_font, max_text)
                self.itemconfigure(self._title_item, text=shown, font=self._path_font, fill=fg)
                self.coords(self._title_item, text_x, h // 2 - int(18 * s))
                self.itemconfigure(self._sub_item, state="hidden")
                self.info_text.set_palette(bg=_drop_zone_look(p, self._visual_state())[0])
                self.coords(self._info_window, text_x, h // 2 - int(6 * s))
                self.itemconfigure(
                    self._info_window,
                    width=max_text,
                    state="normal" if self._info else "hidden",
                )
        except tk.TclError:
            pass


def iq_formats_text() -> str:
    try:
        import iq_formats

        return iq_formats.FORMATS_TEXT
    except Exception:
        return "WAVE, XDAT, NCP, HDF5, SigMF or raw IQ"


class InfoShim:
    """Keeps the ``file_info_label.configure(style=...)`` call sites working: records the
    message kind (hint | info | warn) and tells the owner to refresh the drop zone."""

    _KINDS = {"Warn.TLabel": "warn", "Info.TLabel": "info"}

    def __init__(self, on_change):
        self.kind = "hint"
        self._on_change = on_change

    def configure(self, **kw) -> None:
        style = kw.get("style")
        if style:
            self.kind = self._KINDS.get(style, "hint")
        self._on_change()

    config = configure

class SegmentedControl(tk.Canvas):
    """One pill with N equal segments (one selected, accent filled); a StringVar holds the value.

    Keyboard: Tab focuses the control, Left / Right (or Up / Down) change the selection,
    Home / End jump to the ends. A value matching no segment (a custom entry) selects nothing.
    """

    def __init__(self, master, options, variable: tk.StringVar, command=None, *, palette_getter=current_palette):
        import tkinter.font as tkfont

        self._scale = ui_scale(master)
        self._segments = list(options)
        self._var = variable
        self._command = command
        self._palette_getter = palette_getter
        self._seg_w = int(round(SEG_W * self._scale))
        self._h = int(round(SEG_H * self._scale))
        width = self._seg_w * len(self._segments)
        super().__init__(
            master, width=width, height=self._h, highlightthickness=0, bd=0, cursor="hand2", takefocus=1
        )
        self._hover = -1
        self._focused = False
        self._enabled = True
        self._font = tkfont.Font(family=FONT_UI_SEMIBOLD, size=PT_BODY)
        from PIL import ImageTk

        self._photo = ImageTk.PhotoImage(_blank(width, self._h), master=self)
        self._bg_item = self.create_image(0, 0, image=self._photo, anchor="nw")
        self._labels = [
            self.create_text(self._seg_w * i + self._seg_w // 2, self._h // 2, text=label, font=self._font)
            for i, (label, _value) in enumerate(self._segments)
        ]
        self._trace = self._var.trace_add("write", lambda *_: self._redraw())
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", lambda e: self._set_hover(-1))
        self.bind("<ButtonRelease-1>", self._on_click, add="+")
        self.bind("<FocusIn>", lambda e: self._set_focus(True))
        self.bind("<FocusOut>", lambda e: self._set_focus(False))
        for key, step in (("<Left>", -1), ("<Up>", -1), ("<Right>", 1), ("<Down>", 1)):
            self.bind(key, lambda e, s=step: self._step(s))
        self.bind("<Home>", lambda e: self._select(0))
        self.bind("<End>", lambda e: self._select(len(self._segments) - 1))
        self._redraw()

    # ----- state ---------------------------------------------------------
    def selected_index(self) -> int:
        current = self._var.get().strip()
        for index, (_label, value) in enumerate(self._segments):
            if current == value:
                return index
            try:
                if float(current) == float(value):
                    return index
            except ValueError:
                continue
        return -1

    def configure(self, cnf=None, **kw):  # noqa: D401 - Tk-style, so busy-state loops can treat it like a button
        if "state" in kw:
            self._enabled = str(kw.pop("state")) != "disabled"
            super().configure(cursor="hand2" if self._enabled else "arrow", takefocus=1 if self._enabled else 0)
            self._redraw()
        if cnf or kw:
            return super().configure(cnf, **kw)
        return None

    config = configure

    def _select(self, index: int):
        if not self._enabled or not 0 <= index < len(self._segments):
            return "break"
        self._var.set(self._segments[index][1])
        if self._command:
            self._command(self._segments[index][1])
        return "break"

    def _step(self, delta: int):
        current = self.selected_index()
        if current < 0:
            return self._select(0 if delta > 0 else len(self._segments) - 1)
        return self._select(max(0, min(len(self._segments) - 1, current + delta)))

    def _index_at(self, x: int) -> int:
        return x // self._seg_w if 0 <= x < self._seg_w * len(self._segments) else -1

    def _on_motion(self, event) -> None:
        self._set_hover(self._index_at(event.x))

    def _set_hover(self, index: int) -> None:
        if index != self._hover:
            self._hover = index
            self._redraw()

    def _set_focus(self, focused: bool) -> None:
        self._focused = focused
        self._redraw()

    def _on_click(self, event) -> None:
        if not self._enabled:
            return
        self.focus_set()
        index = self._index_at(event.x)
        if index >= 0 and 0 <= event.y < self._h:
            self._select(index)

    def set_palette(self) -> None:
        self._redraw()

    def _on_destroy(self, event) -> None:
        if event.widget is self:
            try:
                self._var.trace_remove("write", self._trace)
            except (tk.TclError, ValueError):
                pass
            self._enabled = False
            self._dead = True

    def _redraw(self) -> None:
        from PIL import Image, ImageDraw, ImageTk

        if getattr(self, "_dead", False):
            return
        p = self._palette_getter()
        try:
            self.configure(bg=p.surface)
        except tk.TclError:
            return
        k = self._scale * _SS
        n = len(self._segments)
        size = (int(round(self._seg_w * n / self._scale * k)), int(round(self._h / self._scale * k)))
        img = Image.new("RGBA", size, (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        border = p.focus if self._focused else p.border
        bw = (2.0 if self._focused else 1.0) * k
        radius = CONTROL_RADIUS * k
        track = p.bg if self._enabled else _mix_hex(p.bg, p.surface, 0.5)
        d.rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=_hex_rgb(border) + (255,))
        d.rounded_rectangle(
            (bw, bw, size[0] - 1 - bw, size[1] - 1 - bw), radius=radius - bw, fill=_hex_rgb(track) + (255,)
        )
        selected = self.selected_index()
        seg = size[0] / n
        inset = 3 * k
        for index in range(n):
            x0, x1 = seg * index + inset, seg * (index + 1) - inset
            y0, y1 = inset, size[1] - 1 - inset
            if index == selected:
                fill = p.accent_hover if self._hover == index and self._enabled else p.accent
                if not self._enabled:
                    fill = p.primary_disabled_bg
                d.rounded_rectangle((x0, y0, x1, y1), radius=radius - inset, fill=_hex_rgb(fill) + (255,))
            elif self._hover == index and self._enabled:
                d.rounded_rectangle((x0, y0, x1, y1), radius=radius - inset, fill=_hex_rgb(p.button_hover) + (255,))
        out = (self._seg_w * n, self._h)
        self._photo = ImageTk.PhotoImage(img.resize(out, Image.Resampling.LANCZOS), master=self)
        try:
            self.itemconfigure(self._bg_item, image=self._photo)
            for index, item in enumerate(self._labels):
                if not self._enabled:
                    color = p.primary_disabled_fg if index == selected else p.muted
                elif index == selected:
                    color = "#FFFFFF"
                elif self._hover == index:
                    color = p.accent
                else:
                    color = p.text
                self.itemconfigure(item, fill=color)
        except tk.TclError:
            pass


class PrimaryButton(tk.Button):
    """Recorder QPushButton#primary: accent fill, white bold 14px text, 38px tall."""

    def __init__(self, master, **kwargs):
        kwargs.setdefault("relief", "flat")
        kwargs.setdefault("bd", 0)
        kwargs.setdefault("cursor", "hand2")
        kwargs.setdefault("font", (FONT_UI, PT_PRIMARY, "bold"))
        kwargs.setdefault("padx", px(master, 18))
        # tk.Button adds its own internal padding; 3px here lands at ~38px tall.
        kwargs.setdefault("pady", px(master, 3))
        kwargs.setdefault("highlightthickness", 1)
        super().__init__(master, **kwargs)
        self._p = LIGHT
        self._hover = False
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")
        self.apply_palette(LIGHT)

    def apply_palette(self, p: Palette) -> None:
        self._p = p
        self._paint()

    def _on_enter(self, _event=None):
        self._hover = True
        self._paint()

    def _on_leave(self, _event=None):
        self._hover = False
        self._paint()

    def _paint(self) -> None:
        p = self._p
        disabled = str(self.cget("state")) == "disabled"
        if disabled:
            bg, fg = p.primary_disabled_bg, p.primary_disabled_fg
        elif self._hover:
            bg, fg = p.accent_hover, "#FFFFFF"
        else:
            bg, fg = p.accent, "#FFFFFF"
        try:
            self.configure(
                bg=bg,
                fg=fg,
                activebackground=p.accent_pressed,
                activeforeground="#FFFFFF",
                disabledforeground=p.primary_disabled_fg,
                highlightbackground=bg,
                highlightcolor=p.focus,
            )
        except tk.TclError:
            pass


class ThemedDialog(tk.Toplevel):
    """Modal message box drawn with the app palette (the Recorder's QDialog look).

    kind: "info" | "warning" | "error" | "question". buttons: labels left to
    right; the last one is the default (Enter). Escape picks `cancel_label`
    when given, else the first button. `result` holds the pressed label.
    """

    _GLYPH = {"info": "i", "warning": "!", "error": "!", "question": "?"}

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        message: str,
        *,
        kind: str = "info",
        buttons: tuple[str, ...] = ("OK",),
        cancel_label: str | None = None,
        palette_getter=current_palette,
    ):
        super().__init__(parent)
        p = palette_getter()
        self.result: str | None = None
        self._cancel_label = cancel_label or buttons[0]
        self.withdraw()
        self.title(title)
        self.configure(bg=p.surface, highlightthickness=1, highlightbackground=p.border)
        self.resizable(False, False)
        try:
            self.transient(parent.winfo_toplevel())
        except tk.TclError:
            pass

        s = ui_scale(self)
        body = tk.Frame(self, bg=p.surface, bd=0, highlightthickness=0)
        body.pack(fill="both", expand=True, padx=int(20 * s), pady=(int(18 * s), int(12 * s)))

        glyph_color = {"error": p.danger, "warning": p.danger, "question": p.accent}.get(kind, p.accent)
        size = int(30 * s)
        glyph = tk.Canvas(body, width=size, height=size, bg=p.surface, bd=0, highlightthickness=0)
        glyph.grid(row=0, column=0, rowspan=2, sticky="n", padx=(0, int(14 * s)))
        glyph.create_oval(1, 1, size - 1, size - 1, fill=glyph_color, outline="")
        glyph.create_text(
            size / 2,
            size / 2,
            text=self._GLYPH.get(kind, "i"),
            fill="#FFFFFF",
            font=(FONT_UI, PT_SECTION, "bold"),
        )

        tk.Label(
            body,
            text=title,
            bg=p.surface,
            fg=p.text,
            font=(FONT_UI, PT_SECTION, "bold"),
            anchor="w",
            justify="left",
        ).grid(row=0, column=1, sticky="w")
        tk.Label(
            body,
            text=message,
            bg=p.surface,
            fg=p.text,
            font=(FONT_UI, PT_BODY),
            anchor="w",
            justify="left",
            wraplength=int(440 * s),
        ).grid(row=1, column=1, sticky="w", pady=(int(6 * s), 0))

        row = tk.Frame(self, bg=p.surface, bd=0, highlightthickness=0)
        row.pack(fill="x", padx=int(20 * s), pady=(0, int(16 * s)))
        self._buttons: list[tk.Widget] = []
        for index, label in enumerate(buttons):
            is_default = index == len(buttons) - 1
            if is_default:
                btn = PrimaryButton(
                    row,
                    text=label,
                    command=lambda l=label: self._choose(l),
                    padx=int(18 * s),
                    pady=int(2 * s),
                    font=(FONT_UI, PT_BODY, "bold"),
                )
                btn.apply_palette(p)
            else:
                btn = ttk.Button(
                    row,
                    text=label,
                    style="Secondary.TButton",
                    command=lambda l=label: self._choose(l),
                )
            btn.pack(side="right", padx=(int(8 * s), 0))
            self._buttons.append(btn)
        self.bind("<Return>", lambda e: self._choose(buttons[-1]))
        self.bind("<KP_Enter>", lambda e: self._choose(buttons[-1]))
        self.bind("<Escape>", lambda e: self._choose(self._cancel_label))
        self.protocol("WM_DELETE_WINDOW", lambda: self._choose(self._cancel_label))

        self.update_idletasks()
        self._center_over(parent)
        apply_windows_titlebar(self, dark=(current_mode() == DARK_MODE))
        self.deiconify()
        try:
            self._buttons[0].focus_set()
        except (tk.TclError, IndexError):
            pass

    def _center_over(self, parent: tk.Misc) -> None:
        try:
            top = parent.winfo_toplevel()
            px_, py_ = top.winfo_rootx(), top.winfo_rooty()
            pw, ph = top.winfo_width(), top.winfo_height()
            if pw < 50 or ph < 50:
                raise tk.TclError
        except tk.TclError:
            left, top_, aw, ah = available_workarea(self)
            px_, py_, pw, ph = left, top_, aw, ah
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        left, top_, aw, ah = available_workarea(self)
        x = min(max(left, px_ + (pw - w) // 2), left + aw - w)
        y = min(max(top_, py_ + (ph - h) // 2), top_ + ah - h)
        self.geometry(f"+{x}+{y}")

    def _choose(self, label: str) -> None:
        self.result = label
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()

    def run(self) -> str | None:
        """Block (modal) until a button is pressed; return its label."""
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.wait_window(self)
        return self.result


def _parent_alive(parent) -> bool:
    try:
        return parent is not None and bool(parent.winfo_exists())
    except tk.TclError:
        return False


def _message(parent, title, message, kind, buttons=("OK",), cancel_label=None):
    if not _parent_alive(parent):
        from tkinter import messagebox

        if kind == "question":
            return "Yes" if messagebox.askyesno(title, message) else "No"
        {"error": messagebox.showerror, "warning": messagebox.showwarning}.get(
            kind, messagebox.showinfo
        )(title, message)
        return "OK"
    dialog = ThemedDialog(
        parent, title, message, kind=kind, buttons=buttons, cancel_label=cancel_label
    )
    return dialog.run()


def show_info(parent, title: str, message: str) -> None:
    _message(parent, title, message, "info")


def show_warning(parent, title: str, message: str) -> None:
    _message(parent, title, message, "warning")


def show_error(parent, title: str, message: str) -> None:
    _message(parent, title, message, "error")


def ask_yes_no(parent, title: str, message: str) -> bool:
    return _message(parent, title, message, "question", buttons=("No", "Yes"), cancel_label="No") == "Yes"
