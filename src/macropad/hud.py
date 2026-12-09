"""Click-through, always-on-top PySide6 overlay mirroring the physical keypad."""

from __future__ import annotations

import os
import sys

from .config import Config, Profile, WindowInfo
from .keys import cap

if sys.platform.startswith("linux") and os.environ.get("WAYLAND_DISPLAY") and "QT_QPA_PLATFORM" not in os.environ:
    # Wayland compositors ignore always-on-top/positioning for normal windows;
    # XWayland honours them. Fall back to native Wayland if xcb is unavailable.
    os.environ["QT_QPA_PLATFORM"] = "xcb;wayland"

from PySide6.QtCore import QObject, QPoint, QRectF, Qt, Signal, Slot  # noqa: E402
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen  # noqa: E402
from PySide6.QtWidgets import QWidget  # noqa: E402

# Standard 17-key numpad. Each entry: (key, col, row, colspan, rowspan).
DEFAULT_GRID = [
    ("NUMLOCK", 0, 0, 1, 1), ("KP_DIVIDE", 1, 0, 1, 1), ("KP_MULTIPLY", 2, 0, 1, 1), ("KP_MINUS", 3, 0, 1, 1),
    ("KP_7", 0, 1, 1, 1), ("KP_8", 1, 1, 1, 1), ("KP_9", 2, 1, 1, 1), ("KP_PLUS", 3, 1, 1, 2),
    ("KP_4", 0, 2, 1, 1), ("KP_5", 1, 2, 1, 1), ("KP_6", 2, 2, 1, 1),
    ("KP_1", 0, 3, 1, 1), ("KP_2", 1, 3, 1, 1), ("KP_3", 2, 3, 1, 1), ("KP_ENTER", 3, 3, 1, 2),
    ("KP_0", 0, 4, 2, 1), ("KP_DOT", 2, 4, 1, 1),
]


def grid_from_layout(layout) -> list[tuple[str, int, int, int, int]]:
    """Turn ``hud.layout`` rows into grid cells; a key repeated right/below spans cells."""
    cells: dict[str, list[int]] = {}
    for r, row in enumerate(layout):
        for c, key in enumerate(row):
            if key is None:
                continue
            if key in cells:
                x0, y0, x1, y1 = cells[key]
                cells[key] = [min(x0, c), min(y0, r), max(x1, c), max(y1, r)]
            else:
                cells[key] = [c, r, c, r]
    return [(k, x0, y0, x1 - x0 + 1, y1 - y0 + 1) for k, (x0, y0, x1, y1) in cells.items()]


class HudWindow(QWidget):
    CELL = 96
    GAP = 8
    PAD = 16
    HEADER = 44

    def __init__(self, config: Config):
        flags = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.Tool | Qt.WindowType.WindowTransparentForInput
                 | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint)
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.profile: Profile | None = None
        self.window_info: WindowInfo | None = None
        self.pressed: set[str] = set()
        self.apply_config(config)

    # ------------------------------------------------------------ state

    def apply_config(self, config: Config) -> None:
        self.config = config
        h = config.settings.hud
        self.scale = h.scale
        self.accent = QColor(h.accent)
        self.grid = grid_from_layout(h.layout) if h.layout else DEFAULT_GRID
        self.setWindowOpacity(h.opacity)
        self._resize()

    def _resize(self) -> None:
        cols = max(c + w for _, c, _, w, _ in self.grid)
        rows = max(r + hh for _, _, r, _, hh in self.grid)
        chords = len(self.profile.chords) if self.profile else 0
        s = self.scale
        w = self.PAD * 2 + cols * self.CELL + (cols - 1) * self.GAP
        h = self.PAD * 2 + self.HEADER + rows * self.CELL + (rows - 1) * self.GAP
        if chords:
            h += 14 + 22 * ((chords + 1) // 2)
        self.setFixedSize(int(w * s), int(h * s))

    def place(self) -> None:
        screen = QGuiApplication.screenAt(self.cursor().pos()) or QGuiApplication.primaryScreen()
        g = screen.availableGeometry()
        m = self.config.settings.hud.margin
        pos = self.config.settings.hud.position
        x = {"left": g.left() + m, "right": g.right() - self.width() - m}.get(
            pos.split("-")[-1], g.center().x() - self.width() // 2)
        if pos.startswith("top"):
            y = g.top() + m
        elif pos.startswith("bottom"):
            y = g.bottom() - self.height() - m
        else:
            y = g.center().y() - self.height() // 2
        self.move(QPoint(x, y))

    # ---------------------------------------------------------- painting

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self.scale, self.scale)
        W = self.width() / self.scale
        H = self.height() / self.scale

        p.setPen(QPen(QColor(255, 255, 255, 28), 1))
        p.setBrush(QColor(18, 18, 24, 235))
        p.drawRoundedRect(QRectF(0.5, 0.5, W - 1, H - 1), 18, 18)

        prof = self.profile
        hud_key = self.config.settings.hud_key

        # Header: profile + active app.
        p.setPen(QColor("#ffffff"))
        p.setFont(_font(15, QFont.Weight.DemiBold))
        p.drawText(QRectF(self.PAD, self.PAD - 4, W, 26), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   prof.name if prof else "-")
        if self.window_info:
            p.setPen(QColor(255, 255, 255, 120))
            p.setFont(_font(10))
            app = self.window_info.app_name or self.window_info.app
            p.drawText(QRectF(self.PAD, self.PAD + 18, W - 2 * self.PAD, 18),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, _elide(app, 10, W - 2 * self.PAD))

        top = self.PAD + self.HEADER
        for key, c, r, cw, rh in self.grid:
            x = self.PAD + c * (self.CELL + self.GAP)
            y = top + r * (self.CELL + self.GAP)
            w = cw * self.CELL + (cw - 1) * self.GAP
            h = rh * self.CELL + (rh - 1) * self.GAP
            self._draw_key(p, QRectF(x, y, w, h), key, prof, key == hud_key)

        if prof and prof.chords:
            y = top + self._rows() * (self.CELL + self.GAP) + 6
            p.setFont(_font(10))
            col_w = (W - 2 * self.PAD) / 2
            for i, (keys, act) in enumerate(sorted(prof.chords.items(), key=lambda kv: sorted(kv[0]))):
                cx = self.PAD + (i % 2) * col_w
                cy = y + (i // 2) * 22
                trig = "+".join(cap(k) for k in sorted(keys))
                p.setPen(self.accent.lighter(150))
                p.drawText(QRectF(cx, cy, 60, 20), Qt.AlignmentFlag.AlignVCenter, trig)
                p.setPen(QColor(255, 255, 255, 200))
                p.drawText(QRectF(cx + 60, cy, col_w - 64, 20), Qt.AlignmentFlag.AlignVCenter,
                           _elide(act.display(), 10, col_w - 64))
        p.end()

    def _rows(self) -> int:
        return max(r + hh for _, _, r, _, hh in self.grid)

    def _draw_key(self, p: QPainter, rect: QRectF, key: str, prof: Profile | None, is_hud: bool) -> None:
        pressed = key in self.pressed
        layer = prof.layer.get(key) if prof else None
        tap = prof.taps.get(key) if prof else None
        hold = prof.holds.get(key) if prof else None

        if is_hud:
            bg = QColor(self.accent)
            bg.setAlpha(220)
        elif layer is not None:
            bg = QColor(44, 44, 58, 240)
        else:
            bg = QColor(32, 32, 40, 200)
        if pressed:
            bg = QColor(self.accent).lighter(130)
        p.setPen(QPen(QColor(self.accent) if layer is not None and not is_hud else QColor(255, 255, 255, 24), 1.2))
        p.setBrush(bg)
        p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)

        inner = rect.adjusted(9, 7, -9, -7)
        # Key cap (top-left)
        p.setPen(QColor(255, 255, 255, 110))
        p.setFont(_font(10, QFont.Weight.DemiBold))
        p.drawText(inner, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, cap(key))

        if is_hud:
            p.setPen(QColor("#ffffff"))
            p.setFont(_font(12, QFont.Weight.DemiBold))
            p.drawText(inner, Qt.AlignmentFlag.AlignCenter, "HOLD")
            return

        # Main label: what this key does right now (while the HUD key is held).
        if layer is not None:
            p.setPen(QColor("#ffffff"))
            p.setFont(_font(12, QFont.Weight.DemiBold))
            p.drawText(inner.adjusted(0, 12, 0, -14),
                       Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, layer.display())
        # Secondary: tap / hold labels (bottom).
        sub = []
        if tap is not None:
            sub.append(tap.display())
        if hold is not None:
            sub.append("⏱ " + hold.display())
        if sub:
            p.setPen(QColor(255, 255, 255, 140))
            p.setFont(_font(9))
            p.drawText(inner, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter,
                       _elide(" · ".join(sub), 9, inner.width()))


def _font(pt: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont()
    f.setPointSize(pt)
    f.setWeight(weight)
    return f


def _elide(text: str, pt: int, width: float) -> str:
    return QFontMetrics(_font(pt)).elidedText(text, Qt.TextElideMode.ElideRight, int(width))


class HudBridge(QObject):
    """Thread-safe facade: daemon threads call methods, Qt slots run on the GUI thread."""

    _visible = Signal(bool)
    _profile = Signal(object, object)
    _key = Signal(str, bool)
    _config = Signal(object)

    def __init__(self, config: Config):
        super().__init__()
        self.window = HudWindow(config)
        self._visible.connect(self._on_visible, Qt.ConnectionType.QueuedConnection)
        self._profile.connect(self._on_profile, Qt.ConnectionType.QueuedConnection)
        self._key.connect(self._on_key, Qt.ConnectionType.QueuedConnection)
        self._config.connect(self._on_config, Qt.ConnectionType.QueuedConnection)

    # thread-safe API (HudSink)
    def set_visible(self, visible: bool) -> None:
        self._visible.emit(visible)

    def set_profile(self, profile: Profile, window: WindowInfo | None) -> None:
        self._profile.emit(profile, window)

    def set_key(self, key: str, down: bool) -> None:
        self._key.emit(key, down)

    def set_config(self, config: Config) -> None:
        self._config.emit(config)

    # GUI-thread slots
    @Slot(bool)
    def _on_visible(self, visible: bool) -> None:
        w = self.window
        if visible:
            w.place()
            w.show()
            w.raise_()
        else:
            w.hide()
            w.pressed.clear()

    @Slot(object, object)
    def _on_profile(self, profile: Profile, window: WindowInfo | None) -> None:
        self.window.profile = profile
        self.window.window_info = window
        self.window._resize()
        self.window.update()

    @Slot(str, bool)
    def _on_key(self, key: str, down: bool) -> None:
        (self.window.pressed.add if down else self.window.pressed.discard)(key)
        if self.window.isVisible():
            self.window.update()

    @Slot(object)
    def _on_config(self, config: Config) -> None:
        self.window.apply_config(config)
        self.window.update()


def render_png(config: Config, profile: Profile, path: str, pressed: set[str] | None = None) -> None:
    """Render the HUD offscreen to a PNG (used by `macropad hud-preview`)."""
    from PySide6.QtGui import QImage
    w = HudWindow(config)
    w.profile = profile
    w.window_info = WindowInfo(app="preview", app_name="Preview")
    w.pressed = set(pressed or ())
    w._resize()
    img = QImage(w.size(), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    w.render(img)
    img.save(path)
