"""Keybinding editor GUI (``macropad edit``).

All config logic lives in :mod:`editor_model`; this module is only widgets.
Saving writes config.yaml and the running daemon hot-reloads it.
"""

from __future__ import annotations

import copy
import logging
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QKeyEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QCompleter, QDialog, QDialogButtonBox,
    QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy, QSpinBox, QSplitter,
    QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from .config import ConfigError
from .control import learn_stream, send_command
from .editor_model import (
    ACTION_TYPES, TRIGGER_KINDS, ConfigModel, Trigger, action_to_form, describe_action,
    form_to_action, make_trigger,
)
from .hud import grid_from_layout
from .keys import KNOWN_KEYS, cap, parse_input_key

log = logging.getLogger(__name__)

ACCENT = QColor("#7c4dff")
INHERITED = QColor("#4a3f6b")
KEY_BG = QColor("#2b2b33")
KEY_FG = QColor("#e8e8ee")
MUTED = QColor("#9a9aa8")


# --------------------------------------------------------------------------
# Device key capture (through the running daemon)
# --------------------------------------------------------------------------

class DeviceCapture(QObject):
    """Streams keys pressed on the macro device while active. Keys are swallowed by the daemon."""

    key = Signal(str)
    failed = Signal(str)
    stopped = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stop: threading.Event | None = None

    @property
    def active(self) -> bool:
        return self._stop is not None

    def start(self) -> None:
        if self._stop is not None:
            return
        stop = self._stop = threading.Event()

        def run():
            try:
                for k in learn_stream(stop):
                    self.key.emit(k)
            except OSError:
                if not stop.is_set():
                    self.failed.emit("macropad isn't running, so keys can't be captured from the "
                                     "device. Start it from the Start menu/autostart, or click keys "
                                     "on the picture instead.")
            finally:
                self.stopped.emit()

        threading.Thread(target=run, name="macropad-learn", daemon=True).start()

    def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
            self._stop = None


# --------------------------------------------------------------------------
# Keyboard picture
# --------------------------------------------------------------------------

class KeyboardView(QWidget):
    """Clickable picture of the device. Ctrl/Shift-click selects several keys (for chords)."""

    selectionChanged = Signal()
    keyActivated = Signal(str)          # double click

    GAP = 5

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cells: list[tuple[str, int, int, int, int]] = []
        self.cols = self.rows = 1
        self.selected: list[str] = []
        self.info: dict[str, tuple[list[str], bool]] = {}   # key -> (lines, own)
        self.hud_key = ""
        self.flash_key: str | None = None
        self.setMinimumHeight(220)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)

    def set_layout(self, layout) -> None:
        self.cells = grid_from_layout(layout)
        self.cols = max((x + w for _, x, _, w, _ in self.cells), default=1)
        self.rows = max((y + h for _, _, y, _, h in self.cells), default=1)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(self.cols * 64, self.rows * 64)

    def _geometry(self):
        unit = min((self.width() - 8) / self.cols, (self.height() - 8) / self.rows)
        ox = (self.width() - unit * self.cols) / 2
        oy = (self.height() - unit * self.rows) / 2
        return unit, ox, oy

    def _rect(self, x, y, w, h) -> QRectF:
        unit, ox, oy = self._geometry()
        g = self.GAP / 2
        return QRectF(ox + x * unit + g, oy + y * unit + g, w * unit - 2 * g, h * unit - 2 * g)

    def key_at(self, pos) -> str | None:
        for key, x, y, w, h in self.cells:
            if self._rect(x, y, w, h).contains(pos):
                return key
        return None

    def mousePressEvent(self, e):
        key = self.key_at(e.position())
        if key is None:
            return
        multi = e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier | Qt.MetaModifier)
        if multi:
            if key in self.selected:
                self.selected.remove(key)
            else:
                self.selected.append(key)
        else:
            self.selected = [key]
        self.update()
        self.selectionChanged.emit()

    def mouseDoubleClickEvent(self, e):
        key = self.key_at(e.position())
        if key:
            self.keyActivated.emit(key)

    def mouseMoveEvent(self, e):
        key = self.key_at(e.position())
        if key and key in self.info and self.info[key][0]:
            self.setToolTip(f"{cap(key)}\n" + "\n".join(self.info[key][0]))
        else:
            self.setToolTip(cap(key) if key else "")

    def select(self, keys: list[str], add: bool = False) -> None:
        if add:
            for k in keys:
                if k not in self.selected:
                    self.selected.append(k)
        else:
            self.selected = list(keys)
        self.update()
        self.selectionChanged.emit()

    def flash(self, key: str) -> None:
        self.flash_key = key
        self.update()
        QTimer.singleShot(350, lambda: (setattr(self, "flash_key", None), self.update()))

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        unit, _, _ = self._geometry()
        cap_font = QFont()
        cap_font.setPixelSize(max(9, int(unit * 0.2)))
        cap_font.setBold(True)
        small = QFont()
        small.setPixelSize(max(8, int(unit * 0.15)))
        for key, x, y, w, h in self.cells:
            r = self._rect(x, y, w, h)
            lines, own = self.info.get(key, ([], False))
            bg = KEY_BG
            if lines:
                bg = ACCENT if own else INHERITED
            if key == self.hud_key:
                bg = QColor("#1f6f5c")
            if key == self.flash_key:
                bg = QColor("#ffb300")
            p.setPen(Qt.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(r, 6, 6)
            if key in self.selected:
                p.setPen(QPen(QColor("white"), 2.5))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 6, 6)
            inner = r.adjusted(5, 3, -5, -3)
            p.setPen(KEY_FG)
            p.setFont(cap_font)
            p.drawText(inner, Qt.AlignLeft | Qt.AlignTop, cap(key))
            text = "HUD key" if key == self.hud_key and not lines else "\n".join(lines[:2])
            if text:
                p.setFont(small)
                fm = QFontMetrics(small)
                body = inner.adjusted(0, QFontMetrics(cap_font).height(), 0, 0)
                elided = "\n".join(fm.elidedText(t, Qt.ElideRight, int(body.width()))
                                   for t in text.split("\n"))
                p.setPen(QColor("#f0eaff") if lines else MUTED)
                p.drawText(body, Qt.AlignLeft | Qt.AlignTop | Qt.TextWrapAnywhere, elided)
        p.end()


# --------------------------------------------------------------------------
# Recording an output shortcut from the computer's keyboard
# --------------------------------------------------------------------------

_QT_KEYS = {
    Qt.Key_Return: "enter", Qt.Key_Enter: "enter", Qt.Key_Escape: "esc", Qt.Key_Tab: "tab",
    Qt.Key_Backtab: "tab", Qt.Key_Space: "space", Qt.Key_Backspace: "backspace",
    Qt.Key_Delete: "delete", Qt.Key_Insert: "insert", Qt.Key_Home: "home", Qt.Key_End: "end",
    Qt.Key_PageUp: "pageup", Qt.Key_PageDown: "pagedown", Qt.Key_Left: "left",
    Qt.Key_Right: "right", Qt.Key_Up: "up", Qt.Key_Down: "down", Qt.Key_CapsLock: "capslock",
    Qt.Key_Print: "printscreen", Qt.Key_Pause: "pause", Qt.Key_Menu: "menu",
    Qt.Key_NumLock: "numlock", Qt.Key_ScrollLock: "scrolllock", Qt.Key_Minus: "minus",
    Qt.Key_Equal: "equal", Qt.Key_BracketLeft: "leftbracket", Qt.Key_BracketRight: "rightbracket",
    Qt.Key_Semicolon: "semicolon", Qt.Key_Apostrophe: "quote", Qt.Key_QuoteLeft: "grave",
    Qt.Key_Backslash: "backslash", Qt.Key_Comma: "comma", Qt.Key_Period: "period",
    Qt.Key_Slash: "slash", Qt.Key_VolumeMute: "mute", Qt.Key_VolumeUp: "volumeup",
    Qt.Key_VolumeDown: "volumedown", Qt.Key_MediaPlay: "playpause",
    Qt.Key_MediaTogglePlayPause: "playpause", Qt.Key_MediaNext: "nexttrack",
    Qt.Key_MediaPrevious: "prevtrack", Qt.Key_MediaStop: "stop",
}
_MOD_KEYS = {Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta, Qt.Key_AltGr}
# Windows virtual-key fallback for shifted/layout-specific characters (e.g. Italian layout).
_VK = {**{0x30 + i: str(i) for i in range(10)}, **{0x41 + i: chr(ord("a") + i) for i in range(26)},
       0xBA: "semicolon", 0xBB: "equal", 0xBC: "comma", 0xBD: "minus", 0xBE: "period",
       0xBF: "slash", 0xC0: "grave", 0xDB: "leftbracket", 0xDC: "backslash",
       0xDD: "rightbracket", 0xDE: "quote", 0xE2: "iso102"}


def combo_from_event(e: QKeyEvent) -> str | None:
    k = e.key()
    if k in _MOD_KEYS:
        return None
    name = None
    if sys.platform == "win32" and e.nativeVirtualKey() in _VK:
        name = _VK[e.nativeVirtualKey()]
    elif Qt.Key_A <= k <= Qt.Key_Z:
        name = chr(ord("a") + k - Qt.Key_A)
    elif Qt.Key_0 <= k <= Qt.Key_9:
        name = chr(ord("0") + k - Qt.Key_0)
    elif Qt.Key_F1 <= k <= Qt.Key_F24:
        name = f"f{k - Qt.Key_F1 + 1}"
    if name is None:
        name = _QT_KEYS.get(k)
    if name is None:
        return None
    m = e.modifiers()
    mods = []
    if sys.platform == "darwin":       # Qt swaps these on macOS
        if m & Qt.MetaModifier:
            mods.append("ctrl")
        if m & Qt.ControlModifier:
            mods.append("cmd")
    else:
        if m & Qt.ControlModifier:
            mods.append("ctrl")
        if m & Qt.MetaModifier:
            mods.append("win")
    if m & Qt.AltModifier:
        mods.append("alt")
    if m & Qt.ShiftModifier:
        mods.append("shift")
    return "+".join([*mods, name])


class ShortcutEdit(QLineEdit):
    """Line edit with a record mode: the next shortcut pressed is appended."""

    recordingChanged = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.recording = False
        self.setPlaceholderText("e.g. ctrl+shift+t   (several in a row: ctrl+k ctrl+s)")

    def set_recording(self, on: bool) -> None:
        self.recording = on
        self.setFocus()
        self.recordingChanged.emit(on)

    def keyPressEvent(self, e: QKeyEvent):
        if not self.recording:
            return super().keyPressEvent(e)
        combo = combo_from_event(e)
        if combo is None:
            return
        cur = self.text().strip()
        self.setText(f"{cur} {combo}".strip())
        self.set_recording(False)

    def focusOutEvent(self, e):
        if self.recording:
            self.set_recording(False)
        super().focusOutEvent(e)


class PageStack(QWidget):
    """Like QStackedWidget, but only the visible page takes up space."""

    currentChanged = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._pages: list[QWidget] = []
        self._index = -1

    def addWidget(self, w: QWidget) -> None:
        self._pages.append(w)
        self._lay.addWidget(w)
        w.setVisible(len(self._pages) == 1)
        if self._index < 0:
            self._index = 0

    def count(self) -> int:
        return len(self._pages)

    def currentIndex(self) -> int:
        return self._index

    def setCurrentIndex(self, i: int) -> None:
        for j, w in enumerate(self._pages):
            w.setVisible(j == i)
        if i != self._index:
            self._index = i
            self.currentChanged.emit(i)


# --------------------------------------------------------------------------
# Binding dialog
# --------------------------------------------------------------------------

class BindingDialog(QDialog):
    def __init__(self, model: ConfigModel, profile: str, capture: DeviceCapture,
                 trigger: Trigger | None = None, spec: Any = None,
                 keys: list[str] | None = None, parent=None):
        super().__init__(parent)
        self.model, self.profile, self.capture = model, profile, capture
        self.original = trigger
        self.result_trigger: Trigger | None = None
        self.result_spec: Any = None
        self.setWindowTitle("Edit binding" if trigger else "New binding")
        self.setMinimumWidth(520)

        form = QFormLayout()
        # --- trigger
        self.kind = QComboBox()
        for k, label in TRIGGER_KINDS.items():
            if k == "layer":
                label = f"While {cap(model.hud_key)} is held"
            self.kind.addItem(label, k)
        self.keys = QLineEdit()
        self.keys.setPlaceholderText("key name, e.g. F1   (chord: q + w)")
        names = sorted({cap(k) for k in KNOWN_KEYS} | set(KNOWN_KEYS))
        comp = QCompleter(names, self.keys)
        comp.setCaseSensitivity(Qt.CaseInsensitive)
        self.keys.setCompleter(comp)
        self.capture_btn = QPushButton("Press on device")
        self.capture_btn.setCheckable(True)
        self.capture_btn.setToolTip("Press the key(s) on the macro keyboard to fill this in")
        self.capture_btn.toggled.connect(self._toggle_capture)
        krow = QHBoxLayout()
        krow.addWidget(self.keys, 1)
        krow.addWidget(self.capture_btn)
        self.kind_help = QLabel()
        self.kind_help.setWordWrap(True)
        self.kind_help.setStyleSheet("color: gray")
        form.addRow("When", self.kind)
        form.addRow("Key(s)", krow)
        form.addRow("", self.kind_help)

        # --- action
        self.atype = QComboBox()
        for k, label in ACTION_TYPES.items():
            self.atype.addItem(label, k)
        self.stack = PageStack()
        self.pages: dict[str, dict[str, QWidget]] = {}
        self._build_pages(model)
        self.atype.currentIndexChanged.connect(
            lambda: self.stack.setCurrentIndex(self.atype.currentIndex()))
        self.stack.currentChanged.connect(self._fit_page)
        self.label = QLineEdit()
        self.label.setPlaceholderText("optional text shown on the HUD")
        form.addRow("Do", self.atype)
        form.addRow("", self.stack)
        form.addRow("HUD label", self.label)

        self.warning = QLabel()
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet("color: #e0a000")
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(self.warning)
        lay.addWidget(buttons)

        self.kind.currentIndexChanged.connect(self._update_hints)
        self.keys.textChanged.connect(self._update_hints)
        capture.key.connect(self._captured)

        # --- initial values
        if trigger:
            self.kind.setCurrentIndex(list(TRIGGER_KINDS).index(trigger.kind))
            self.keys.setText(" + ".join(cap(k) for k in trigger.keys))
        elif keys:
            self.kind.setCurrentIndex(list(TRIGGER_KINDS).index("chord" if len(keys) > 1 else "tap"))
            self.keys.setText(" + ".join(cap(k) for k in keys))
        f = action_to_form(spec) if spec is not None or trigger else {"type": "keys", "value": "", "label": ""}
        self._load_form(f)
        self._fit_page(self.stack.currentIndex())
        self._update_hints()

    # pages ----------------------------------------------------------------

    def _build_pages(self, model: ConfigModel) -> None:
        def page(name: str, *rows: tuple[str, QWidget], help: str = "") -> None:
            w = QWidget()
            fl = QFormLayout(w)
            fl.setContentsMargins(0, 0, 0, 0)
            widgets = {}
            for key, widget in rows:
                widgets[key] = widget
                fl.addRow(widget)
            if help:
                h = QLabel(help)
                h.setWordWrap(True)
                h.setStyleSheet("color: gray")
                fl.addRow(h)
            self.pages[name] = widgets
            self.stack.addWidget(w)

        rec_row = QWidget()
        rl = QHBoxLayout(rec_row)
        rl.setContentsMargins(0, 0, 0, 0)
        self.shortcut = ShortcutEdit()
        rec = QPushButton("Record")
        rec.setToolTip("Click, then press the shortcut on your normal keyboard")
        rec.clicked.connect(lambda: self.shortcut.set_recording(True))
        self.shortcut.recordingChanged.connect(
            lambda on: rec.setText("Press a shortcut…" if on else "Record"))
        clear = QToolButton()
        clear.setText("✕")
        clear.clicked.connect(self.shortcut.clear)
        rl.addWidget(self.shortcut, 1)
        rl.addWidget(rec)
        rl.addWidget(clear)
        page("keys", ("row", rec_row),
             help="Keys are sent to the focused app. Modifiers: ctrl shift alt win/cmd. "
                  "\"mod\" means cmd on macOS and ctrl elsewhere.")
        self.pages["keys"] = {"value": self.shortcut}

        text = QPlainTextEdit()
        text.setPlaceholderText("Text to type")
        text.setFixedHeight(90)
        page("type", ("value", text))

        shell = QLineEdit()
        shell.setPlaceholderText('e.g. start "" "C:\\Program Files\\App\\app.exe"   or   code .')
        wait = QCheckBox("Wait for it to finish before the next action")
        page("shell", ("value", shell), ("wait", wait),
             help="Runs in the background, without a console window.")

        py = QLineEdit()
        py.setPlaceholderText("module:function, e.g. demo_macros:hello")
        page("python", ("value", py), help="Called with a MacroContext argument.")

        method = QComboBox()
        method.addItems(["GET", "POST", "PUT", "PATCH", "DELETE"])
        url = QLineEdit()
        url.setPlaceholderText("https://…")
        page("http", ("method", method), ("value", url))

        prof = QComboBox()
        prof.addItem("(automatic — follow the focused app)", "")
        for n in model.profile_names():
            prof.addItem(n, n)
        page("profile", ("value", prof), help="Locks the macropad to this profile until switched back.")

        page("none", help="The key does nothing (it no longer types either).")

        y = QPlainTextEdit()
        f = QFont("Consolas" if sys.platform == "win32" else "Menlo")
        f.setStyleHint(QFont.Monospace)
        y.setFont(f)
        y.setFixedHeight(120)
        page("yaml", ("value", y), help="Any action the config file supports, e.g. a list of steps.")

    def _fit_page(self, index: int) -> None:
        QTimer.singleShot(0, lambda: self.resize(self.width(), self.sizeHint().height()))

    def _load_form(self, f: dict) -> None:
        t = f["type"]
        self.atype.setCurrentIndex(list(ACTION_TYPES).index(t))
        self.stack.setCurrentIndex(list(ACTION_TYPES).index(t))
        w = self.pages[t]
        v = f.get("value", "")
        if "value" in w:
            widget = w["value"]
            if isinstance(widget, QPlainTextEdit):
                widget.setPlainText(v)
            elif isinstance(widget, QComboBox):
                i = widget.findData(v)
                widget.setCurrentIndex(max(i, 0))
            else:
                widget.setText(v)
        if "wait" in w:
            w["wait"].setChecked(bool(f.get("wait")))
        if "method" in w:
            w["method"].setCurrentText(f.get("method", "GET"))
        self.label.setText(f.get("label", ""))

    def _read_form(self) -> dict:
        t = self.atype.currentData()
        w = self.pages[t]
        f: dict = {"type": t, "label": self.label.text()}
        if "value" in w:
            widget = w["value"]
            if isinstance(widget, QPlainTextEdit):
                f["value"] = widget.toPlainText()
            elif isinstance(widget, QComboBox):
                f["value"] = widget.currentData()
            else:
                f["value"] = widget.text()
        if "wait" in w:
            f["wait"] = w["wait"].isChecked()
        if "method" in w:
            f["method"] = w["method"].currentText()
        return f

    # trigger ----------------------------------------------------------------

    def _parse_keys(self) -> list[str]:
        raw = [p.strip() for p in self.keys.text().replace(",", "+").split("+")]
        return [parse_input_key(p, self.model.kind) for p in raw if p]

    def _toggle_capture(self, on: bool) -> None:
        if on:
            if self.kind.currentData() != "chord":
                self.keys.clear()
            self._captured_any = False
            self.capture.start()
            self.capture_btn.setText("Listening… (click to stop)")
        else:
            self.capture.stop()
            self.capture_btn.setText("Press on device")

    def _captured(self, key: str) -> None:
        if not self.capture_btn.isChecked():
            return
        if self.kind.currentData() == "chord":
            if not self._captured_any:
                self.keys.clear()
            self._captured_any = True
            cur = [p.strip() for p in self.keys.text().split("+") if p.strip()]
            if cap(key) not in cur:
                cur.append(cap(key))
            self.keys.setText(" + ".join(cur))
            if len(cur) >= 2:
                self.kind_help.setText("Keep pressing keys to add them, click the button when done.")
        else:
            self.keys.setText(cap(key))
            self.capture_btn.setChecked(False)

    def _update_hints(self) -> None:
        kind = self.kind.currentData()
        hud = cap(self.model.hud_key)
        self.kind_help.setText({
            "tap": "Press and release the key. It stops typing its normal character.",
            "hold": f"Keep the key down for {self.model.timing('hold_ms', 300)} ms. "
                    "A short press still does the key's tap binding (or types normally).",
            "layer": f"Hold {hud} and press the key (the HUD appears). The key types normally otherwise.",
            "chord": f"Press the keys together (within {self.model.timing('chord_ms', 60)} ms). "
                     "Pressed alone they still work as usual.",
        }[kind])
        warn = ""
        try:
            keys = self._parse_keys()
            t = make_trigger(kind, keys) if keys else None
        except ValueError as e:
            t = None
            warn = str(e)
        if t is not None:
            if self.model.hud_key in t.keys and kind != "layer":
                warn = f"{hud} is the HUD key; binding it here may not work as expected."
            own = self.model.own_bindings(self.profile)
            if t in own and t != self.original:
                warn = f"Replaces the existing binding: {describe_action(own[t])}"
            elif kind == "tap" and t.keys[0] in KNOWN_KEYS and len(t.keys[0]) == 1:
                warn = warn or f"The {t.keys[0]} key will no longer type '{t.keys[0].lower()}' on the macro keyboard."
        self.warning.setText(warn)

    def _accept(self) -> None:
        try:
            keys = self._parse_keys()
            if not keys:
                raise ValueError("choose the key(s) that trigger this binding")
            trigger = make_trigger(self.kind.currentData(), keys)
            spec = form_to_action(self._read_form())
        except ValueError as e:
            QMessageBox.warning(self, "Binding", str(e))
            return
        snapshot = copy.deepcopy(self.model.data)
        dirty = self.model.dirty
        self.model.set_binding(self.profile, trigger, spec, replacing=self.original)
        err = self.model.validate()
        self.model.data, self.model.dirty = snapshot, dirty
        if err:
            QMessageBox.warning(self, "Binding", err)
            return
        self.result_trigger, self.result_spec = trigger, spec
        self.accept()

    def done(self, r):
        self.capture.stop()
        try:
            self.capture.key.disconnect(self._captured)
        except (RuntimeError, TypeError):
            pass
        super().done(r)


# --------------------------------------------------------------------------
# Small dialogs
# --------------------------------------------------------------------------

class MatchDialog(QDialog):
    def __init__(self, model: ConfigModel, profile: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"When is “{profile}” active?")
        self.setMinimumWidth(480)
        m = model.match(profile)
        self.apps = QLineEdit(", ".join(m["app"]))
        self.apps.setPlaceholderText("e.g. code, chrome, photoshop")
        self.title = QLineEdit(m["title"])
        self.title.setPlaceholderText("regular expression, e.g. YouTube|Netflix")
        self.procs = QLineEdit(", ".join(m["process_running"]))
        self.procs.setPlaceholderText("e.g. obs64")
        current = QLabel()
        current.setStyleSheet("color: gray")
        try:
            from .platforms import create_probe
            w = create_probe().active()
            current.setText(f"Tip: run `macropad window` to see names. "
                            f"This window right now: app={w.app!r}")
        except Exception:
            current.setText("Tip: run `macropad window` in a terminal to see the focused app's name.")
        current.setWordWrap(True)
        form = QFormLayout()
        form.addRow("Focused app is one of", self.apps)
        form.addRow("…and window title matches", self.title)
        form.addRow("…and one of these is running", self.procs)
        info = QLabel("Leave everything empty for a profile that is only selected manually "
                      "(with a “Switch profile” binding). The first matching profile wins.")
        info.setWordWrap(True)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(current)
        lay.addWidget(info)
        lay.addWidget(bb)

    def values(self):
        split = lambda s: [x.strip() for x in s.split(",") if x.strip()]  # noqa: E731
        return split(self.apps.text()), self.title.text().strip(), split(self.procs.text())


class SettingsDialog(QDialog):
    def __init__(self, model: ConfigModel, capture: DeviceCapture, parent=None):
        super().__init__(parent)
        self.model, self.capture = model, capture
        self.setWindowTitle("Settings")
        self.hud = QLineEdit(cap(model.hud_key))
        names = sorted({cap(k) for k in KNOWN_KEYS})
        c = QCompleter(names, self.hud)
        c.setCaseSensitivity(Qt.CaseInsensitive)
        self.hud.setCompleter(c)
        learn = QPushButton("Press on device")
        learn.setCheckable(True)
        learn.toggled.connect(lambda on: capture.start() if on else capture.stop())
        self._learn = learn
        capture.key.connect(self._captured)
        row = QHBoxLayout()
        row.addWidget(self.hud, 1)
        row.addWidget(learn)
        self.hold = QSpinBox()
        self.hold.setRange(100, 2000)
        self.hold.setSuffix(" ms")
        self.hold.setValue(model.timing("hold_ms", 300))
        self.chord = QSpinBox()
        self.chord.setRange(10, 500)
        self.chord.setSuffix(" ms")
        self.chord.setValue(model.timing("chord_ms", 60))
        self.passthrough = QCheckBox("Keys without a binding type normally")
        self.passthrough.setChecked(model.passthrough)
        form = QFormLayout()
        form.addRow("HUD key (hold to show the overlay)", row)
        form.addRow("Hold time", self.hold)
        form.addRow("Chord window", self.chord)
        form.addRow("", self.passthrough)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(bb)

    def _captured(self, key: str) -> None:
        if self._learn.isChecked():
            self.hud.setText(cap(key))
            self._learn.setChecked(False)

    def _accept(self):
        try:
            key = parse_input_key(self.hud.text().strip(), self.model.kind)
        except ValueError as e:
            QMessageBox.warning(self, "Settings", str(e))
            return
        self.model.set_hud_key(key)
        if self.hold.value() != self.model.timing("hold_ms", 300):
            self.model.set_timing("hold_ms", self.hold.value())
        if self.chord.value() != self.model.timing("chord_ms", 60):
            self.model.set_timing("chord_ms", self.chord.value())
        if self.passthrough.isChecked() != self.model.passthrough:
            self.model.set_passthrough(self.passthrough.isChecked())
        self.accept()

    def done(self, r):
        self.capture.stop()
        try:
            self.capture.key.disconnect(self._captured)
        except (RuntimeError, TypeError):
            pass
        super().done(r)


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------

class EditorWindow(QMainWindow):
    def __init__(self, path: Path):
        super().__init__()
        self.path = path
        self.model = ConfigModel(path)
        self.capture = DeviceCapture(self)
        self.capture.failed.connect(self._capture_failed)
        self.capture.key.connect(self._device_key)
        self.setWindowTitle("macropad — keybindings")
        self.resize(1180, 780)

        # --- profile bar
        self.profile = QComboBox()
        self.profile.setMinimumWidth(180)
        self.profile.currentIndexChanged.connect(self.refresh)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Profile:"))
        bar.addWidget(self.profile)
        for text, fn in (("New…", self.new_profile), ("Duplicate…", self.dup_profile),
                         ("Rename…", self.rename_profile), ("Delete", self.delete_profile),
                         ("When active…", self.edit_match)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            bar.addWidget(b)
            if text == "Delete":
                self.delete_btn = b
            if text == "Rename…":
                self.rename_btn = b
            if text == "When active…":
                self.match_btn = b
        bar.addStretch(1)
        settings = QPushButton("Settings…")
        settings.clicked.connect(self.edit_settings)
        bar.addWidget(settings)
        self.profile_info = QLabel()
        self.profile_info.setStyleSheet("color: gray")

        # --- keyboard
        self.keyboard = KeyboardView()
        self.keyboard.selectionChanged.connect(self._fill_table)
        self.keyboard.keyActivated.connect(lambda k: self.add_binding([k]))
        kb_bar = QHBoxLayout()
        self.find_btn = QPushButton("Find key on device")
        self.find_btn.setCheckable(True)
        self.find_btn.setToolTip("Press keys on the macro keyboard to select them here")
        self.find_btn.toggled.connect(self._toggle_find)
        legend = QLabel("<span style='color:#7c4dff'>■</span> bound in this profile &nbsp; "
                        "<span style='color:#7a6bab'>■</span> inherited from parent &nbsp; "
                        "<span style='color:#1f6f5c'>■</span> HUD key &nbsp; ▲ = while HUD key held &nbsp; "
                        "Click a key to see/edit it • Ctrl+click several keys for a chord • "
                        "double-click to add")
        legend.setStyleSheet("color: gray")
        legend.setWordWrap(True)
        kb_bar.addWidget(legend, 1)
        kb_bar.addWidget(self.find_btn)

        # --- table
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Trigger", "Action", "Defined in"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.doubleClicked.connect(self.edit_binding)
        self.table_title = QLabel()
        f = self.table_title.font()
        f.setBold(True)
        self.table_title.setFont(f)
        self.show_all = QCheckBox("Show all bindings")
        self.show_all.toggled.connect(self._fill_table)
        tb = QHBoxLayout()
        tb.addWidget(self.table_title, 1)
        tb.addWidget(self.show_all)
        btns = QHBoxLayout()
        for text, fn in (("Add binding…", lambda: self.add_binding(self.keyboard.selected)),
                         ("Edit…", self.edit_binding), ("Delete", self.delete_binding)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            btns.addWidget(b)
        btns.addStretch(1)

        # --- footer
        self.status = QLabel()
        self.pause_btn = QPushButton("Pause macros")
        self.pause_btn.setCheckable(True)
        self.pause_btn.toggled.connect(self._toggle_pause)
        self.revert_btn = QPushButton("Revert")
        self.revert_btn.clicked.connect(self.revert)
        self.save_btn = QPushButton("Save")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self.save)
        self.save_btn.setStyleSheet("QPushButton:enabled { background: #7c4dff; color: white; "
                                    "padding: 6px 18px; border-radius: 4px; }")
        footer = QHBoxLayout()
        footer.addWidget(self.status, 1)
        footer.addWidget(self.pause_btn)
        footer.addWidget(self.revert_btn)
        footer.addWidget(self.save_btn)

        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(self.keyboard, 1)
        tl.addLayout(kb_bar)
        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addLayout(tb)
        bl.addWidget(self.table, 1)
        bl.addLayout(btns)
        split = QSplitter(Qt.Vertical)
        split.addWidget(top)
        split.addWidget(bottom)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.addLayout(bar)
        lay.addWidget(self.profile_info)
        lay.addWidget(split, 1)
        lay.addLayout(footer)
        self.setCentralWidget(central)

        self._rows: list[tuple[Trigger, Any, str]] = []
        self._fill_profiles()
        self.refresh()
        self._daemon_timer = QTimer(self)
        self._daemon_timer.timeout.connect(self._poll_daemon)
        self._daemon_timer.start(2000)
        self._poll_daemon()

    # --- helpers -------------------------------------------------------------

    @property
    def current(self) -> str:
        return self.profile.currentData() or "default"

    def _fill_profiles(self, select: str | None = None) -> None:
        select = select or self.profile.currentData() or "default"
        self.profile.blockSignals(True)
        self.profile.clear()
        for n in self.model.profile_names():
            parent = self.model.parent(n)
            label = n if parent in (None, "default") else f"{n}  (extends {parent})"
            self.profile.addItem(label, n)
        i = self.profile.findData(select)
        self.profile.setCurrentIndex(max(i, 0))
        self.profile.blockSignals(False)

    def _changed(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        name = self.current
        m = self.model.match(name)
        parts = []
        if m["app"]:
            parts.append("app is " + " / ".join(m["app"]))
        if m["title"]:
            parts.append(f"title matches /{m['title']}/")
        if m["process_running"]:
            parts.append(" / ".join(m["process_running"]) + " running")
        if name == "default":
            info = "Used when no other profile matches. Other profiles inherit its bindings."
        else:
            info = ("Active when " + " and ".join(parts)) if parts else "Only selected manually (no match rules)."
            info += f"  Inherits from: {self.model.parent(name)}."
        self.profile_info.setText(info)
        self.delete_btn.setEnabled(name != "default")
        self.rename_btn.setEnabled(name != "default")
        self.match_btn.setEnabled(name != "default")

        hud = self.model.hud_key
        self.keyboard.hud_key = hud
        self.keyboard.set_layout(self.model.layout())
        info_map: dict[str, tuple[list[str], bool]] = {}
        for t, (spec, src) in self.model.effective_bindings(name).items():
            text = describe_action(spec)
            prefix = {"tap": "", "hold": "hold: ", "layer": "▲ ",
                      "chord": "chord " + "+".join(cap(k) for k in t.keys) + ": "}[t.kind]
            for k in t.keys:
                lines, own = info_map.get(k, ([], False))
                lines.append(prefix + text)
                info_map[k] = (lines, own or src == name)
        self.keyboard.info = info_map
        self.keyboard.update()
        self._fill_table()
        self._update_status()

    def _fill_table(self) -> None:
        name = self.current
        sel = self.keyboard.selected
        eff = self.model.effective_bindings(name)
        hud = self.model.hud_key
        if self.show_all.isChecked() or not sel:
            rows = list(eff.items())
            self.table_title.setText(f"All bindings in “{name}”" if self.show_all.isChecked() or not sel
                                     else "")
            if not sel and not self.show_all.isChecked():
                self.table_title.setText(f"All bindings in “{name}” — click a key above to filter")
        else:
            rows = [(t, v) for t, v in eff.items() if any(t.involves(k) for k in sel)]
            self.table_title.setText("Bindings for " + " + ".join(cap(k) for k in sel))
        order = {"tap": 0, "hold": 1, "layer": 2, "chord": 3}
        rows.sort(key=lambda tv: (order[tv[0].kind], tv[0].keys))
        self._rows = [(t, spec, src) for t, (spec, src) in rows]
        self.table.setRowCount(len(self._rows))
        for r, (t, spec, src) in enumerate(self._rows):
            items = [QTableWidgetItem(t.describe(hud)), QTableWidgetItem(describe_action(spec)),
                     QTableWidgetItem(src if src == name else f"{src} (inherited)")]
            if src != name:
                for it in items:
                    it.setForeground(MUTED)
            for c, it in enumerate(items):
                self.table.setItem(r, c, it)

    def _update_status(self) -> None:
        dirty = self.model.dirty
        self.save_btn.setEnabled(dirty)
        self.revert_btn.setEnabled(dirty)
        self.setWindowTitle(("● " if dirty else "") + "macropad — keybindings")

    def _selected_row(self) -> tuple[Trigger, Any, str] | None:
        r = self.table.currentRow()
        if 0 <= r < len(self._rows):
            return self._rows[r]
        return None

    # --- bindings ------------------------------------------------------------

    def add_binding(self, keys: list[str] | None = None) -> None:
        d = BindingDialog(self.model, self.current, self.capture, keys=list(keys or []), parent=self)
        if d.exec() == QDialog.Accepted:
            self.model.set_binding(self.current, d.result_trigger, d.result_spec)
            self._changed()

    def edit_binding(self, *_):
        row = self._selected_row()
        if row is None:
            return
        t, spec, src = row
        inherited = src != self.current
        d = BindingDialog(self.model, self.current, self.capture,
                          trigger=None if inherited else t, spec=spec,
                          keys=list(t.keys), parent=self)
        if inherited:
            d.kind.setCurrentIndex(list(TRIGGER_KINDS).index(t.kind))
            d.setWindowTitle(f"Override “{src}” binding in “{self.current}”")
        if d.exec() == QDialog.Accepted:
            self.model.set_binding(self.current, d.result_trigger, d.result_spec,
                                   replacing=None if inherited else t)
            self._changed()

    def delete_binding(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        t, spec, src = row
        if src != self.current:
            ans = QMessageBox.question(
                self, "Inherited binding",
                f"“{t.describe(self.model.hud_key)}” comes from the “{src}” profile.\n\n"
                f"Block it in “{self.current}” only (the key will do nothing here)?\n"
                f"To remove it everywhere, switch to “{src}” and delete it there.")
            if ans == QMessageBox.Yes:
                self.model.set_binding(self.current, t, {"none": None})
                self._changed()
            return
        self.model.remove_binding(self.current, t)
        self._changed()

    # --- profiles ------------------------------------------------------------

    def _ask_name(self, title: str, text: str = "") -> str | None:
        name, ok = QInputDialog.getText(self, title, "Profile name:", text=text)
        name = name.strip()
        if not ok or not name:
            return None
        return name

    def new_profile(self) -> None:
        name = self._ask_name("New profile")
        if name:
            try:
                self.model.add_profile(name)
            except ValueError as e:
                QMessageBox.warning(self, "Profile", str(e))
                return
            self._fill_profiles(name)
            self.refresh()
            if QMessageBox.question(self, "New profile",
                                    f"Should “{name}” switch on automatically for an app?") == QMessageBox.Yes:
                self.edit_match()

    def dup_profile(self) -> None:
        name = self._ask_name("Duplicate profile", f"{self.current} copy")
        if name:
            try:
                self.model.add_profile(name, copy_from=self.current)
            except ValueError as e:
                QMessageBox.warning(self, "Profile", str(e))
                return
            self._fill_profiles(name)
            self.refresh()

    def rename_profile(self) -> None:
        old = self.current
        name = self._ask_name("Rename profile", old)
        if name and name != old:
            try:
                self.model.rename_profile(old, name)
            except ValueError as e:
                QMessageBox.warning(self, "Profile", str(e))
                return
            self._fill_profiles(name)
            self.refresh()

    def delete_profile(self) -> None:
        name = self.current
        if QMessageBox.question(self, "Delete profile",
                                f"Delete the profile “{name}” and its bindings?") != QMessageBox.Yes:
            return
        try:
            self.model.delete_profile(name)
        except ValueError as e:
            QMessageBox.warning(self, "Profile", str(e))
            return
        self._fill_profiles("default")
        self.refresh()

    def edit_match(self) -> None:
        if self.current == "default":
            return
        d = MatchDialog(self.model, self.current, self)
        if d.exec() == QDialog.Accepted:
            self.model.set_match(self.current, *d.values())
            self.refresh()

    def edit_settings(self) -> None:
        d = SettingsDialog(self.model, self.capture, self)
        if d.exec() == QDialog.Accepted:
            self.refresh()

    # --- device capture in the main window --------------------------------------

    def _toggle_find(self, on: bool) -> None:
        if on:
            self.capture.start()
            self.find_btn.setText("Listening… press keys (click to stop)")
            self._find_first = True
        else:
            self.capture.stop()
            self.find_btn.setText("Find key on device")

    def _device_key(self, key: str) -> None:
        if not self.find_btn.isChecked() or QApplication.activeModalWidget() is not None:
            return
        self.keyboard.flash(key)
        self.keyboard.select([key], add=not self._find_first)
        self._find_first = False

    def _capture_failed(self, msg: str) -> None:
        for b in (self.find_btn,):
            b.blockSignals(True)
            b.setChecked(False)
            b.setText("Find key on device")
            b.blockSignals(False)
        modal = QApplication.activeModalWidget()
        for btn in (modal.findChildren(QPushButton) if modal else []):
            if btn.isCheckable() and btn.isChecked():
                btn.setChecked(False)
        self.capture.stop()
        QMessageBox.information(modal or self, "Capture", msg)

    # --- daemon status ---------------------------------------------------------

    def _poll_daemon(self) -> None:
        reply = send_command("status", timeout=0.5)
        self._daemon_running = reply is not None
        self.find_btn.setEnabled(self._daemon_running or self.find_btn.isChecked())
        self.pause_btn.setEnabled(self._daemon_running)
        paused = bool(reply and reply.startswith("paused"))
        self.pause_btn.blockSignals(True)
        self.pause_btn.setChecked(paused)
        self.pause_btn.setText("Resume macros" if paused else "Pause macros")
        self.pause_btn.blockSignals(False)
        if reply is None:
            state = "macropad is not running — changes apply the next time it starts."
        else:
            state, _, prof = (reply or "running").partition(" ")
            state = (f"macropad is {state}" + (f" (active profile: {prof})" if prof else "")
                     + ". Saved changes apply instantly.")
        if not self.status.property("sticky"):
            self.status.setText(state)
        self._last_state = state

    def _toggle_pause(self, on: bool) -> None:
        send_command("pause" if on else "resume")
        self._poll_daemon()

    def _flash_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setProperty("sticky", True)

        def clear():
            self.status.setProperty("sticky", False)
            self._poll_daemon()
        QTimer.singleShot(4000, clear)

    # --- save ------------------------------------------------------------------

    def save(self) -> bool:
        try:
            self.model.save()
        except ConfigError as e:
            QMessageBox.critical(self, "Can't save", f"The configuration is not valid:\n\n{e}")
            return False
        except OSError as e:
            QMessageBox.critical(self, "Can't save", str(e))
            return False
        self._update_status()
        self._flash_status("✓ Saved. " + ("macropad reloads it automatically."
                                          if getattr(self, "_daemon_running", False)
                                          else "It will be used next time macropad starts."))
        return True

    def revert(self) -> None:
        if QMessageBox.question(self, "Revert", "Discard all unsaved changes?") != QMessageBox.Yes:
            return
        sel = self.current
        self.model = ConfigModel(self.path)
        self._fill_profiles(sel)
        self.refresh()

    def closeEvent(self, e):
        if self.model.dirty:
            ans = QMessageBox.question(self, "Unsaved changes", "Save your changes before closing?",
                                       QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if ans == QMessageBox.Cancel or (ans == QMessageBox.Save and not self.save()):
                e.ignore()
                return
        self.capture.stop()
        e.accept()


def _app_icon() -> QIcon:
    from .__main__ import _tray_icon_pixmap
    return QIcon(_tray_icon_pixmap())


def run_editor(path: Path) -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("macropad")
    app.setStyle("Fusion")
    try:
        app.setWindowIcon(_app_icon())
    except Exception:
        pass
    try:
        w = EditorWindow(path)
    except Exception as e:  # e.g. YAML syntax error from manual edits
        QMessageBox.critical(None, "macropad", f"Can't open {path}:\n\n{e}")
        return 1
    w.show()
    return app.exec()
