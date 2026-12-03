import io
import json
import os
import queue
import sys
import threading
import time
import traceback
import tkinter as tk
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tkinter import filedialog, ttk

import app_update
import iq_formats
import iq_metadata
from iq_theme import (
    DARK_MODE,
    FONT_LOG,
    FONT_UI,
    LIGHT_MODE,
    PT_BODY,
    PT_HEADER,
    PT_SMALL,
    PrimaryButton,
    DropZone,
    IconButton,
    InfoShim,
    make_text_copyable,
    SegmentedControl,
    ThemeSwitch,
    Tooltip,
    apply_option_db,
    apply_ttk_styles,
    apply_windows_titlebar,
    ask_yes_no,
    color_combobox_popdown,
    current_mode,
    current_palette,
    fit_window_to_screen,
    hook_combobox_popdown,
    normalize_theme,
    px,
    set_current_mode,
    show_error,
    show_info,
    show_warning,
    theme_toggle_tooltip,
)

# iq_data pulls in numpy, soundfile, and (lazily) scipy + matplotlib. It is
# imported in a background thread after the window is on screen, and on first
# use if a file is picked before that finishes.
_engine_mod = None
_engine_lock = threading.Lock()


def engine():
    """Return the iq_data module, importing it on first use."""
    global _engine_mod
    if _engine_mod is None:
        with _engine_lock:
            if _engine_mod is None:
                import iq_data

                _engine_mod = iq_data
    return _engine_mod

try:
    from PIL import Image, ImageTk
except ImportError:  # pragma: no cover
    Image = None
    ImageTk = None

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    _TkBase = TkinterDnD.Tk
    _HAS_DND = True
except Exception:
    DND_FILES = None
    _TkBase = tk.Tk
    _HAS_DND = False


__version__ = "1.10.3"
# Converts IQ recordings from any sensor that writes these formats (same Sensorz look as the IQ Recorder).
APP_NAME = "IQ Spectrogram Converter"
COMPANY_NAME = "Sensorz"


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_dir() -> Path:
    """Bundled resources (PyInstaller extracts to _MEIPASS)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


APP_DIR = app_dir()
SETTINGS_NAME = ".iq_gui_settings.json"
RAW_TYPE_AUTO = "By extension"
CONVERTER_FOLDER_NAME = "IQ Spectogram Converter"


def preferred_library_dir() -> Path:
    return APP_DIR


def remap_legacy_library_path(raw: str) -> str:
    """Point old C: Collection/Results defaults at folders next to this app."""
    text = (raw or "").strip()
    if not text:
        return text
    normalized = text.replace("/", "\\")
    c_project = "C:\\" + CONVERTER_FOLDER_NAME
    if normalized.lower().startswith(c_project.lower()):
        suffix = normalized[len(c_project) :].lstrip("\\/")
        return str(APP_DIR / suffix) if suffix else str(APP_DIR)
    low = normalized.casefold()
    marker = "\\crfs iq recorder\\recordings"
    if low.startswith("c:\\users\\") and marker in low:
        return str(preferred_library_dir() / "IQ Collection")
    return text


DEFAULT_OUTPUT = preferred_library_dir() / "IQ Results"
DEFAULT_INPUT_DIR = preferred_library_dir() / "IQ Collection"


def _brand_icon_path(name: str) -> Path:
    """Local Sensorz assets (frozen builds use the bundled assets folder)."""
    here = Path(__file__).resolve().parent
    roots = [resource_dir() / "assets", here / "assets"]
    for folder in roots:
        path = folder / name
        if path.is_file():
            return path
    return (roots[0] if roots else here / "assets") / name


ICON_PNG_PATH = _brand_icon_path("sensorz_icon.png")
ICON_ICO_PATH = _brand_icon_path("sensorz_icon.ico")

RBW_PRESETS = [
    ("5 kHz", "5000"),
    ("15 kHz", "15000"),
    ("30 kHz", "30000"),
    ("50 kHz", "50000"),
]

STATUS_READY = "Ready"
STATUS_LOADING = "Loading engine…"
STATUS_CONVERTING = "Converting…"
STATUS_SAVED = "Image saved"
STATUS_CANCELLED = "Cancelled"
STATUS_FAILED = "Conversion failed"
RBW_TOOLTIP = "Lower values show finer frequency detail. Higher values process faster."
RANGE_MARKERS_TOOLTIP = (
    "Mark the requested recording range (dashed lines) and the sensor-reported range (dotted lines) "
    "on the spectrum and the spectrogram. The frequency axis shows absolute RF when the file gives its "
    "centre frequency. Only labels and lines change; the spectrum and spectrogram values do not."
)
RECORDER_HISTORY_TOOLTIP = (
    "Where the requested start/end frequencies come from when there is no Recorder manifest "
    "(.cellular.json) beside the recording: the IQ Recorder's recording history file. Leave blank to use "
    f"the {iq_metadata.HISTORY_ENV} environment variable or this PC's Recorder. The file is only read."
)


def parse_drop_paths(data):
    """Split a tkdnd <<Drop>> string into paths.

    tkdnd hands over a Tcl list: items with spaces are wrapped in braces
    (`{C:/My Files/a.wav} C:/b.wav`), and a literal brace or space may be
    backslash-escaped. This is a pure-Python equivalent of `tk.splitlist` so
    it can be unit-tested without a Tk root.
    """
    text = str(data or "")
    items = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "{":
            depth = 1
            j = i + 1
            buf = []
            while j < n and depth:
                c = text[j]
                if c == "\\" and j + 1 < n:
                    buf.append(text[j + 1])
                    j += 2
                    continue
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        j += 1
                        break
                buf.append(c)
                j += 1
            items.append("".join(buf))
            i = j
            continue
        buf = []
        while i < n and not text[i].isspace():
            if text[i] == "\\" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            buf.append(text[i])
            i += 1
        items.append("".join(buf))
    return [item for item in items if item]


FOLDER_PLACEHOLDER = "Convert this whole folder"


def _browse_file_or_folder(parent, initial_dir, filetypes):
    """Windows Open dialog that returns the clicked file, or the shown folder when Open is pressed without one."""
    import ctypes
    from ctypes import wintypes

    class OPENFILENAMEW(ctypes.Structure):
        _fields_ = [
            ("lStructSize", wintypes.DWORD), ("hwndOwner", wintypes.HWND), ("hInstance", wintypes.HINSTANCE),
            ("lpstrFilter", wintypes.LPCWSTR), ("lpstrCustomFilter", wintypes.LPWSTR), ("nMaxCustFilter", wintypes.DWORD),
            ("nFilterIndex", wintypes.DWORD), ("lpstrFile", wintypes.LPWSTR), ("nMaxFile", wintypes.DWORD),
            ("lpstrFileTitle", wintypes.LPWSTR), ("nMaxFileTitle", wintypes.DWORD), ("lpstrInitialDir", wintypes.LPCWSTR),
            ("lpstrTitle", wintypes.LPCWSTR), ("Flags", wintypes.DWORD), ("nFileOffset", wintypes.WORD),
            ("nFileExtension", wintypes.WORD), ("lpstrDefExt", wintypes.LPCWSTR), ("lCustData", wintypes.LPARAM),
            ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wintypes.LPCWSTR), ("pvReserved", ctypes.c_void_p),
            ("dwReserved", wintypes.DWORD), ("FlagsEx", wintypes.DWORD),
        ]

    filter_text = "".join(f"{label}\0{patterns.replace(' ', ';')}\0" for label, patterns in filetypes) + "\0"
    buffer = ctypes.create_unicode_buffer(FOLDER_PLACEHOLDER, 32768)
    ofn = OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
    ofn.hwndOwner = parent.winfo_toplevel().winfo_id() and ctypes.windll.user32.GetParent(parent.winfo_toplevel().winfo_id())
    ofn.lpstrFilter = filter_text
    ofn.nFilterIndex = 1
    ofn.lpstrFile = ctypes.cast(buffer, wintypes.LPWSTR)
    ofn.nMaxFile = len(buffer)
    ofn.lpstrInitialDir = str(initial_dir)
    ofn.lpstrTitle = "Choose an IQ recording, or press Open to convert the whole folder"
    # OFN_EXPLORER | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_NOVALIDATE | OFN_DONTADDTORECENT
    ofn.Flags = 0x00080000 | 0x00000800 | 0x00000008 | 0x00000100 | 0x02000000
    if not ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
        return ""
    return buffer.value


def unique_output_names(wav_paths):
    """PNG names for a batch; equal stems from different folders get (2), (3), ..."""
    names = []
    seen = {}
    for path in wav_paths:
        stem = Path(path).stem
        count = seen.get(stem.casefold(), 0) + 1
        seen[stem.casefold()] = count
        names.append(f"{stem}.png" if count == 1 else f"{stem} ({count}).png")
    return names


def settings_path() -> Path:
    override = os.environ.get("IQ_GUI_SETTINGS")
    if override:
        return Path(override)
    return APP_DIR / SETTINGS_NAME


def set_app_user_model_id(app_id: str = "Sensorz.IQSpectrogramConverter") -> None:
    """Give this process a unique AppUserModelID so Windows taskbar can use our icon."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass


def enable_dpi_awareness():
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def format_duration(seconds):
    seconds = max(0, int(round(seconds)))
    minutes, secs = divmod(seconds, 60)
    if minutes >= 60:
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_size(n_bytes):
    n_bytes = float(n_bytes)
    if n_bytes >= 1024 ** 3:
        return f"{n_bytes / (1024 ** 3):.2f} GB"
    if n_bytes >= 1024 ** 2:
        return f"{n_bytes / (1024 ** 2):.1f} MB"
    if n_bytes >= 1024:
        return f"{n_bytes / 1024:.0f} KB"
    return f"{int(n_bytes)} B"


def format_rate(fs):
    if fs >= 1e6:
        return f"{fs / 1e6:g} MS/s"
    if fs >= 1e3:
        return f"{fs / 1e3:g} kS/s"
    return f"{fs:g} S/s"


def iq_targets(paths):
    """The recordings to convert for chosen or dropped files, in order and without repeats
    (an .xdat and its .xhdr dropped together are one recording)."""
    out = []
    seen = set()
    for path in paths:
        target = iq_formats.iq_file_for(path) if Path(path).is_file() else None
        if target is not None and str(target).casefold() not in seen:
            seen.add(str(target).casefold())
            out.append(Path(target))
    return out


def user_error_text(exc):
    msg = str(exc).strip() or exc.__class__.__name__
    low = msg.lower()
    if isinstance(exc, MemoryError) or "unable to allocate" in low or "out of memory" in low:
        return (
            "This file is too large to convert with the current settings.\n\n"
            "Try a higher RBW (for example 30 or 50 kHz), close other apps to free RAM, and try again."
        )
    if isinstance(exc, PermissionError) or "being used by another" in low:
        if "cannot write" in low or "close the png" in low:
            return msg
        return "Cannot save the PNG. Close it if it is open in another app, then try again."
    if "need stereo" in low:
        return "Need stereo IQ (I left, Q right)."
    return msg


class IQConverterGUI(_TkBase):
    def __init__(self):
        super().__init__()
        if os.environ.get("SENSORZ_TEST_OFFSCREEN"):
            # Packaged-update tests on a PC in use: never map the window.
            self.withdraw()
        self.title(APP_NAME)
        self.resizable(True, True)
        # Test hook: IQ_GUI_TK_SCALING=2.0 simulates a 150 % display (points per pixel * 1.5).
        forced_scaling = os.environ.get("IQ_GUI_TK_SCALING")
        if forced_scaling:
            try:
                self.tk.call("tk", "scaling", float(forced_scaling))
            except (tk.TclError, ValueError):
                pass

        self.input_var = tk.StringVar()
        self.output_var = tk.StringVar(value=str(DEFAULT_OUTPUT))
        self.rbw_var = tk.StringVar(value="15000")
        self.cmap_var = tk.StringVar(value="jet")
        self.freq_smooth_var = tk.BooleanVar(value=False)
        self.db_auto_var = tk.BooleanVar(value=True)
        self.db_vmin_var = tk.StringVar(value="")
        self.db_vmax_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value=STATUS_READY)
        self.time_var = tk.StringVar(value="")
        self.progress_var = tk.DoubleVar(value=0.0)
        self.file_info_var = tk.StringVar(value="")
        self.open_when_done_var = tk.BooleanVar(value=True)
        self.range_markers_var = tk.BooleanVar(value=True)
        self.recorder_history_var = tk.StringVar(value="")
        self.raw_rate_var = tk.StringVar(value="")
        self.raw_rate_unit_var = tk.StringVar(value="MHz")
        self.raw_type_var = tk.StringVar(value=RAW_TYPE_AUTO)
        self.raw_centre_var = tk.StringVar(value="")
        self.recursive_var = tk.BooleanVar(value=False)
        self.skip_existing_var = tk.BooleanVar(value=False)
        self._job_raw_params = None
        self._job_skipped = 0

        self._logo_photo = None
        self._window_icon_photo = None
        self._win_hicon = None
        self._preview_photo = None
        self._last_png_path = None
        self._converting = False
        self._closing = False
        self._cancel_event = threading.Event()
        self._cancel_requested = False
        self._ui_queue = queue.Queue()
        self._pump_job = None
        self._engine_ready = False
        self._engine_error = None
        self._inspect_token = 0
        self._progress_fraction = 0.0
        self._progress_stage = ""
        self._convert_started_at = 0.0
        self._estimated_total_s = 0.0
        self._timer_job = None
        self._last_display_fraction = 0.0
        self._job_id = 0
        self._open_when_done = True
        self._job_cmap = "jet"
        self._job_freq_smooth = False
        self._job_db_auto = True
        self._job_db_vmin = None
        self._job_db_vmax = None
        self._job_range_markers = True
        self._job_recorder_history = None
        self._last_input_dir = str(DEFAULT_INPUT_DIR if DEFAULT_INPUT_DIR.is_dir() else APP_DIR)
        self._busy_widgets = []
        self._preset_buttons = []
        self._cards = []
        self._tooltips = []
        self._status_kind = "idle"
        self._style = ttk.Style(self)
        self._updater = app_update.Updater(app_update.CONVERTER, __version__)
        self._update_staged = self._updater.staged() if self._updater.supported else None
        self._update_checking = False
        self._update_applying = False
        self._update_status = self._update_ready_text(self._update_staged.version) if self._update_staged else ""
        self._update_announced = ""
        self._update_cancel = threading.Event()
        self._update_job = None
        self._update_test_action = os.environ.get("SENSORZ_UPDATE_TEST_ACTION", "").strip().lower()

        self._load_settings()
        set_current_mode(getattr(self, "_ui_theme", LIGHT_MODE))
        self._set_window_icon()
        # Re-apply after the window is mapped — Windows often locks taskbar icon then.
        self.after_idle(self._set_window_icon)
        self.bind("<Map>", self._on_window_mapped)
        self._configure_styles()
        self._build_ui()
        self.apply_theme(current_mode())
        self.rbw_var.trace_add("write", lambda *_: self._on_rbw_changed())
        self.input_var.trace_add("write", lambda *_: self._on_input_changed())
        self.bind("<Return>", self._on_return_key)
        self.bind("<Escape>", self._on_escape_key)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._enable_drag_drop()
        self._fit_to_screen()
        self._set_status(STATUS_LOADING, "busy")
        self._pump_ui_queue()
        # Heavy imports (numpy, soundfile, scipy, matplotlib) load after the first paint.
        # Tracked so a window closed within 30 ms does not fire it on a dead Tk.
        self._preload_job = self.after(30, self._start_engine_preload)
        self._on_input_changed()

    def _fit_to_screen(self):
        """Open at the Recorder's proportions; never smaller than the controls need."""
        self.update_idletasks()
        req_w = int(self.winfo_reqwidth())
        req_h = int(self.winfo_reqheight())
        self._min_height = max(px(self, 480), req_h)
        fit_window_to_screen(
            self,
            max(px(self, 840), req_w),
            max(px(self, 700), req_h + px(self, 170)),
            min_width=max(px(self, 640), req_w),
            min_height=self._min_height,
        )

    # ----- engine (iq_data) -------------------------------------------------
    def _start_engine_preload(self):
        self._preload_job = None
        if self._closing or not self._alive() or self._engine_ready:
            return
        threading.Thread(target=self._engine_preload_worker, daemon=True).start()

    def _engine_preload_worker(self):
        try:
            engine().preload_engine()
        except Exception as exc:  # pragma: no cover - import problems are fatal anyway
            self._safe_after(self._on_engine_failed, f"{exc.__class__.__name__}: {exc}")
            return
        self._safe_after(self._on_engine_ready)

    def _on_engine_ready(self):
        self._engine_ready = True
        if not self._converting and self._status_kind == "busy":
            self._set_status(STATUS_READY, "idle")
        self._on_input_changed()

    def _on_engine_failed(self, text):
        self._engine_error = text
        self._set_status("Engine failed to load", "bad")
        self._append_log(f"ERROR: the conversion engine could not be loaded: {text}")

    def theme_mode(self):
        return current_mode()

    def _configure_styles(self):
        apply_ttk_styles(self._style, current_palette())
        apply_option_db(self, current_palette())

    def apply_theme(self, mode=None):
        mode = set_current_mode(mode if mode is not None else current_mode())
        self._ui_theme = mode
        p = current_palette()
        try:
            self.configure(bg=p.bg)
        except tk.TclError:
            return
        apply_ttk_styles(self._style, p)
        apply_option_db(self, p)
        self._recolor_tk(p)
        if hasattr(self, "theme_btn"):
            # Slide only for a user's click / key press; startup and restores snap.
            self.theme_btn.set_state(mode, p, animate=getattr(self, "_theme_user_toggle", False))
            self.theme_btn.configure(takefocus=1)
            self._set_widget_tooltip(self.theme_btn, theme_toggle_tooltip(mode))
        if hasattr(self, "settings_btn"):
            self.settings_btn.set_palette(p)
        if hasattr(self, "convert_button"):
            self.convert_button.apply_palette(p)
        if hasattr(self, "cmap_combo"):
            color_combobox_popdown(self.cmap_combo, p)
        self._sync_preset_highlight()
        if hasattr(self, "drop_zone"):
            self.drop_zone.set_palette()
        apply_windows_titlebar(self, dark=(mode == DARK_MODE))

    def _toggle_theme(self):
        next_mode = DARK_MODE if current_mode() != DARK_MODE else LIGHT_MODE
        self._theme_user_toggle = True
        try:
            self.apply_theme(next_mode)
        finally:
            self._theme_user_toggle = False
        self._save_settings()

    def _recolor_tk(self, p):
        if getattr(self, "_header", None) is not None:
            try:
                self._header.configure(bg=p.surface)
            except tk.TclError:
                pass
        for frame in (getattr(self, "_header_left", None), getattr(self, "_header_right", None)):
            if frame is not None:
                try:
                    frame.configure(bg=p.surface)
                except tk.TclError:
                    pass
        if getattr(self, "_logo_label", None) is not None:
            try:
                self._logo_label.configure(bg=p.surface)
            except tk.TclError:
                pass
        if getattr(self, "_title_label", None) is not None:
            try:
                self._title_label.configure(bg=p.surface, fg=p.text)
            except tk.TclError:
                pass
        if getattr(self, "_version_label", None) is not None:
            try:
                self._version_label.configure(bg=p.surface, fg=p.muted)
            except tk.TclError:
                pass
        for rule in (getattr(self, "_header_rule", None), getattr(self, "_statusbar_rule", None)):
            if rule is not None:
                try:
                    rule.configure(bg=p.border)
                except tk.TclError:
                    pass
        if getattr(self, "_statusbar", None) is not None:
            try:
                self._statusbar.configure(bg=p.surface)
            except tk.TclError:
                pass
        if getattr(self, "_settings_win", None) is not None:
            try:
                self._settings_win.configure(bg=p.bg)
                if self._settings_win.winfo_viewable():
                    apply_windows_titlebar(self._settings_win, dark=(current_mode() == DARK_MODE))
            except tk.TclError:
                pass
        for card in self._cards:
            try:
                card.configure(bg=p.surface, highlightbackground=p.border, highlightcolor=p.border)
            except tk.TclError:
                pass
        if getattr(self, "log", None) is not None:
            try:
                self.log.configure(
                    bg=p.log_bg,
                    fg=p.log_text,
                    insertbackground=p.log_text,
                    highlightbackground=p.border,
                    highlightcolor=p.focus,
                    selectbackground=p.accent,
                    selectforeground="#FFFFFF",
                )
            except tk.TclError:
                pass
        if getattr(self, "preview_wrap", None) is not None:
            try:
                self.preview_wrap.configure(bg=p.surface)
            except tk.TclError:
                pass
        if getattr(self, "preview_label", None) is not None:
            try:
                self.preview_label.configure(
                    bg=p.bg,
                    fg=p.muted,
                    highlightbackground=p.border,
                )
            except tk.TclError:
                pass

    def _set_widget_tooltip(self, widget, text):
        existing = getattr(widget, "_iq_tooltip", None)
        if existing is not None:
            existing.text = text
            return
        tip = Tooltip(widget, text)
        widget._iq_tooltip = tip  # type: ignore[attr-defined]
        self._tooltips.append(tip)

    def _make_card(self, parent):
        p = current_palette()
        card = tk.Frame(
            parent,
            bg=p.surface,
            highlightthickness=1,
            highlightbackground=p.border,
            highlightcolor=p.border,
            bd=0,
        )
        self._cards.append(card)
        return card

    def _on_window_mapped(self, event):
        if event.widget is self:
            self._set_window_icon()

    def _apply_windows_hwnd_icon(self):
        """Same ICO as the IQ Recorder: set the Win32 window icon, not pythonw.exe."""
        if sys.platform != "win32" or not ICON_ICO_PATH.is_file():
            return
        try:
            import ctypes
            from ctypes import wintypes

            hwnd = int(self.winfo_id())
            if not hwnd:
                return
            user32 = ctypes.windll.user32
            GA_ROOT = 2
            WM_SETICON = 0x0080
            ICON_SMALL = 0
            ICON_BIG = 1
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            LR_DEFAULTSIZE = 0x0040
            root = user32.GetAncestor(wintypes.HWND(hwnd), GA_ROOT) or user32.GetParent(
                wintypes.HWND(hwnd)
            )
            if not root:
                root = hwnd
            user32.LoadImageW.argtypes = [
                wintypes.HINSTANCE,
                wintypes.LPCWSTR,
                wintypes.UINT,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            user32.LoadImageW.restype = wintypes.HANDLE
            hicon = user32.LoadImageW(
                None,
                str(ICON_ICO_PATH.resolve()),
                IMAGE_ICON,
                0,
                0,
                LR_LOADFROMFILE | LR_DEFAULTSIZE,
            )
            if not hicon:
                return
            self._win_hicon = hicon
            user32.SendMessageW(wintypes.HWND(root), WM_SETICON, ICON_SMALL, hicon)
            user32.SendMessageW(wintypes.HWND(root), WM_SETICON, ICON_BIG, hicon)
        except Exception:
            pass

    def _set_window_icon(self):
        """Set taskbar/window icon (Windows prefers .ico via iconbitmap + WM_SETICON)."""
        if not self._alive():
            return
        try:
            if ICON_ICO_PATH.is_file():
                self.iconbitmap(default=str(ICON_ICO_PATH))
                self.iconbitmap(str(ICON_ICO_PATH))
        except Exception:
            pass
        try:
            if Image is not None and ImageTk is not None and ICON_PNG_PATH.is_file():
                img = Image.open(ICON_PNG_PATH)
                if img.mode not in ("RGB", "RGBA"):
                    img = img.convert("RGBA")
                # Multiple sizes help Windows pick a crisp taskbar glyph
                photos = []
                for side in (16, 32, 48, 64):
                    resized = img.resize((side, side), Image.Resampling.LANCZOS)
                    photos.append(ImageTk.PhotoImage(resized, master=self))
                if photos:
                    self._window_icon_photo = photos  # keep refs alive
                    self.iconphoto(True, *photos)
            elif ICON_PNG_PATH.is_file():
                self._window_icon_photo = tk.PhotoImage(master=self, file=str(ICON_PNG_PATH))
                self.iconphoto(True, self._window_icon_photo)
        except Exception:
            pass
        self._apply_windows_hwnd_icon()

    def _load_logo(self, max_height=32):
        """Load Sensorz icon mark for the header (top-left brand)."""
        if not ICON_PNG_PATH.is_file():
            return None
        try:
            if Image is not None and ImageTk is not None:
                img = Image.open(ICON_PNG_PATH)
                if img.mode not in ("RGB", "RGBA"):
                    img = img.convert("RGBA")
                ratio = max_height / img.height
                size = (max(1, int(img.width * ratio)), max_height)
                img = img.resize(size, Image.Resampling.LANCZOS)
                self._logo_photo = ImageTk.PhotoImage(img, master=self)
                return self._logo_photo
            self._logo_photo = tk.PhotoImage(master=self, file=str(ICON_PNG_PATH))
            while self._logo_photo.height() > max_height * 2:
                self._logo_photo = self._logo_photo.subsample(2, 2)
            return self._logo_photo
        except Exception:
            return None

    def _settings_path(self):
        return settings_path()

    def _load_settings(self):
        self._ui_theme = LIGHT_MODE
        try:
            data = json.loads(self._settings_path().read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return
        if not isinstance(data, dict):
            return
        out = data.get("output_dir")
        if isinstance(out, str) and out.strip():
            self.output_var.set(remap_legacy_library_path(out.strip()))
        rbw = data.get("rbw")
        if rbw is not None:
            try:
                if float(rbw) > 0:
                    self.rbw_var.set(str(rbw).strip())
            except (TypeError, ValueError):
                pass
        indir = data.get("input_dir")
        if isinstance(indir, str) and indir.strip():
            mapped = remap_legacy_library_path(indir.strip())
            if Path(mapped).is_dir():
                self._last_input_dir = mapped
            elif DEFAULT_INPUT_DIR.is_dir():
                self._last_input_dir = str(DEFAULT_INPUT_DIR)
        open_done = data.get("open_when_done")
        if isinstance(open_done, bool):
            self.open_when_done_var.set(open_done)
        cmap = data.get("cmap")
        if isinstance(cmap, str) and cmap.strip().lower() in ("jet", "turbo", "viridis", "gray"):
            self.cmap_var.set(cmap.strip().lower())
        freq_smooth = data.get("freq_smooth")
        if isinstance(freq_smooth, bool):
            self.freq_smooth_var.set(freq_smooth)
        db_auto = data.get("db_auto")
        if isinstance(db_auto, bool):
            self.db_auto_var.set(db_auto)
        db_vmin = data.get("db_vmin")
        if isinstance(db_vmin, str):
            self.db_vmin_var.set(db_vmin)
        elif isinstance(db_vmin, (int, float)):
            self.db_vmin_var.set(str(db_vmin))
        db_vmax = data.get("db_vmax")
        if isinstance(db_vmax, str):
            self.db_vmax_var.set(db_vmax)
        elif isinstance(db_vmax, (int, float)):
            self.db_vmax_var.set(str(db_vmax))
        range_markers = data.get("range_markers")
        if isinstance(range_markers, bool):
            self.range_markers_var.set(range_markers)
        history = data.get("recorder_history")
        if isinstance(history, str):
            self.recorder_history_var.set(history.strip())
        theme = data.get("ui_theme")
        if isinstance(theme, str):
            self._ui_theme = normalize_theme(theme)
        for key, var in (("raw_rate", self.raw_rate_var), ("raw_centre_mhz", self.raw_centre_var)):
            value = data.get(key)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                var.set(str(value).strip())
        unit = data.get("raw_rate_unit")
        if unit in ("Hz", "MHz"):
            self.raw_rate_unit_var.set(unit)
        raw_type = data.get("raw_type")
        if raw_type in iq_formats.RAW_TYPE_CHOICES:
            self.raw_type_var.set(raw_type)
        for key, var in (("recursive", self.recursive_var), ("skip_existing", self.skip_existing_var)):
            if isinstance(data.get(key), bool):
                var.set(data[key])
        remapped = False
        if isinstance(out, str) and out.strip() and self.output_var.get().strip() != out.strip():
            remapped = True
        if isinstance(indir, str) and indir.strip() and self._last_input_dir != indir.strip():
            remapped = True
        if remapped:
            self._save_settings()

    def _save_settings(self):
        payload = {
            "input_dir": self._last_input_dir,
            "output_dir": self.output_var.get().strip(),
            "rbw": self.rbw_var.get().strip(),
            "open_when_done": bool(self.open_when_done_var.get()),
            "cmap": self.cmap_var.get().strip().lower(),
            "freq_smooth": bool(self.freq_smooth_var.get()),
            "db_auto": bool(self.db_auto_var.get()),
            "db_vmin": self.db_vmin_var.get().strip(),
            "db_vmax": self.db_vmax_var.get().strip(),
            "range_markers": bool(self.range_markers_var.get()),
            "recorder_history": self.recorder_history_var.get().strip(),
            "ui_theme": normalize_theme(getattr(self, "_ui_theme", current_mode())),
            "raw_rate": self.raw_rate_var.get().strip(),
            "raw_rate_unit": self.raw_rate_unit_var.get(),
            "raw_type": self.raw_type_var.get() if self.raw_type_var.get() in iq_formats.RAW_TYPE_CHOICES else "",
            "raw_centre_mhz": self.raw_centre_var.get().strip(),
            "recursive": bool(self.recursive_var.get()),
            "skip_existing": bool(self.skip_existing_var.get()),
        }
        try:
            path = self._settings_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            # Write beside the target and swap it in, so a crash mid-write never
            # leaves an empty settings file.
            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            try:
                tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
                os.replace(tmp, path)
            finally:
                if tmp.exists():
                    tmp.unlink()
        except OSError:
            pass

    def _build_ui(self):
        p = current_palette()

        s = px  # shorthand: s(self, 20) -> 20 CSS px scaled to this screen

        # Header bar: Recorder `headerBar` (surface, 1px bottom border, 20/10/16/10 margins).
        self._header = tk.Frame(self, bg=p.surface, bd=0, highlightthickness=0)
        self._header.pack(fill="x")
        self._header_left = tk.Frame(self._header, bg=p.surface)
        self._header_left.pack(side="left", padx=(s(self, 20), s(self, 12)), pady=s(self, 10))
        self._header_right = tk.Frame(self._header, bg=p.surface)
        self._header_right.pack(side="right", padx=(s(self, 8), s(self, 16)), pady=s(self, 10))

        logo = self._load_logo(max_height=s(self, 32))
        if logo is not None:
            self._logo_label = tk.Label(
                self._header_left, image=logo, bg=p.surface, bd=0, highlightthickness=0
            )
            self._logo_label.pack(side="left", padx=(0, s(self, 12)))
        else:
            self._logo_label = None

        self._title_label = tk.Label(
            self._header_left,
            text=APP_NAME,
            bg=p.surface,
            fg=p.text,
            font=(FONT_UI, PT_HEADER, "bold"),
            anchor="w",
        )
        self._title_label.pack(side="left")

        # Right to left: Settings gear (far right), Light/Dark switch, version (secondary).
        # Created switch-first so Tab visits them left to right.
        self.theme_btn = ThemeSwitch(self._header_right, command=self._toggle_theme)
        self.settings_btn = IconButton(self._header_right, command=self._open_settings, kind="gear")
        self.settings_btn.pack(side="right")
        self.theme_btn.pack(side="right", padx=(0, s(self, 10)))
        # Shown only while a downloaded update waits.
        self.update_restart_btn = ttk.Button(
            self._header_right, text="Restart and update", style="Secondary.TButton", command=self._update_restart
        )
        self._version_label = tk.Label(
            self._header_right,
            text=f"v{__version__}",
            bg=p.surface,
            fg=p.muted,
            font=(FONT_UI, PT_SMALL),
        )
        self._version_label.pack(side="right", padx=(0, s(self, 14)))

        self._header_rule = tk.Frame(self, bg=p.border, height=1, bd=0, highlightthickness=0)
        self._header_rule.pack(fill="x")

        # Status bar: Recorder QStatusBar (surface, 1px top border, muted bold 12px, size grip).
        self._statusbar_rule = tk.Frame(self, bg=p.border, height=1, bd=0, highlightthickness=0)
        self._statusbar_rule.pack(side="bottom", fill="x")
        self._statusbar = tk.Frame(self, bg=p.surface, bd=0, highlightthickness=0)
        self._statusbar.pack(side="bottom", fill="x")
        self.status_label = ttk.Label(
            self._statusbar, textvariable=self.status_var, style="StatusBar.TLabel"
        )
        self.status_label.pack(side="left", padx=(s(self, 16), s(self, 8)), pady=s(self, 5))
        try:
            ttk.Sizegrip(self._statusbar, style="App.TSizegrip").pack(side="right", anchor="se")
        except tk.TclError:
            pass

        body = ttk.Frame(self, style="App.TFrame", padding=(s(self, 16), s(self, 12), s(self, 16), s(self, 12)))
        body.pack(fill="both", expand=True)

        # Files card: Recorder `card` (surface, 1px border, 16/12 padding, 8px spacing).
        files_card = self._make_card(body)
        files_card.pack(fill="x", pady=(0, s(self, 8)))
        files = ttk.Frame(files_card, style="Surface.TFrame", padding=(s(self, 16), s(self, 12)))
        files.pack(fill="x")
        files.columnconfigure(0, weight=1)

        ttk.Label(files, text="Conversion", style="SectionTitle.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        # Drop zone: icon, prompt, formats and a visible Browse; after a choice it shows the
        # (shortened) path and a one-line summary. Full path in the hover tooltip.
        self.drop_zone = DropZone(
            files,
            self.choose_input,
            self._on_drop,
            palette_getter=current_palette,
            dnd_files=DND_FILES if _HAS_DND else None,
            root=self if _HAS_DND else None,
        )
        self.drop_zone.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(s(self, 10), s(self, 12)))
        self.browse_input_btn = self.drop_zone.browse_button
        self.file_info_label = InfoShim(self._sync_drop_zone)
        self.file_info_var.trace_add("write", lambda *_: self._sync_drop_zone())
        self.input_var.trace_add("write", lambda *_: self._sync_drop_zone())
        self._sync_drop_zone()

        ttk.Label(files, text="Output folder", style="Field.TLabel").grid(
            row=5, column=0, sticky="w", pady=(0, s(self, 4))
        )
        self.output_entry = ttk.Entry(files, textvariable=self.output_var, style="App.TEntry")
        self.output_entry.grid(row=6, column=0, sticky="ew")
        self.browse_output_btn = ttk.Button(
            files, text="Browse", style="Browse.TButton", width=9, command=self.choose_output
        )
        self.browse_output_btn.grid(row=6, column=1, sticky="e", padx=(s(self, 10), 0))

        rbw_row = ttk.Frame(files, style="Surface.TFrame")
        rbw_row.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(s(self, 12), 0))
        rbw_label = ttk.Label(rbw_row, text="RBW", style="Field.TLabel")
        rbw_label.pack(side="left")
        # One segmented control for the presets; the custom entry below stays in sync with it.
        self.rbw_segments = SegmentedControl(
            rbw_row, RBW_PRESETS, self.rbw_var, palette_getter=current_palette
        )
        self.rbw_segments.pack(side="left", padx=(s(self, 12), s(self, 16)))
        custom_label = ttk.Label(rbw_row, text="Custom", style="Muted.TLabel")
        custom_label.pack(side="left")
        self.rbw_entry = ttk.Entry(rbw_row, textvariable=self.rbw_var, width=9, style="App.TEntry")
        self.rbw_entry.pack(side="left", padx=(s(self, 8), s(self, 6)))
        ttk.Label(rbw_row, text="Hz", style="Muted.TLabel").pack(side="left")
        self._preset_buttons = [self.rbw_segments]

        # Display and Updates live in the Settings window (header button); built once, shown on demand.
        self._build_settings_window()
        self._display_body = ttk.Frame(self._settings_display, style="Surface.TFrame")
        self._display_body.pack(fill="x")

        display_row = ttk.Frame(self._display_body, style="Surface.TFrame")
        display_row.pack(fill="x", pady=(10, 0))

        cmap_label = ttk.Label(display_row, text="Colormap", style="Field.TLabel")
        cmap_label.pack(side="left")
        self.cmap_combo = ttk.Combobox(
            display_row,
            textvariable=self.cmap_var,
            values=("jet", "turbo", "viridis", "gray"),
            state="readonly",
            width=10,
            style="App.TCombobox",
        )
        self.cmap_combo.pack(side="left", padx=(8, 16))
        self.cmap_combo.bind("<<ComboboxSelected>>", lambda *_: self._save_settings())
        hook_combobox_popdown(self.cmap_combo, current_palette)

        self.freq_smooth_check = ttk.Checkbutton(
            display_row,
            text="Frequency smooth",
            variable=self.freq_smooth_var,
            style="Surface.TCheckbutton",
            command=self._save_settings,
        )
        self.freq_smooth_check.pack(side="left", padx=(0, 16))

        self.db_auto_check = ttk.Checkbutton(
            display_row,
            text="Auto dB",
            variable=self.db_auto_var,
            style="Surface.TCheckbutton",
            command=self._on_db_auto_changed,
        )
        self.db_auto_check.pack(side="left")

        db_row = ttk.Frame(self._display_body, style="Surface.TFrame")
        db_row.pack(fill="x", pady=(10, 0))
        db_min_label = ttk.Label(db_row, text="dB min", style="Field.TLabel")
        db_min_label.pack(side="left")
        self.db_vmin_entry = ttk.Entry(db_row, textvariable=self.db_vmin_var, width=8, style="App.TEntry")
        self.db_vmin_entry.pack(side="left", padx=(8, 14))
        db_max_label = ttk.Label(db_row, text="dB max", style="Field.TLabel")
        db_max_label.pack(side="left")
        self.db_vmax_entry = ttk.Entry(db_row, textvariable=self.db_vmax_var, width=8, style="App.TEntry")
        self.db_vmax_entry.pack(side="left", padx=(8, 14))

        extra_row = ttk.Frame(self._display_body, style="Surface.TFrame")
        extra_row.pack(fill="x", pady=(10, 0))
        self.open_check = ttk.Checkbutton(
            extra_row,
            text="Open when done",
            variable=self.open_when_done_var,
            style="Surface.TCheckbutton",
            command=self._save_settings,
        )
        self.open_check.pack(side="left")

        self.range_markers_check = ttk.Checkbutton(
            extra_row,
            text="Mark frequency ranges",
            variable=self.range_markers_var,
            style="Surface.TCheckbutton",
            command=self._on_range_options_changed,
        )
        self.range_markers_check.pack(side="left", padx=(16, 0))

        history_row = ttk.Frame(self._display_body, style="Surface.TFrame")
        history_row.pack(fill="x", pady=(10, 0))
        history_label = ttk.Label(history_row, text="Recorder history (optional)", style="Field.TLabel")
        history_label.pack(side="left")
        self.history_entry = ttk.Entry(history_row, textvariable=self.recorder_history_var, style="App.TEntry")
        self.history_entry.pack(side="left", fill="x", expand=True, padx=(8, 8))
        self.history_entry.bind("<FocusOut>", lambda *_: self._on_range_options_changed())
        self.history_entry.bind("<Return>", lambda *_: self._on_range_options_changed())
        self.browse_history_btn = ttk.Button(
            history_row, text="Browse", style="Secondary.TButton", command=self.choose_recorder_history
        )
        self.browse_history_btn.pack(side="left")

        self._build_updates_card(self._settings_updates)

        actions = ttk.Frame(body, style="App.TFrame")
        actions.pack(fill="x", pady=(s(self, 4), s(self, 8)))

        self.convert_button = PrimaryButton(actions, text="Convert", command=self.start_conversion)
        self.convert_button.pack(side="left")

        self.cancel_button = ttk.Button(
            actions,
            text="Cancel",
            style="Secondary.TButton",
            command=self.cancel_conversion,
            state="disabled",
        )
        self.cancel_button.pack(side="left", padx=(s(self, 10), 0))

        self.open_folder_btn = ttk.Button(
            actions,
            text="Open output folder",
            style="Ghost.TButton",
            command=self.open_output_folder,
        )
        self.open_folder_btn.pack(side="right")

        self.open_last_btn = ttk.Button(
            actions,
            text="Open image",
            style="Ghost.TButton",
            command=self.open_last_image,
            state="disabled",
        )
        self.open_last_btn.pack(side="right", padx=(0, s(self, 10)))

        progress_header = ttk.Frame(body, style="App.TFrame")
        progress_header.pack(fill="x", pady=(s(self, 2), s(self, 4)))
        ttk.Label(progress_header, textvariable=self.time_var, style="Time.TLabel").pack(
            side="left", anchor="w"
        )

        self.progress = ttk.Progressbar(
            body,
            mode="determinate",
            maximum=100,
            variable=self.progress_var,
            style="App.Horizontal.TProgressbar",
        )
        self.progress.pack(fill="x", pady=(0, s(self, 8)))

        log_frame = ttk.LabelFrame(body, text="  Activity  ", style="Log.TLabelframe", padding=s(self, 8))
        log_frame.pack(fill="both", expand=True)
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)

        log_wrap = ttk.Frame(log_frame, style="Surface.TFrame")
        log_wrap.grid(row=0, column=0, sticky="nsew")
        log_wrap.columnconfigure(0, weight=1)
        log_wrap.rowconfigure(0, weight=1)

        # Recorder QPlainTextEdit#log: log_bg, Consolas 12px, 8px padding.
        # height=2 keeps the window's minimum size small; pack(expand) gives the
        # log all remaining space at normal sizes.
        self.log = tk.Text(
            log_wrap,
            height=2,
            wrap="word",
            bg=p.log_bg,
            fg=p.log_text,
            insertbackground=p.log_text,
            relief="flat",
            font=(FONT_LOG, PT_SMALL),
            padx=s(self, 8),
            pady=s(self, 6),
            state="disabled",
            highlightthickness=1,
            highlightbackground=p.border,
            highlightcolor=p.focus,
        )
        self.log.grid(row=0, column=0, sticky="nsew")
        make_text_copyable(self.log)

        scroll = ttk.Scrollbar(log_wrap, command=self.log.yview, style="App.Vertical.TScrollbar")
        scroll.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=scroll.set)

        self._preview_size = (s(self, 188), s(self, 100))
        self.preview_wrap = tk.Frame(log_frame, bg=p.surface, width=self._preview_size[0] + s(self, 12))
        self.preview_wrap.grid(row=0, column=1, sticky="ns", padx=(s(self, 8), 0))
        self.preview_wrap.grid_propagate(False)
        ttk.Label(self.preview_wrap, text="Last image", style="Hint.TLabel").pack(anchor="w")
        self.preview_label = tk.Label(
            self.preview_wrap,
            text="No preview yet",
            bg=p.bg,
            fg=p.muted,
            font=(FONT_UI, PT_SMALL),
            width=24,
            height=2,
            bd=0,
            highlightthickness=1,
            highlightbackground=p.border,
        )
        self.preview_label.pack(fill="both", expand=True, pady=(s(self, 6), 0))

        self._busy_widgets = [
            self.convert_button,
            self.browse_input_btn,
            self.browse_output_btn,
            self.open_check,
            self.cmap_combo,
            self.freq_smooth_check,
            self.db_auto_check,
            self.range_markers_check,
            self.browse_history_btn,
            *self._preset_buttons,
        ]
        self._set_widget_tooltip(self.cancel_button, "Stop the current conversion. No PNG is written for it.")

        self._set_widget_tooltip(rbw_label, RBW_TOOLTIP)
        self._set_widget_tooltip(self.rbw_entry, RBW_TOOLTIP)
        self._set_widget_tooltip(self.rbw_segments, RBW_TOOLTIP)
        self._set_widget_tooltip(custom_label, "Type any RBW in Hz; a matching preset lights up.")
        self._set_widget_tooltip(cmap_label, "Color mapping for the spectrogram.")
        self._set_widget_tooltip(self.cmap_combo, "Color mapping for the spectrogram.")
        self._set_widget_tooltip(
            self.freq_smooth_check, "Smooths neighbouring frequency bins for a cleaner look."
        )
        self._set_widget_tooltip(
            self.db_auto_check, "Fit the colour scale to this recording automatically."
        )
        self._set_widget_tooltip(db_min_label, "Lower end of the colour scale, in dB.")
        self._set_widget_tooltip(db_max_label, "Upper end of the colour scale, in dB.")
        self._set_widget_tooltip(self.db_vmin_entry, "Lower end of the colour scale, in dB.")
        self._set_widget_tooltip(self.db_vmax_entry, "Upper end of the colour scale, in dB.")
        self._set_widget_tooltip(
            self.open_check, "Open the PNG in the default viewer when conversion finishes."
        )
        self._set_widget_tooltip(self.range_markers_check, RANGE_MARKERS_TOOLTIP)
        for widget in (history_label, self.history_entry, self.browse_history_btn):
            self._set_widget_tooltip(widget, RECORDER_HISTORY_TOOLTIP)
        self._set_widget_tooltip(self.settings_btn, "Display options (colormap, dB scale, range markers) and updates.")
        self._set_widget_tooltip(self.browse_input_btn, "Choose one recording, or a folder to convert every recording in it.")
        self._set_widget_tooltip(self.theme_btn, theme_toggle_tooltip())

        ready = (
            f"Ready. Choose an IQ recording ({iq_formats.FORMATS_TEXT}; a WAVE is stereo, I left and Q right) "
            "or a folder of recordings. Enter converts."
        )
        if _HAS_DND:
            ready += " You can also drop a recording or a folder onto this window."
        self._append_log(ready)
        self._apply_db_entry_state()
        self._sync_preset_highlight()

    # ----- status bar -------------------------------------------------------
    def _set_status(self, text, kind="idle"):
        """kind: idle | busy | ok | bad (Recorder status colours)."""
        self._status_kind = kind
        self.status_var.set(text)
        style = {
            "busy": "StatusBarBusy.TLabel",
            "ok": "StatusBarOk.TLabel",
            "bad": "StatusBarBad.TLabel",
        }.get(kind, "StatusBar.TLabel")
        label = getattr(self, "status_label", None)
        if label is not None:
            try:
                label.configure(style=style)
            except tk.TclError:
                pass

    # ----- dialogs (themed, modal) -----------------------------------------
    def _info(self, title, message):
        show_info(self, title, message)

    def _warn(self, title, message):
        show_warning(self, title, message)

    def _error(self, title, message):
        show_error(self, title, message)

    def _reject_input(self, message, status):
        """Unusable input: red line in the drop zone, Activity entry and status bar, no dialog."""
        self.file_info_var.set(message)
        self.file_info_label.configure(style="Warn.TLabel")
        self._append_log(f"Not started: {message}")
        self._set_status(status, "bad")

    def _ask(self, title, message):
        return ask_yes_no(self, title, message)

    # ----- settings window ----------------------------------------------------
    def _build_settings_window(self):
        """Display and Updates, in a window opened from the header's Settings button."""
        p = current_palette()
        s = px
        win = tk.Toplevel(self)
        win.withdraw()
        win.title(f"Settings · {APP_NAME}")
        win.configure(bg=p.bg)
        win.transient(self)
        win.resizable(True, False)
        win.protocol("WM_DELETE_WINDOW", self._close_settings)
        win.bind("<Escape>", lambda e: self._close_settings())
        self._settings_win = win
        outer = ttk.Frame(win, style="App.TFrame", padding=(s(self, 16), s(self, 14)))
        outer.pack(fill="both", expand=True)
        sections = []
        for title, hint in (
            ("Display", "Colormap, dB scale, frequency range markers, and what happens after a conversion."),
            ("Raw IQ files", "Raw files (.cfile, .cf32, .cs16, .cs8, .cu8, ...) have no header: enter what they hold."),
            ("Folders", "How a folder of recordings is converted."),
            ("Updates", "New versions of the IQ Spectrogram Converter from its GitHub releases."),
        ):
            card = self._make_card(outer)
            card.pack(fill="x", pady=(0, s(self, 10)))
            inner = ttk.Frame(card, style="Surface.TFrame", padding=(s(self, 16), s(self, 12)))
            inner.pack(fill="x")
            ttk.Label(inner, text=title, style="SectionTitle.TLabel").pack(anchor="w")
            ttk.Label(inner, text=hint, style="Muted.TLabel").pack(anchor="w")
            sections.append(inner)
        self._settings_display, raw_section, folder_section, self._settings_updates = sections
        self._build_raw_settings(raw_section)
        self._build_folder_settings(folder_section)
        buttons = ttk.Frame(outer, style="App.TFrame")
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Close", style="Secondary.TButton", command=self._close_settings).pack(side="right")

    def _build_raw_settings(self, body):
        row = ttk.Frame(body, style="Surface.TFrame")
        row.pack(fill="x", pady=(10, 0))
        ttk.Label(row, text="Sample rate", style="Field.TLabel").pack(side="left")
        self.raw_rate_entry = ttk.Entry(row, textvariable=self.raw_rate_var, width=12, style="App.TEntry")
        self.raw_rate_entry.pack(side="left", padx=(8, 4))
        self.raw_rate_unit_combo = ttk.Combobox(
            row, textvariable=self.raw_rate_unit_var, values=("MHz", "Hz"), state="readonly", width=5
        )
        self.raw_rate_unit_combo.pack(side="left")
        ttk.Label(row, text="Sample type", style="Field.TLabel").pack(side="left", padx=(16, 0))
        self.raw_type_combo = ttk.Combobox(
            row, textvariable=self.raw_type_var, values=(RAW_TYPE_AUTO, *iq_formats.RAW_TYPE_CHOICES),
            state="readonly", width=13,
        )
        self.raw_type_combo.pack(side="left", padx=(8, 0))
        for combo in (self.raw_rate_unit_combo, self.raw_type_combo):
            hook_combobox_popdown(combo, current_palette)
        row2 = ttk.Frame(body, style="Surface.TFrame")
        row2.pack(fill="x", pady=(8, 0))
        ttk.Label(row2, text="Centre MHz (optional)", style="Field.TLabel").pack(side="left")
        self.raw_centre_entry = ttk.Entry(row2, textvariable=self.raw_centre_var, width=12, style="App.TEntry")
        self.raw_centre_entry.pack(side="left", padx=(8, 0))
        for widget in (self.raw_rate_entry, self.raw_centre_entry):
            widget.bind("<FocusOut>", lambda *_: self._on_raw_options_changed())
            widget.bind("<Return>", lambda *_: self._on_raw_options_changed())
        for widget in (self.raw_rate_unit_combo, self.raw_type_combo):
            widget.bind("<<ComboboxSelected>>", lambda *_: self._on_raw_options_changed())

    def _build_folder_settings(self, body):
        row = ttk.Frame(body, style="Surface.TFrame")
        row.pack(fill="x", pady=(10, 0))
        self.recursive_check = ttk.Checkbutton(
            row, text="Include subfolders", variable=self.recursive_var,
            style="Surface.TCheckbutton", command=self._on_folder_options_changed,
        )
        self.recursive_check.pack(side="left")
        self.skip_existing_check = ttk.Checkbutton(
            row, text="Skip recordings already converted", variable=self.skip_existing_var,
            style="Surface.TCheckbutton", command=self._on_folder_options_changed,
        )
        self.skip_existing_check.pack(side="left", padx=(16, 0))

    def _on_raw_options_changed(self):
        self._save_settings()
        self._schedule_inspect()

    def _on_folder_options_changed(self):
        self._save_settings()
        self._schedule_inspect()

    def _raw_params(self):
        """iq_formats.RawParams from Settings → Raw IQ files, or None when nothing usable is entered."""
        try:
            rate = float(self.raw_rate_var.get().strip())
        except ValueError:
            rate = None
        if rate is not None and (rate != rate or rate <= 0):
            rate = None
        if rate is not None and self.raw_rate_unit_var.get() == "MHz":
            rate *= 1e6
        raw_type = self.raw_type_var.get()
        raw_type = raw_type if raw_type in iq_formats.RAW_TYPE_CHOICES else None
        try:
            centre = float(self.raw_centre_var.get().strip()) * 1e6
        except ValueError:
            centre = None
        if centre is not None and (centre != centre or centre <= 0):
            centre = None
        if rate is None and raw_type is None and centre is None:
            return None
        return iq_formats.RawParams(sample_rate=rate, sample_type=raw_type, centre_hz=centre)

    def _folder_files(self, folder):
        return iq_formats.list_iq_files(folder, recursive=bool(self.recursive_var.get()))

    def _open_settings(self):
        win = self._settings_win
        try:
            win.update_idletasks()
            w = max(win.winfo_reqwidth(), px(self, 640))
            h = win.winfo_reqheight()
            x = self.winfo_rootx() + max(0, (self.winfo_width() - w) // 2)
            y = self.winfo_rooty() + px(self, 40)
            win.geometry(f"{w}x{h}+{x}+{y}")
            win.deiconify()
            apply_windows_titlebar(win, dark=(current_mode() == DARK_MODE))
            win.lift()
            win.focus_set()
        except tk.TclError:
            pass

    def _close_settings(self):
        self._on_range_options_changed()
        self._save_settings()
        try:
            self._settings_win.withdraw()
        except tk.TclError:
            pass

    # ----- updates ----------------------------------------------------------
    def _build_updates_card(self, body):
        s = px
        self.update_summary_var = tk.StringVar(value=f"Installed {__version__}")
        self._updates_body = body
        ttk.Label(
            body, text=f"Installed version: {__version__} ({self._updater.describe_install()})",
            style="Field.TLabel",
        ).pack(anchor="w", pady=(s(self, 8), 0))
        ttk.Label(body, textvariable=self.update_summary_var, style="Muted.TLabel").pack(anchor="w")
        row = ttk.Frame(self._updates_body, style="Surface.TFrame")
        row.pack(fill="x", pady=(s(self, 6), 0))
        self.auto_update_var = tk.BooleanVar(value=self._updater.auto)
        self.auto_update_check = ttk.Checkbutton(
            row, text="Automatic updates", variable=self.auto_update_var, style="Surface.TCheckbutton",
            command=self._on_auto_update_toggled,
        )
        self.auto_update_check.pack(side="left")
        self.update_check_btn = ttk.Button(
            row, text="Check for updates", style="Secondary.TButton", command=lambda: self._update_check(manual=True)
        )
        self.update_check_btn.pack(side="left", padx=(s(self, 16), 0))
        self.update_status_var = tk.StringVar(value="")
        self.update_status_label = ttk.Label(
            self._updates_body, textvariable=self.update_status_var, style="Hint.TLabel", wraplength=s(self, 700), justify="left"
        )
        self.update_status_label.pack(anchor="w", pady=(s(self, 6), 0))
        self._set_widget_tooltip(
            self.auto_update_check,
            "Look for a new version shortly after start and once a day, download it, and install it when you close "
            "the app (never during a conversion).",
        )
        if not self._updater.supported:
            self.auto_update_check.configure(state="disabled")
            self.update_check_btn.configure(state="disabled")
            self.update_status_var.set("Updates are installed for the packaged app only.")
        self._sync_update_ui()

    def _sync_update_ui(self):
        staged = self._update_staged
        ready = staged is not None and not self._converting and not self._update_checking and not self._update_applying
        try:
            if staged is not None:
                self.update_summary_var.set(f"Installed {__version__} · version {staged.version} ready")
                if not self.update_restart_btn.winfo_ismapped():
                    self.update_restart_btn.pack(side="right", padx=(0, px(self, 10)), after=self._version_label)
                self.update_restart_btn.configure(state="normal" if ready else "disabled")
            else:
                self.update_summary_var.set(f"Installed {__version__}" + (" · checking…" if self._update_checking else ""))
                self.update_restart_btn.pack_forget()
            text = self._update_status
            if staged is not None and self._converting:
                text = f"{text} Restart and update waits until the conversion finishes.".strip()
            if staged is not None and self._updater.needs_elevation():
                text += " Windows will ask for permission to install it."
            if self._updater.supported or text:
                self.update_status_var.set(text)
            self.update_check_btn.configure(state="disabled" if self._update_checking or not self._updater.supported else "normal")
        except tk.TclError:
            pass

    def _show_update_outcome(self):
        """The helper's result, once (after a restart it arrives a few seconds after the window opens)."""
        outcome = self._updater.consume_outcome() if self._updater.supported else None
        if outcome is not None:
            text, error = app_update.outcome_text(outcome, app_update.CONVERTER.display)
            self._update_status = text
            self._append_log(text)
            self._set_status(text, "bad" if error else "ok")
            self._update_staged = self._updater.staged()

    def _start_updates(self):
        self._show_update_outcome()
        app_update.note_started(sys.argv[1:], app_update.CONVERTER, __version__)
        if self._updater.supported:
            delay = app_update.FIRST_CHECK_DELAY_S
            try:
                delay = max(1.0, float(os.environ.get("SENSORZ_UPDATE_FIRST_CHECK_S", delay)))
            except ValueError:
                pass
            self._update_job = self.after(int(delay * 1000), self._update_tick)
        self._sync_update_ui()

    def _update_tick(self):
        """Every 15 s: refresh, run the daily check when due, and run a test action when one is set."""
        if self._closing:
            return
        if self._updater.state().get("pending"):
            self._show_update_outcome()
        if self._updater.auto and self._updater.due() and not self._update_checking:
            self._update_check(manual=False)
        self._sync_update_ui()
        action = self._update_test_action
        if action and self._update_staged is not None and not self._converting and not self._update_checking:
            self._update_test_action = ""
            if action == "restart":
                self._update_restart()
            elif action == "exit":
                self._on_close()
                return
        try:
            self._update_job = self.after(15000, self._update_tick)
        except tk.TclError:
            self._update_job = None

    def _on_auto_update_toggled(self):
        self._updater.set_auto(bool(self.auto_update_var.get()))
        if self.auto_update_var.get() and self._updater.due() and not self._update_checking:
            self.after(3000, lambda: self._update_check(manual=False))

    def _update_check(self, manual=True):
        if self._update_checking or self._update_applying or not self._updater.supported:
            return
        self._update_checking = True
        if manual:
            self._update_status = "Checking for updates…"
        self._sync_update_ui()

        def progress(done, total):
            if total:
                self._safe_after(self._on_update_progress, done * 100 // total)

        def work():
            try:
                result = self._updater.check(manual=manual, progress=progress, cancel=self._update_cancel)
            except Exception as exc:  # noqa: BLE001 - a check must never break the app
                result = app_update.CheckResult(
                    f"The update check failed ({type(exc).__name__}).", error=app_update.UpdateError("http", str(exc))
                )
            self._safe_after(self._on_update_done, result, manual)

        threading.Thread(target=work, name="update-check", daemon=True).start()

    def _on_update_progress(self, percent):
        self._update_status = f"Downloading the update… {percent}%"
        self._sync_update_ui()

    def _on_update_done(self, result, manual):
        self._update_checking = False
        if result.error is not None:
            if manual or result.error.kind in ("invalid", "disk"):
                self._update_status = result.message
            elif self._update_staged is None:
                self._update_status = ""
        elif manual or not result.quiet:
            self._update_status = result.message
        if result.staged is not None:
            self._update_staged = result.staged
            self._update_status = self._update_ready_text(result.staged.version)
            if self._update_announced != result.staged.version:
                self._update_announced = result.staged.version
                self._append_log(self._update_status)
        self._sync_update_ui()

    def _update_ready_text(self, version):
        if self._updater.auto and not self._updater.needs_elevation():
            return f"Version {version} is ready. It is installed when you close the app, or now with Restart and update."
        return f"Version {version} is ready. Use Restart and update to install it."

    def _update_backups(self):
        return [p for p in (settings_path(), APP_DIR / ".iq_eta_calibration.json") if p.is_file()]

    def _update_install(self, restart):
        staged = self._update_staged
        if staged is None:
            return "No update is ready."
        try:
            plan = self._updater.prepare_install(
                staged, restart=restart, helper_source=app_update.helper_source(),
                backup=self._update_backups(), app_pid=os.getpid(),
            )
            self._updater.launch_helper(plan)
        except app_update.UpdateError as exc:
            self._update_staged = self._updater.staged()
            return exc.message
        except OSError as exc:
            return f"The update could not be started ({exc.strerror or exc})."
        self._update_applying = True
        return None

    def _update_restart(self):
        if self._converting:
            self._update_status = "Restart and update waits until the conversion finishes."
            self._sync_update_ui()
            return
        error = self._update_install(restart=True)
        if error:
            self._update_status = error
            self._sync_update_ui()
            return
        self._append_log("Installing the update; the app restarts.")
        self._on_close()

    def _sync_preset_highlight(self):
        segments = getattr(self, "rbw_segments", None)
        if segments is not None:
            segments.set_palette()

    def _sync_drop_zone(self):
        zone = getattr(self, "drop_zone", None)
        shim = getattr(self, "file_info_label", None)
        if zone is None or shim is None:
            return
        raw = self.input_var.get().strip()
        if not raw:
            zone.set_content("", "", "hint")
            return
        try:
            exists = os.path.exists(raw)
            is_dir = os.path.isdir(raw)
        except OSError:
            exists = is_dir = False
        if not exists:
            zone.set_content(raw, "Not found.", "warn")
            return
        zone.set_content(raw, self.file_info_var.get(), shim.kind, is_dir)

    def _enable_drag_drop(self):
        if not _HAS_DND:
            return
        try:
            self.drop_target_register(DND_FILES)
            self.dnd_bind("<<Drop>>", self._on_drop)
        except Exception:
            pass

    def _alive(self):
        try:
            return bool(self.winfo_exists())
        except tk.TclError:
            return False

    def _safe_after(self, func, *args):
        """Run func(*args) on the Tk thread.

        Worker threads must not touch Tk at all (not even winfo_exists), so
        they enqueue; the main thread drains the queue every 40 ms.
        """
        if self._closing:
            return
        if threading.current_thread() is not threading.main_thread():
            self._ui_queue.put((func, args))
            return
        if not self._alive():
            return
        try:
            self.after(0, self._run_if_alive, func, *args)
        except tk.TclError:
            pass

    def _pump_ui_queue(self):
        if self._closing or not self._alive():
            return
        for _ in range(200):
            try:
                func, args = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            self._run_if_alive(func, *args)
        try:
            self._pump_job = self.after(40, self._pump_ui_queue)
        except tk.TclError:
            self._pump_job = None

    def _run_if_alive(self, func, *args):
        if self._closing or not self._alive():
            return
        try:
            func(*args)
        except tk.TclError:
            pass

    def _append_log(self, message):
        if not self._alive():
            return
        try:
            self.log.configure(state="normal")
            self.log.insert("end", message.rstrip() + "\n")
            self.log.see("end")
            self.log.configure(state="disabled")
        except tk.TclError:
            pass

    def _set_busy(self, busy):
        state = "disabled" if busy else "normal"
        for widget in self._busy_widgets:
            try:
                if widget is getattr(self, "cmap_combo", None):
                    widget.configure(state="disabled" if busy else "readonly")
                else:
                    widget.configure(state=state)
            except tk.TclError:
                pass
        if hasattr(self, "convert_button"):
            try:
                self.convert_button.apply_palette(current_palette())
            except tk.TclError:
                pass
        if hasattr(self, "cancel_button"):
            try:
                self.cancel_button.configure(state="normal" if busy else "disabled")
            except tk.TclError:
                pass
        entry_state = "disabled" if busy else "normal"
        self.drop_zone.set_enabled(not busy)
        for entry in (self.output_entry, self.rbw_entry, getattr(self, "history_entry", None)):
            if entry is None:
                continue
            try:
                entry.configure(state=entry_state)
            except tk.TclError:
                pass
        self._apply_db_entry_state()

    def _apply_db_entry_state(self):
        if self._converting or self.db_auto_var.get():
            state = "disabled"
        else:
            state = "normal"
        for entry in (getattr(self, "db_vmin_entry", None), getattr(self, "db_vmax_entry", None)):
            if entry is None:
                continue
            try:
                entry.configure(state=state)
            except tk.TclError:
                pass

    def _on_db_auto_changed(self):
        self._apply_db_entry_state()
        self._save_settings()

    def _on_range_options_changed(self):
        self._save_settings()
        if not self._converting:
            self._schedule_inspect()

    def _recorder_history_setting(self):
        return self.recorder_history_var.get().strip() or None

    def choose_recorder_history(self):
        current = self._recorder_history_setting()
        guess = Path(current) if current else iq_metadata.resolve_history_path()
        initial = guess.parent if guess is not None and guess.parent.is_dir() else Path.home()
        selected = filedialog.askopenfilename(
            title="Choose the IQ Recorder history file",
            initialdir=str(initial),
            filetypes=[("Recorder history", "*.json"), ("All files", "*.*")],
        )
        if selected:
            self.recorder_history_var.set(selected)
            self._append_log(f"Recorder history: {selected}")
            self._on_range_options_changed()

    def _on_return_key(self, event):
        if self._converting or self._closing:
            return "break"
        widget = event.widget
        if isinstance(widget, (tk.Text, ttk.Combobox)):
            return None
        raw = self.input_var.get().strip()
        path = Path(raw) if raw else None
        if path is not None and (path.is_dir() or (path.is_file() and iq_formats.iq_file_for(path))):
            self.start_conversion()
            return "break"
        return None

    def _on_escape_key(self, event):
        # Escape must not quit the app.
        try:
            self.focus_set()
        except tk.TclError:
            pass
        return "break"

    def _install_on_close_allowed(self):
        """A ready update is installed on close only with automatic updates on, no conversion and no permission prompt."""
        return (
            not self._closing
            and not self._update_applying
            and self._update_staged is not None
            and self._updater.auto
            and not self._converting
            and not self._updater.needs_elevation()
        )

    def _on_close(self):
        # Decided before anything stops.
        if self._install_on_close_allowed():
            self._update_install(restart=False)
        self._update_cancel.set()
        self._closing = True
        self._converting = False
        self._job_id += 1
        self._inspect_token += 1
        # Stop the worker's chunk loop; a partial PNG is never left behind.
        self._cancel_event.set()
        for job in (self._timer_job, self._pump_job, getattr(self, "_preload_job", None), self._update_job):
            if job is not None:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
        self._timer_job = None
        self._pump_job = None
        self._preload_job = None
        self._save_settings()
        self.destroy()

    def cancel_conversion(self):
        if not self._converting or self._cancel_requested:
            return
        self._cancel_requested = True
        self._cancel_event.set()
        self._progress_stage = "Cancelling…"
        self._set_status("Cancelling…", "busy")
        self._append_log("Cancel requested. Stopping after the current chunk…")
        try:
            self.cancel_button.configure(state="disabled")
        except tk.TclError:
            pass

    def _on_rbw_changed(self):
        self._sync_preset_highlight()
        if self._converting:
            return
        self._schedule_inspect()

    def _on_input_changed(self):
        if self._converting:
            return
        self._schedule_inspect()

    # ----- file inspection (header read + ETA) in a worker thread ----------
    def _schedule_inspect(self):
        """Read the file's header and estimate the run time off the UI thread."""
        self._inspect_token += 1
        token = self._inspect_token
        raw = self.input_var.get().strip()
        path = Path(raw) if raw else None
        if path is not None and path.is_dir():
            self._inspect_folder(path)
            return
        if path is None or not path.is_file():
            self.file_info_var.set(
                f"Drop or browse an IQ recording ({iq_formats.FORMATS_TEXT}) or a folder of recordings "
                "to see sample rate, duration and size."
            )
            self.file_info_label.configure(style="Hint.TLabel")
            self.time_var.set("")
            self._sync_convert_label(None)
            return
        self._sync_convert_label(1)
        try:
            rbw = float(self.rbw_var.get())
            if rbw <= 0:
                rbw = None
        except ValueError:
            rbw = None
        self.file_info_var.set("Reading file header…")
        self.file_info_label.configure(style="Hint.TLabel")
        markers = bool(self.range_markers_var.get())
        history = self._recorder_history_setting()
        threading.Thread(
            target=self._inspect_worker, args=(str(path), rbw, token, markers, history, self._raw_params()),
            daemon=True,
        ).start()

    def _inspect_worker(self, path, rbw, token, markers=True, history=None, raw=None):
        result = {"path": path}
        path = str(iq_formats.iq_file_for(path) or path)
        try:
            result["info"] = engine().iq_file_info(path, raw=raw)
        except Exception as exc:
            result["error"] = str(exc).strip() or exc.__class__.__name__
        if "info" in result and rbw is not None and result["info"]["channels"] >= 2:
            try:
                result["estimate"] = engine().estimate_conversion_seconds(path, rbw, raw=raw)
            except Exception:
                pass
        if "info" in result and result["info"]["channels"] >= 2:
            try:
                result["frequency"] = engine().frequency_overview(
                    path, recorder_history=history, look_up_request=markers, raw=raw
                )["text"]
            except Exception:
                pass
        self._safe_after(self._on_inspect_done, token, result)

    def _on_inspect_done(self, token, result):
        if token != self._inspect_token or self._converting:
            return
        if result["path"] != self.input_var.get().strip():
            return
        if "error" in result:
            self.file_info_var.set(f"Could not read this file: {result['error']}")
            self.file_info_label.configure(style="Warn.TLabel")
            self._append_log(f"Could not read {result['path']}: {result['error']}")
            self.time_var.set("")
            return

        info = result["info"]
        channels = info["channels"]
        if info.get("format", iq_formats.FORMAT_WAVE) != iq_formats.FORMAT_WAVE:
            ch_txt = f"{info['format']} I/Q"
        elif channels == 2:
            ch_txt = "stereo"
        elif channels == 1:
            ch_txt = "mono"
        else:
            ch_txt = f"{channels} channels"

        duration = info["duration"]
        dur_txt = f"{duration * 1000:.1f} ms" if duration < 1 else f"{duration:.3f} s"
        bits = [
            ch_txt,
            format_rate(info["samplerate"]),
            dur_txt,
            format_size(info["size"]),
        ]
        if channels < 2:
            self.file_info_var.set(
                f"Need stereo IQ (I left, Q right) — this file is {ch_txt}.  ·  "
                + "  ·  ".join(bits[1:])
            )
            self.file_info_label.configure(style="Warn.TLabel")
            self.time_var.set("")
            return
        text = "  ·  ".join(bits)
        if result.get("frequency"):
            text += "\n" + result["frequency"]
        notes = info.get("notes") or []
        if notes:
            text += "\nNote: " + "; ".join(notes)
        self.file_info_var.set(text)
        self.file_info_label.configure(style="Warn.TLabel" if notes else "Info.TLabel")
        est = result.get("estimate")
        self.time_var.set(f"Est. ~{format_duration(est)}" if est else "")

    def _inspect_folder(self, folder):
        """Folder input: how many recordings it holds and their total size (names and sizes only)."""
        found = self._folder_files(folder)
        self._sync_convert_label(len(found))
        if not found:
            self.file_info_var.set(f"No IQ recordings ({iq_formats.SUFFIXES_TEXT}) in this folder.")
            self.file_info_label.configure(style="Warn.TLabel")
            self.time_var.set("")
            return
        counts = {}
        total = 0
        for item in found:
            fmt = iq_formats.format_of(item) or "?"
            counts[fmt] = counts.get(fmt, 0) + 1
            try:
                total += item.stat().st_size
            except OSError:
                pass
        kinds = ", ".join(f"{n} {fmt}" for fmt, n in sorted(counts.items()))
        noun = "recording" if len(found) == 1 else "recordings"
        where = " (with subfolders)" if self.recursive_var.get() else ""
        how = "Convert makes one PNG per recording in the output folder"
        how += ", mirroring subfolders" if self.recursive_var.get() else ""
        how += "; recordings already converted are skipped." if self.skip_existing_var.get() else "."
        self.file_info_var.set(
            f"Folder{where}  ·  {len(found)} IQ {noun} ({kinds})  ·  {format_size(total)}\n{how}"
        )
        self.file_info_label.configure(style="Info.TLabel")
        self.time_var.set("")

    def _sync_convert_label(self, count):
        try:
            text = f"Convert {count} recordings" if count and count > 1 else "Convert"
            self.convert_button.configure(text=text)
        except (tk.TclError, AttributeError):
            pass

    def choose_input(self):
        """Browse: click a recording to pick it, or press Open with nothing selected to pick the folder."""
        if sys.platform != "win32":
            return self._choose_input_file()
        try:
            selected = _browse_file_or_folder(self, self._input_start_dir(), iq_formats.FILE_DIALOG_TYPES)
        except Exception:
            return self._choose_input_file()
        if not selected:
            return
        path = Path(selected)
        if path.is_file():
            self._set_input_file(iq_formats.iq_file_for(path) or path)
        else:
            folder = path if path.is_dir() else path.parent
            if folder.is_dir():
                self._set_input_file(folder)

    def _input_start_dir(self):
        initial = self._last_input_dir
        if not Path(initial).is_dir():
            initial = str(DEFAULT_INPUT_DIR if DEFAULT_INPUT_DIR.is_dir() else APP_DIR)
        return str(initial)

    def _choose_input_file(self):
        selected = filedialog.askopenfilename(
            title="Choose an IQ recording",
            initialdir=self._input_start_dir(),
            filetypes=iq_formats.FILE_DIALOG_TYPES,
        )
        if selected:
            self._set_input_file(iq_formats.iq_file_for(selected) or Path(selected))

    def _choose_input_folder(self):
        selected = filedialog.askdirectory(title="Choose a folder of IQ recordings", initialdir=self._input_start_dir())
        if selected:
            self._set_input_file(Path(selected))

    def choose_output(self):
        initial = self.output_var.get().strip() or str(DEFAULT_OUTPUT)
        selected = filedialog.askdirectory(title="Choose output folder", initialdir=initial)
        if selected:
            self.output_var.set(selected)
            self._append_log(f"Output folder: {selected}")
            self._save_settings()

    def _set_input_file(self, path):
        """A recording or a folder of recordings."""
        path = Path(path)
        self.input_var.set(str(path))
        if path.is_dir():
            self._last_input_dir = str(path)
        elif path.parent.is_dir():
            self._last_input_dir = str(path.parent)
        if self._engine_ready and not self._converting:
            self._set_status(STATUS_READY, "idle")
        self._append_log(f"Input: {path}")
        self._save_settings()

    def _on_drop(self, event):
        if self._converting:
            return
        raw_paths = parse_drop_paths(getattr(event, "data", ""))
        if not raw_paths:
            try:
                raw_paths = list(self.tk.splitlist(event.data))
            except Exception:
                return
        paths = [Path(p) for p in raw_paths]
        wavs = iq_targets(paths)
        dirs = [p for p in paths if p.is_dir()]

        if len(wavs) == 1 and not dirs:
            self._set_input_file(wavs[0])
            return
        if len(wavs) > 1:
            names = "\n".join(p.name for p in wavs[:8])
            extra = f"\n… and {len(wavs) - 8} more" if len(wavs) > 8 else ""
            if self._ask(
                "Convert dropped files",
                f"Convert {len(wavs)} IQ files?\n\n{names}{extra}",
            ):
                self._start_jobs(wavs)
            return
        if len(dirs) == 1 and not wavs:
            # The folder becomes the input; Convert then converts every recording in it.
            self._set_input_file(dirs[0])
            return
        if paths:
            self._reject_input(
                f"Not an IQ file. Drop an IQ recording ({iq_formats.SUFFIXES_TEXT}) or a folder that contains them.",
                "Not an IQ file",
            )

    def _parse_rbw(self):
        try:
            return engine().validate_rbw(self.rbw_var.get())
        except ValueError as exc:
            self._error("Invalid RBW", str(exc))
            return None

    def _parse_optional_db(self, raw, label):
        text = str(raw).strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            self._error("Invalid dB range", f"{label} must be a number.")
            return False
        if value != value or value in (float("inf"), float("-inf")):
            self._error("Invalid dB range", f"{label} must be a finite number.")
            return False
        return value

    def _parse_display_options(self):
        cmap = (self.cmap_var.get() or "jet").strip().lower()
        if cmap not in ("jet", "turbo", "viridis", "gray"):
            cmap = "jet"
        freq_smooth = bool(self.freq_smooth_var.get())
        db_auto = bool(self.db_auto_var.get())
        db_vmin = None
        db_vmax = None
        if not db_auto:
            db_vmin = self._parse_optional_db(self.db_vmin_var.get(), "dB min")
            if db_vmin is False:
                return None
            db_vmax = self._parse_optional_db(self.db_vmax_var.get(), "dB max")
            if db_vmax is False:
                return None
            if db_vmin is not None and db_vmax is not None and db_vmax <= db_vmin:
                self._error("Invalid dB range", "dB max must be greater than dB min.")
                return None
        return cmap, freq_smooth, db_auto, db_vmin, db_vmax

    def _output_dir(self):
        raw = self.output_var.get().strip()
        return Path(raw) if raw else DEFAULT_OUTPUT

    def start_conversion(self):
        if self._converting or self._closing:
            return
        raw = self.input_var.get().strip()
        input_path = Path(raw) if raw else None
        if input_path is not None and input_path.is_dir():
            found = self._folder_files(input_path)
            if not found:
                self._reject_input(f"No IQ recordings ({iq_formats.SUFFIXES_TEXT}) in {input_path}.", "No IQ files")
                return
            self._last_input_dir = str(input_path)
            self._save_settings()
            self._start_jobs(found, root=input_path, skip_existing=bool(self.skip_existing_var.get()))
            return
        if input_path is None or not input_path.is_file():
            self._reject_input("Choose an existing IQ recording or a folder of recordings.", "No input")
            return
        target = iq_formats.iq_file_for(input_path)
        if target is None:
            self._reject_input(
                f"{input_path.name} is not an IQ recording ({iq_formats.SUFFIXES_TEXT}).", "Invalid file"
            )
            return
        input_path = Path(target)
        try:
            info = engine().iq_file_info(str(input_path), raw=self._raw_params())
        except Exception as exc:
            detail = str(exc).strip() or exc.__class__.__name__
            if iq_formats.format_of(input_path) == iq_formats.FORMAT_RAW and not (
                (self._raw_params() or iq_formats.RawParams()).sample_rate
            ):
                detail = "Set the raw sample rate in Settings → Raw IQ files."
            self._reject_input(f"Could not read this file: {detail}", "Invalid file")
            return
        if info["channels"] < 2:
            self._reject_input(f"Need stereo IQ (I left, Q right) — {input_path.name} is mono.", "Need stereo IQ")
            return
        if info["frames"] < 1:
            self._reject_input(f"{input_path.name} has no samples.", "Invalid file")
            return
        self._start_jobs([input_path])

    @staticmethod
    def _folder_writable(folder):
        """True if a file can be created in `folder` (catches read-only ACLs early)."""
        probe = Path(folder) / f".iq_write_test_{os.getpid()}.tmp"
        try:
            with open(probe, "wb"):
                pass
        except OSError:
            return False
        try:
            probe.unlink()
        except OSError:
            pass
        return True

    def _start_jobs(self, wav_paths, root=None, skip_existing=False):
        """Convert `wav_paths`. A folder input passes its `root` (subfolders are mirrored in the output)."""
        if self._converting or self._closing:
            return
        wav_paths = [Path(p) for p in wav_paths]
        if not wav_paths:
            self._reject_input("No IQ files to convert.", "No files")
            return
        missing = [p for p in wav_paths if not p.is_file()]
        if missing:
            self._reject_input(f"This file no longer exists: {missing[0]}", "Missing file")
            return

        rbw = self._parse_rbw()
        if rbw is None:
            return

        display = self._parse_display_options()
        if display is None:
            return
        cmap, freq_smooth, db_auto, db_vmin, db_vmax = display

        output_dir = self._output_dir()
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._error(
                "Output folder",
                f"Cannot create or write to the output folder:\n{output_dir}\n\n{exc}",
            )
            return
        if not self._folder_writable(output_dir):
            self._error(
                "Output folder",
                f"The output folder is read-only or not writable:\n{output_dir}\n\n"
                "Choose another folder.",
            )
            return

        run_dir = None
        if root is not None or len(wav_paths) > 1:
            run_name = Path(root).name if root is not None else time.strftime("Batch %Y-%m-%d %H-%M")
            run_dir = engine().batch_run_folder(output_dir, run_name or "Batch", reuse=skip_existing)
            jobs = engine().plan_batch(wav_paths, run_dir, root=root)
        else:
            jobs = [(p, output_dir, n) for p, n in zip(wav_paths, unique_output_names(wav_paths))]
        skipped = 0
        if skip_existing:
            kept = [job for job in jobs if not engine().already_converted(job[0], job[1] / job[2])]
            skipped = len(jobs) - len(kept)
            jobs = kept
        if not jobs:
            self._append_log(f"Nothing to convert: all {skipped} recording(s) are already converted.")
            self._set_status("Nothing to convert", "idle")
            return
        wav_paths = [job[0] for job in jobs]
        raw = self._raw_params()

        estimated = 0.0
        for path in wav_paths:
            try:
                estimated += engine().estimate_conversion_seconds(str(path), rbw, raw=raw)
            except Exception:
                estimated += 30.0
        estimated = max(2.0, estimated)

        self._job_raw_params = raw
        self._job_skipped = skipped

        self._job_id += 1
        job_id = self._job_id
        self._converting = True
        self._cancel_requested = False
        self._cancel_event = threading.Event()
        self._progress_fraction = 0.0
        self._last_display_fraction = 0.0
        self._progress_stage = "Starting…"
        self._convert_started_at = time.monotonic()
        self._estimated_total_s = estimated
        self._open_when_done = bool(self.open_when_done_var.get())
        self._last_run_dir = run_dir
        self._job_cmap = cmap
        self._job_freq_smooth = freq_smooth
        self._job_db_auto = db_auto
        self._job_db_vmin = db_vmin
        self._job_db_vmax = db_vmax
        self._job_range_markers = bool(self.range_markers_var.get())
        self._job_recorder_history = self._recorder_history_setting()
        self.progress_var.set(0)
        self._set_busy(True)
        self._set_status(STATUS_CONVERTING, "busy")
        self.time_var.set(f"Elapsed 0:00 · Est. {format_duration(estimated)} remaining")
        self._append_log("-" * 48)
        if len(wav_paths) == 1:
            self._append_log(f"Starting conversion: {wav_paths[0].name}")
        else:
            self._append_log(f"Batch conversion: {len(wav_paths)} IQ files")
        self._append_log(f"RBW = {rbw:g} Hz → {run_dir or output_dir}")
        if run_dir is not None:
            self._append_log(f"Run folder: {run_dir}")
        self._append_log(
            f"Display: {cmap}  ·  freq smooth {'on' if freq_smooth else 'off'}  ·  "
            + ("auto dB" if db_auto else "manual dB")
            + f"  ·  range markers {'on' if self._job_range_markers else 'off'}"
        )
        if skipped:
            self._append_log(f"Skipping {skipped} recording(s) already converted")
        renamed = [(p.name, n) for p, _d, n in jobs if n != f"{p.stem}.png"]
        for src, name in renamed:
            self._append_log(f"Note: {src} has the same name as another file; saving as {name}")
        self._append_log(f"Estimated time: ~{format_duration(estimated)}")
        self._save_settings()
        self._schedule_timer()

        thread = threading.Thread(
            target=self._convert_worker,
            args=(jobs, output_dir, rbw, job_id, self._cancel_event),
            daemon=True,
        )
        thread.start()

    def _schedule_timer(self):
        if self._timer_job is not None:
            try:
                self.after_cancel(self._timer_job)
            except tk.TclError:
                pass
        self._tick_timer()

    def _tick_timer(self):
        if not self._converting or self._closing or not self._alive():
            self._timer_job = None
            return

        elapsed = time.monotonic() - self._convert_started_at
        fraction = self._progress_fraction

        display_fraction = max(self._last_display_fraction, fraction)
        if fraction < 0.05 and self._estimated_total_s > 0:
            synthetic = min(0.04, elapsed / self._estimated_total_s)
            display_fraction = max(display_fraction, synthetic)
        if fraction >= 1.0:
            display_fraction = 1.0
        self._last_display_fraction = display_fraction
        self.progress_var.set(display_fraction * 100)

        if fraction >= 0.995:
            remaining = 0.0
        elif fraction >= 0.08:
            projected_total = elapsed / max(fraction, 1e-6)
            remaining = max(1.0, projected_total - elapsed)
        else:
            remaining = max(1.0, self._estimated_total_s - elapsed)

        if not self._cancel_requested:
            self._set_status(STATUS_CONVERTING, "busy")
        stage = self._progress_stage or "Working…"
        self.time_var.set(
            f"{stage} · Elapsed {format_duration(elapsed)} · Est. {format_duration(remaining)} remaining"
        )

        try:
            self._timer_job = self.after(200, self._tick_timer)
        except tk.TclError:
            self._timer_job = None

    def _on_progress(self, fraction, message):
        fraction = max(0.0, min(1.0, float(fraction)))
        self._progress_fraction = max(self._progress_fraction, fraction)
        self._progress_stage = message

    def _convert_worker(self, jobs, output_dir, rbw, job_id, cancel_event):
        ok = []
        failed = []
        cancelled = False
        n = len(jobs)
        mod = engine()

        for i, (input_path, job_dir, out_name) in enumerate(jobs):
            if self._closing or job_id != self._job_id:
                return
            if cancel_event.is_set():
                cancelled = True
                break

            buffer = io.StringIO()

            def cb(frac, msg, index=i, name=input_path.name):
                if self._closing or job_id != self._job_id:
                    return
                overall = (index + max(0.0, min(1.0, frac))) / n
                if n == 1:
                    stage = msg
                else:
                    stage = f"File {index + 1} of {n} — {name}: {msg}"
                self._safe_after(self._on_progress, overall, stage)

            try:
                with redirect_stdout(buffer), redirect_stderr(buffer):
                    Path(job_dir).mkdir(parents=True, exist_ok=True)
                    result = mod.process_file(
                        str(input_path),
                        str(job_dir),
                        rbw,
                        progress_callback=cb,
                        cmap=self._job_cmap,
                        freq_smooth=self._job_freq_smooth,
                        db_auto=self._job_db_auto,
                        db_vmin=self._job_db_vmin,
                        db_vmax=self._job_db_vmax,
                        cancel_event=cancel_event,
                        output_name=out_name,
                        range_markers=self._job_range_markers,
                        recorder_history=self._job_recorder_history,
                        raw_params=self._job_raw_params,
                    )

                details = buffer.getvalue().strip()
                if details:
                    self._safe_after(self._append_log, details)

                png_path = Path(result) if result else Path(job_dir) / out_name
                if not png_path.is_file():
                    failed.append((input_path.name, f"Expected image was not found:\n{png_path}"))
                    self._safe_after(
                        self._append_log,
                        f"ERROR {input_path.name}: PNG was not created",
                    )
                    continue

                ok.append(png_path)

            except mod.ConversionCancelled:
                cancelled = True
                self._safe_after(self._append_log, f"Cancelled: {input_path.name} (no PNG written)")
                break
            except Exception as exc:
                details = buffer.getvalue().strip()
                tech = traceback.format_exc()
                if details:
                    tech = f"{details}\n{tech}"
                user_message = user_error_text(exc)
                failed.append((input_path.name, user_message))
                self._safe_after(self._append_log, f"ERROR {input_path.name}: {user_message}")
                self._safe_after(self._append_log, tech)

        if self._closing or job_id != self._job_id:
            return
        self._safe_after(self._conversion_finished, ok, failed, cancelled)

    def _stop_timer(self):
        self._converting = False
        if self._timer_job is not None:
            try:
                self.after_cancel(self._timer_job)
            except tk.TclError:
                pass
            self._timer_job = None

    def _conversion_finished(self, ok, failed, cancelled=False):
        if not self._alive():
            return
        elapsed = time.monotonic() - self._convert_started_at
        estimated = self._estimated_total_s
        self._stop_timer()
        self._cancel_requested = False
        self._set_busy(False)
        self._save_settings()
        # Refresh header info / ETA now that controls are enabled again.
        self._schedule_inspect()

        timing = self._format_run_timing(elapsed, estimated)
        skipped = getattr(self, "_job_skipped", 0)
        if len(ok) + len(failed) > 1 or skipped:
            self._append_log(f"Summary: {len(ok)} converted · {skipped} skipped · {len(failed)} failed")
        if ok:
            self._last_png_path = ok[-1]
            self._set_preview(ok[-1])
            try:
                self.open_last_btn.configure(state="normal")
            except tk.TclError:
                pass

        if cancelled:
            self.progress_var.set(0)
            if ok:
                self._set_status(f"{STATUS_CANCELLED} — {len(ok)} file(s) finished first", "idle")
                for png_path in ok:
                    self._append_log(f"Saved spectrum + spectrogram: {png_path}")
            else:
                self._set_status(STATUS_CANCELLED, "idle")
            self.time_var.set(f"Cancelled after {format_duration(elapsed)}")
            self._append_log("Conversion cancelled.")
            return

        if ok and not failed:
            self.progress_var.set(100)
            if len(ok) == 1:
                png_path = ok[0]
                self._set_status(f"{STATUS_SAVED} — {png_path.name}", "ok")
                self.time_var.set(timing)
                self._append_log(f"Saved spectrum + spectrogram: {png_path}")
                self._append_log(timing)
                if self._open_when_done:
                    self._open_image(png_path)
            else:
                self._set_status(f"{STATUS_SAVED} — {len(ok)} files", "ok")
                self.time_var.set(timing)
                for png_path in ok:
                    self._append_log(f"Saved spectrum + spectrogram: {png_path}")
                self._append_log(f"Batch complete: {len(ok)} files in {ok[0].parent}. {timing}")
                self._open_batch_viewer(ok)
            return

        if ok and failed:
            self.progress_var.set(100)
            self._set_status(f"{STATUS_SAVED} — {len(ok)} ok, {len(failed)} failed", "bad")
            self.time_var.set(timing)
            for png_path in ok:
                self._append_log(f"Saved spectrum + spectrogram: {png_path}")
            self._append_log(timing)
            self._append_log(self._batch_summary(ok, failed))
            self._open_batch_viewer(ok)
            return

        self.progress_var.set(0)
        self._set_status(STATUS_FAILED, "bad")
        self.time_var.set("")
        if len(failed) == 1:
            self.file_info_var.set(f"Conversion failed: {failed[0][1]}")
            self.file_info_label.configure(style="Warn.TLabel")
            self._append_log(f"Conversion failed: {failed[0][1]}")
        else:
            self._append_log(self._batch_summary(ok, failed))

    def _format_run_timing(self, elapsed, estimated):
        if elapsed < 60:
            actual = f"{elapsed:.1f} s"
        else:
            actual = format_duration(elapsed)
        if estimated and estimated > 0:
            return f"Finished in {actual}  ·  estimated {format_duration(estimated)}"
        return f"Finished in {actual}"

    def _set_preview(self, png_path):
        png_path = Path(png_path)
        if Image is None or ImageTk is None or not png_path.is_file():
            return
        try:
            w, h = getattr(self, "_preview_size", (188, 100))
            img = Image.open(png_path)
            img.thumbnail((w, h), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(img, master=self)
            self._preview_photo = photo
            self.preview_label.configure(image=photo, text="", width=w, height=h)
        except Exception:
            pass

    def open_last_image(self):
        path = self._last_png_path
        if path is None or not Path(path).is_file():
            self._info("No image yet", "Convert a file first, then you can open the last PNG.")
            return
        try:
            os.startfile(path)
        except OSError as exc:
            self._error("Open image", f"Windows could not open:\n{path}\n\n{exc}")

    def _batch_summary(self, ok, failed):
        lines = [f"Converted {len(ok)} of {len(ok) + len(failed)} files."]
        if failed:
            lines.append("")
            lines.append("Failed:")
            shown = failed[:12]
            lines.extend(f"• {name}: {err.splitlines()[0]}" for name, err in shown)
            if len(failed) > 12:
                lines.append(f"• … and {len(failed) - 12} more")
        return "\n".join(lines)

    def _open_image(self, png_path):
        try:
            os.startfile(png_path)
        except OSError as exc:
            self._append_log(f"The PNG was created, but Windows could not open it: {exc}")

    def _open_batch_viewer(self, ok):
        """Open the first PNG of a batch; the viewer sweeps the rest of the run folder."""
        if ok and self._open_when_done:
            self._open_image(min(ok, key=lambda p: engine().natural_key(Path(p).name)))

    def open_output_folder(self):
        output_dir = self._output_dir()
        run_dir = getattr(self, "_last_run_dir", None)
        if run_dir is not None and Path(run_dir).is_dir():
            output_dir = Path(run_dir)
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._error("Output folder", f"Cannot open the output folder:\n{exc}")
            return
        try:
            os.startfile(output_dir)
        except OSError as exc:
            self._error("Output folder", f"Windows could not open:\n{output_dir}\n\n{exc}")


def run_headless(argv):
    """`--input file [--output dir] [--rbw hz] [--log file] [--recorder-history file] [--no-range-markers]`.

    Converts without a window.

    Used by the packaged EXE for scripted runs and by the QA suite to prove the
    bundle converts on a machine without Python. Exit code 0 on success.
    """
    import argparse

    parser = argparse.ArgumentParser(prog=APP_NAME, add_help=True)
    parser.add_argument("--input", required=True, help=f"IQ recording ({iq_formats.FORMATS_TEXT})")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Output folder")
    parser.add_argument("--rbw", default="15000", help="Resolution bandwidth in Hz")
    parser.add_argument("--cmap", default="jet")
    parser.add_argument("--log", default=None, help="Write the conversion log to this file")
    parser.add_argument(
        "--recorder-history",
        default=None,
        help=f"IQ Recorder history file (default: ${iq_metadata.HISTORY_ENV} or this PC's Recorder)",
    )
    parser.add_argument("--no-range-markers", action="store_true", help="Do not mark requested / sensor-reported ranges")
    args = parser.parse_args(argv)

    buffer = io.StringIO()
    code = 0
    try:
        with redirect_stdout(buffer), redirect_stderr(buffer):
            out = engine().process_file(
                args.input,
                args.output,
                args.rbw,
                cmap=args.cmap,
                range_markers=not args.no_range_markers,
                recorder_history=args.recorder_history,
            )
        buffer.write(f"OK {out}\n")
    except Exception as exc:
        buffer.write(f"ERROR {user_error_text(exc)}\n{traceback.format_exc()}")
        code = 1
    text = buffer.getvalue()
    if args.log:
        try:
            Path(args.log).write_text(text, encoding="utf-8")
        except OSError:
            pass
    if sys.stdout is not None:
        try:
            sys.stdout.write(text)
        except (OSError, ValueError):
            pass
    return code


def _selftest(out):
    """After an update: load everything a conversion needs and open Tk once, without showing a window."""
    import h5py  # noqa: F401
    import PIL.Image  # noqa: F401

    engine().preload_engine()
    root = tk.Tk()
    root.withdraw()
    root.update_idletasks()
    root.destroy()
    app_update.write_selftest_result(out, app_update.CONVERTER, __version__)
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--input" in argv:
        return run_headless(argv)
    if argv[:1] == [app_update.SELFTEST_FLAG] and len(argv) > 1:
        return _selftest(argv[1])
    if not app_update.acquire_instance_lock(app_update.CONVERTER):
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(APP_NAME, f"{APP_NAME} is already open.", parent=root)
        root.destroy()
        return 0
    # Must run before Tk root exists so the taskbar groups under our icon, not pythonw.exe.
    set_app_user_model_id()
    enable_dpi_awareness()
    try:
        DEFAULT_OUTPUT.mkdir(parents=True, exist_ok=True)
        DEFAULT_INPUT_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    app = IQConverterGUI()
    app.after(300, app._start_updates)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
