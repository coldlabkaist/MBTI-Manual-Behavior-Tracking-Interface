"""Playback controls and visual styling for the MBTI desktop app."""
from bisect import bisect_right
from PyQt5.QtCore import Qt, QPointF, QRectF, QSize, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PyQt5.QtWidgets import QComboBox, QSlider, QSplitter, QSplitterHandle, QWidget


TRACK_COLORS = ("#316ae0", "#dc8122", "#14a0be", "#dc5273", "#8957cc",
                "#63962d", "#36539f", "#c29212", "#c550a6", "#817663")


class BehaviorBadge(QWidget):
    """A mouse-transparent video overlay for a single held behavior."""
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hide()
        self.label_font = QFont("Segoe UI")
        self.label_font.setPixelSize(13)
        self.label_font.setWeight(QFont.DemiBold)
        self.key_font = QFont(self.label_font)
        self.key_font.setPixelSize(12)
        self.key_font.setBold(True)
        self.action_font = QFont(self.key_font)
        self.action_font.setPixelSize(10)

    def configure(self, key, name, behavior, erasing):
        self.key, self.name, self.erasing = key, name, erasing
        self.color = QColor(TRACK_COLORS[behavior % len(TRACK_COLORS)])
        # Choose the key text with the higher contrast against this track.
        r, g, b, _ = self.color.getRgbF()
        def linear(c):
            return c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4
        luminance = .2126 * linear(r) + .7152 * linear(g) + .0722 * linear(b)
        self.key_ink = Qt.black if luminance > .179 else Qt.white
        self.key_width = max(26, QFontMetrics(self.key_font).horizontalAdvance(key) + 12)
        self.preferred_width = self.key_width + QFontMetrics(self.label_font).horizontalAdvance(name)
        self.preferred_width += 24 + (52 if erasing else 0)
        self.setAccessibleName(f"{key}  {'Erase ' if erasing else ''}{name}")
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        width, height = self.width(), self.height()
        p.setPen(QPen(QColor("#d72c45" if self.erasing else "#c8d4df"), 1))
        p.setBrush(QColor(255, 246, 247, 248) if self.erasing else QColor(255, 255, 255, 245))
        p.drawRoundedRect(QRectF(.5, .5, width-1, height-1), 8, 8)
        p.setPen(Qt.NoPen)
        p.setBrush(self.color)
        p.drawRoundedRect(QRectF(5, 5, self.key_width, height-10), 5, 5)
        p.setFont(self.key_font)
        p.setPen(self.key_ink)
        p.drawText(5, 0, self.key_width, height, Qt.AlignCenter, self.key)
        left, right = self.key_width + 13, width - 9
        if self.erasing:
            compact = width < self.preferred_width and right - left < 80
            tag_width = 20 if compact else 46
            x = width - tag_width - 6
            p.setBrush(QColor("#bf1933"))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(QRectF(x, 7, tag_width, height-14), 4, 4)
            p.setFont(self.key_font if compact else self.action_font)
            p.setPen(Qt.white)
            p.drawText(x, 0, tag_width, height, Qt.AlignCenter, "−" if compact else "ERASE")
            right = x - 6
        p.setFont(self.label_font)
        p.setPen(QColor("#96142b" if self.erasing else "#142840"))
        room = max(0, right-left)
        text = p.fontMetrics().elidedText(self.name, Qt.ElideRight, room)
        p.drawText(left, 0, room, height, Qt.AlignVCenter | Qt.AlignLeft, text)


STYLE = """
QMainWindow, QDialog, QWidget#sidebar, QWidget#inspector, QMessageBox { background: #eff3f7; }
QWidget { font-family: 'Segoe UI'; font-size: 13px; color: #1b3045; }
QSplitter::handle { background: #d7e2f0; }
QSplitter::handle:hover, QSplitter::handle:pressed { background: #6299ed; }
QLabel { background: transparent; }
QLabel#caption { color: #697d91; font-size: 12px; font-weight: 600; }
QLabel#section { font-size: 14px; font-weight: 600; }
QLabel#shortcut { background: #ecf1f6; border: 1px solid #dae2eb; border-radius: 4px;
                  color: #485e72; font-size: 12px; min-height: 20px; font-weight: 600; }
QLabel#total { font-family: Consolas; font-size: 14px; color: #243c50; }
QGroupBox, QWidget#listPage { border-radius: 8px; border: 1px solid #d7e0e9; background: white; }
QGroupBox { margin-top: 0; padding-top: 22px; font-weight: 600; font-size: 14px; }
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; left: 11px; top: 6px; }
QTabWidget::pane { border: none; background: #eff3f7; }
QTabBar::tab { border: none; border-bottom: 2px solid transparent;
               background: transparent; color: #52677d; padding: 7px 6px 9px; font-weight: 600; }
QTabBar::tab:middle { min-width: 133px; padding-left: 2px; padding-right: 2px; }
QTabBar::tab:hover:!selected { color: #194fab; background: #e6eef9; }
QTabBar::tab:selected { color: #1d56bb; border-bottom: 2px solid #3578ec; }
QTabBar::tab:disabled { color: #8b9db3; }
QPushButton, QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {
  background: white; border: 1px solid #ced9e4; border-radius: 5px; padding: 4px 8px; min-height: 18px;
}
QPushButton { font-weight: 600; }
QPushButton#captureMode { color: #496482; background: #f2f6fb; border-color: #d9e3ef; padding: 3px 8px; }
QPushButton#captureMode:hover { background: #e9f1fd; border-color: #85abe7; }
QPushButton#captureMode:checked { color: #114eaf; background: #deecff; border-color: #6698e7; }
QPushButton#captureMode:disabled:!checked { color: #94a5bb; }
QPushButton:hover, QComboBox:hover { border-color: #82a6bb; background: #f1f7fa; }
QPushButton:pressed { background: #dce9f0; }
QLineEdit:focus, QSpinBox:focus { border-color: #3a79e0; }
QComboBox::drop-down { width: 19px; border: none; }
QComboBox::down-arrow { image: none; }
QPushButton:disabled, QComboBox:disabled, QSpinBox:disabled, QLineEdit:disabled {
  color: #8896a6; border-color: #e2e8ee; background: #f5f7f9;
}
QPushButton#primary:enabled { background: #215fca; color: white; border-color: #215fca; }
QPushButton#primary:hover { background: #174aa5; }
QPushButton#record { min-height: 24px; font-weight: 700; }
QPushButton#record:enabled { color: white; background: #215fca; border-color: #194fae; }
QPushButton#record:hover { background: #174aa5; }
QPushButton#record:checked { color: white; background: #c52f43; border-color: #ae2337; }
QPushButton#record:checked:hover { background: #a62032; }
QPushButton#erase:enabled { color: #b43e35; border-color: #edc8c4; }
QPushButton#erase:hover { background: #fff3ee; }
QPushButton#toggle { padding: 1px 9px; border-color: #dbe3eb; color: #5a6d82; background: #f5f7fb;
                      font-size: 12px; font-weight: 600; border-radius: 10px; }
QPushButton#toggle:checked { background: #dceaff; border-color: #9ec4ff; color: #174ca0; }
QPushButton#toggle:hover { border-color: #3b7ee1; }
QListWidget, QTableWidget { background: white; border: 1px solid #e1e7ee; border-radius: 5px;
    selection-background-color: #e3efff; selection-color: #164389; alternate-background-color: #f4f8fa; }
QListWidget::item { padding: 4px; }
QWidget#listPage QListWidget::item { padding: 6px 8px; }
QWidget#listPage QListWidget::item:hover:!selected { background: #f2f6fc; }
QWidget#listPage QListWidget::item:selected { background: #e3efff; color: #154996; }
QHeaderView::section { background: #eaf0f6; color: #40596f; border: none; padding: 5px; font-weight: 600; }
QCheckBox, QRadioButton { spacing: 6px; min-height: 20px; }
QCheckBox:disabled { color: #798999; }
QScrollBar:vertical { background: #eef3f7; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #bac6d1; border-radius: 4px; min-height: 22px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QWidget#stage, QWidget#player { background: white; }
QGraphicsView#viewer { border: none; background: #e8edf3; }
QWidget#stage QLabel#brand { color: #123350; font-size: 16px; font-weight: 700; }
QWidget#stage QLabel#emptyTitle { color: #456078; font-size: 18px; font-weight: 600; }
QWidget#stage QLabel#clock { color: #142e48; font: 15px Consolas; }
QWidget#stage QLabel#frameCount { color: #52687e; font-size: 12px; }
QWidget#stage QLabel#rangeText { color: #2258a8; font: 13px Consolas; }
QWidget#stage QComboBox QAbstractItemView { color: #183349; background: white; }
QWidget#stage QPushButton:checked { background: #e5efff; border-color: #adcdfa; color: #154ea4; }
QWidget#stage QPushButton#play { background: #215fca; border: none; padding: 4px; }
QWidget#stage QPushButton#play:hover { background: #174aa5; }
QWidget#stage QPushButton#play:disabled { background: #9aadb8; }
QMenu { color: #1b3045; background: white; border: 1px solid #c7d3df; padding: 5px; }
QMenu::item { padding: 7px 25px 7px 12px; border-radius: 4px; }
QMenu::item:selected { background: #e3efff; color: #164389; }
QMenu::item:disabled { color: #677c91; }
QMenu::separator { height: 1px; background: #dee6ed; margin: 4px 8px; }
QToolTip { color: #1b3045; background: #ffffff; border: 1px solid #bacada; padding: 5px; }
"""


class PaneHandle(QSplitterHandle):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ffffff" if self.underMouse() else "#809bc1"))
        p.translate(self.width()/2, self.height()/2)
        if self.orientation() == Qt.Horizontal:
            p.rotate(90)
        p.drawRoundedRect(QRectF(-19, -1.5, 38, 3), 1.5, 1.5)


class PaneSplitter(QSplitter):
    def __init__(self, orientation):
        super().__init__(orientation)
        self.setChildrenCollapsible(False)
        self.setHandleWidth(6)

    def createHandle(self):
        return PaneHandle(self.orientation(), self)


class Selector(QComboBox):
    """Use the same disclosure mark on light and dark backgrounds."""
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        color = "#61778b"
        p.setPen(QPen(QColor(color), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        x, y = self.width() - 13, self.height() // 2
        p.drawPolyline(QPolygonF([QPointF(x-4, y-2), QPointF(x, y+2), QPointF(x+4, y-2)]))


def symbol(name, color="#395671"):
    """Draw scalable controls without depending on symbol fonts."""
    pixmap = QPixmap(48, 48)
    pixmap.fill(Qt.transparent)
    p = QPainter(pixmap)
    p.scale(2, 2)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    if name in ("play", "next", "previous", "range"):
        if name == "previous":
            p.translate(24, 0)
            p.scale(-1, 1)
        if name in ("next", "previous"):
            p.drawRoundedRect(QRectF(17, 4, 2.5, 16), 1, 1)
            p.translate(-1, 0)
            p.scale(.88, 1)
        elif name == "range":
            for x in (1, 21):
                p.drawRect(QRectF(x, 3, 2, 18))
        p.drawPolygon(QPolygonF([QPointF(6, 4), QPointF(19, 12), QPointF(6, 20)]))
    elif name == "record":
        p.drawEllipse(QRectF(4, 4, 16, 16))
    elif name == "stop":
        p.drawRoundedRect(QRectF(4, 4, 16, 16), 2, 2)
    elif name == "pause":
        for x in (5, 14):
            p.drawRoundedRect(QRectF(x, 4, 5, 16), 1, 1)
    elif name == "logo":
        for i, h in enumerate((9, 18, 13, 6)):
            p.drawRoundedRect(QRectF(1+i*6, 12-h/2, 3.5, h), 1.7, 1.7)
    elif name in ("in", "out", "clear", "fit"):
        p.setPen(QPen(QColor(color), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if name == "clear":
            p.drawLine(6, 6, 18, 18)
            p.drawLine(6, 18, 18, 6)
        elif name == "fit":
            for _ in range(4):
                p.drawLine(4, 4, 4, 9)
                p.drawLine(4, 4, 9, 4)
                p.translate(24, 0)
                p.rotate(90)
        else:
            if name == "out":
                p.translate(24, 0)
                p.scale(-1, 1)
            p.drawLine(7, 4, 7, 20)
            p.drawLine(7, 4, 15, 4)
            p.drawLine(7, 20, 15, 20)
    p.end()
    return QIcon(pixmap)


class Timeline(QSlider):
    """Inclusive frame selection, independent of the playback cursor."""
    selectionChanged = pyqtSignal()
    editStarted = pyqtSignal()
    viewChanged = pyqtSignal()
    rangeRequested = pyqtSignal(object, int, int)
    rowsChanged = pyqtSignal()
    DEFAULT_ROW_HEIGHT = 15
    MIN_ROW_HEIGHT = 13
    ROW_HEIGHT = DEFAULT_ROW_HEIGHT
    TRACK_TOP = 61
    MAX_ROWS = 10

    def __init__(self):
        super().__init__(Qt.Horizontal)
        self.setRange(0, 0)
        self.setMouseTracking(True)
        self.setFixedHeight(70)
        self.fps = 30.0
        self.selection = None
        self._drag = None
        self._right_anchor = None
        self._hover = None
        self._hover_row = None
        self._margin = 18
        self._left = self._margin
        self._zoom = None
        self.record_span = None
        self.pending_intervals = {}
        self._names = []
        self._flags = []
        self._runs = {}
        self._offset_row = 0
        self._show_tracks = True
        self._rows = 0

    def sizeHint(self):
        return QSize(500, 70 + self.DEFAULT_ROW_HEIGHT * self._rows)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._rows:
            self.ROW_HEIGHT = max(self.MIN_ROW_HEIGHT, (self.height()-70)//self._rows)

    def set_record_span(self, start=None, stop=None):
        """The recording stop is exclusive and may extend beyond the video."""
        self.record_span = None if start is None else (start, stop)
        self.update()

    def set_pending_intervals(self, spans):
        if spans != self.pending_intervals:
            self.pending_intervals = spans
            self.update()

    def configure(self, frames, fps):
        self.fps = fps or 30.0
        self._drag = self._hover = None
        self._right_anchor = None
        self._zoom = None
        self.record_span = None
        self.pending_intervals = {}
        self.set_tracks([], [])
        self.setRange(0, max(0, frames - 1))
        self.setValue(0)
        self.set_selection(None)

    def set_tracks(self, names, flags):
        # Use the same binary columns as the editor and CSV writer.
        self._names, self._flags = names, flags
        self._offset_row = 0
        self._hover_row = None
        self._runs.clear()
        self.show_tracks(self._show_tracks)

    def show_tracks(self, visible):
        self._show_tracks = visible
        previous = self._rows
        self._rows = min(len(self._names), self.MAX_ROWS) if visible else 0
        self._left = 128 if self._rows else self._margin
        self._hover_row = None
        self.setMinimumHeight(70 + self.MIN_ROW_HEIGHT*self._rows)
        self.setMaximumHeight(70 + 45*self._rows)
        if self._rows:
            self.ROW_HEIGHT = max(self.MIN_ROW_HEIGHT, (self.height()-70)//self._rows)
        if self._rows != previous:
            self.updateGeometry()
            self.rowsChanged.emit()
        self.update()

    def labels_changed(self, index=None):
        if index is None:
            self._runs.clear()
        else:
            self._runs.pop(index, None)
        self.update()

    def _intervals(self, index):
        """Sorted inclusive runs. Rebuild only a changed behavior, not on each repaint."""
        if index not in self._runs:
            flags = self._flags[index]
            runs = []
            start = flags.find(1)
            while start != -1:
                stop = flags.find(0, start)
                if stop == -1:
                    runs.append((start, len(flags)-1))
                    break
                runs.append((start, stop-1))
                start = flags.find(1, stop)
            self._runs[index] = runs
        return self._runs[index]

    @property
    def zoomed(self):
        return self._zoom is not None

    @property
    def visible_frames(self):
        return self._zoom or (0, self.maximum())

    def zoom_range(self):
        if self.zoomed:
            self._set_view(0, self.maximum())
        elif self.selection and self.selection[0] < self.selection[1]:
            self._set_view(*self.selection)

    def _set_view(self, first, last):
        span = min(self.maximum(), last-first)
        first = max(0, min(first, self.maximum()-span))
        self._zoom = (first, first+span) if span < self.maximum() else None
        self._hover = self._hover_row = None
        self.viewChanged.emit()
        self.update()

    def zoom_by(self, factor, anchor=None):
        first, last = self.visible_frames
        if first == last or self._drag or self._right_anchor:
            return
        if anchor is None:
            anchor = self.value() if first <= self.value() <= last else (first+last)/2
        span = min(self.maximum(), max(1, round((last-first)/factor)))
        left = round(anchor - (anchor-first)*span/(last-first))
        self._set_view(left, left+span)

    def reveal(self, frame):
        if self._zoom and not self._zoom[0] <= frame <= self._zoom[1]:
            # Keep the same magnification when stepping across the viewport edge.
            span = self._zoom[1] - self._zoom[0]
            left = frame - span//2
            self._set_view(left, left+span)

    def set_selection(self, interval):
        if interval is not None:
            first, last = sorted(interval)
            interval = (self._clamp(first), self._clamp(last))
        self.selection = interval
        self.selectionChanged.emit()
        self.update()

    def _visible_selection(self):
        first, last = self.visible_frames
        if self.selection and self.selection[0] <= last and self.selection[1] >= first:
            return self._x(max(first, self.selection[0])), self._x(min(last, self.selection[1]))

    def edit_interval(self, frame, row):
        if self.selection:
            return self.selection
        if 0 <= row < len(self._names):
            runs = self._intervals(row)
            j = bisect_right(runs, (frame, self.maximum())) - 1
            if j >= 0 and frame <= runs[j][1]:
                return runs[j]
        return frame, frame

    def _clamp(self, frame):
        return max(0, min(self.maximum(), frame))

    def _x(self, frame):
        start, end = self.visible_frames
        return self._left + round((frame-start) * (self.width()-self._left-self._margin) / max(1, end-start))

    def _frame(self, x):
        start, end = self.visible_frames
        ratio = (x-self._left) / max(1, self.width()-self._left-self._margin)
        return max(start, min(end, start + round(ratio * (end-start))))

    def _row(self, y):
        row = (y - self.TRACK_TOP) // self.ROW_HEIGHT
        return self._offset_row + row if 0 <= row < self._rows else None

    def _track_frame(self, x):
        """Pick a visible labeled frame when many frames share one screen pixel."""
        frame = self._frame(x)
        if self._hover_row is None:
            return frame
        runs = self._intervals(self._hover_row)
        n = bisect_right(runs, (frame, self.maximum()))
        if n and runs[n-1][1] >= frame:
            return frame
        candidates = []
        if n:
            candidates.append(runs[n-1][1])
        if n < len(runs):
            candidates.append(runs[n][0])
        first, last = self.visible_frames
        return min((f for f in candidates if first <= f <= last and self._x(f) == x),
                   key=lambda f: abs(f-frame), default=frame)

    def wheelEvent(self, event):
        # Never pass the wheel to QSlider, which would change the video frame.
        event.accept()
        ticks = event.angleDelta().y() or event.angleDelta().x()
        if not ticks or self._drag or self._right_anchor:
            return
        delta = -1 if ticks > 0 else 1
        if event.modifiers() & Qt.AltModifier and self._rows and len(self._names) > self._rows:
            self._offset_row = min(len(self._names)-self._rows, max(0, self._offset_row+delta))
            self._hover_row = self._row(event.pos().y())
            self.update()
        elif event.modifiers() & Qt.ShiftModifier:
            first, last = self.visible_frames
            shift = delta * max(1, (last-first)//5)
            self._set_view(first+shift, last+shift)
        else:
            self.zoom_by(2 if ticks > 0 else .5, self._frame(event.pos().x()))

    def _handle(self, x, y):
        if self.selection and 28 <= y <= 57:
            left, right = map(self._x, self.selection)
            first, last = self.visible_frames
            if first <= self.selection[0] <= last and left-11 <= x <= left+4 and x <= (left+right)/2:
                return "in"
            if first <= self.selection[1] <= last and right-4 <= x <= right+11:
                return "out"
        return None

    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton and e.x() >= self._left-12 and not self._drag:
            self.editStarted.emit()
            self._hover_row = self._row(e.y())
            self._right_anchor = (e.x(), self._track_frame(e.x()), self._hover_row)
            return
        if e.button() != Qt.LeftButton or e.x() < self._left-12:
            return
        self._hover_row = self._row(e.y())
        self._anchor = self._frame(e.x())
        self._drag = "new" if e.modifiers() & Qt.ShiftModifier else self._handle(e.x(), e.y()) or "seek"
        if self._drag != "seek" or self._hover_row is not None:
            self.editStarted.emit()
        self.setSliderDown(True)
        if self._drag in ("in", "out"):
            self._anchor = self.selection[1 if self._drag == "out" else 0]
            self._offset = e.x() - self._x(self._anchor)
        self._move(e.x())

    def _move(self, x):
        if self._drag in ("in", "out"):
            x -= self._offset
        frame = self._track_frame(x) if self._drag == "seek" else self._frame(x)
        if self._drag in ("in", "out") and x == self._x(self._anchor):
            frame = self._anchor
        if self._drag == "new":
            self.set_selection((self._anchor, frame))
        elif self._drag == "in":
            frame = min(frame, self.selection[1])
            self.set_selection((frame, self.selection[1]))
        elif self._drag == "out":
            frame = max(frame, self.selection[0])
            self.set_selection((self.selection[0], frame))
        self.setSliderPosition(frame)
        self.update()

    def mouseMoveEvent(self, e):
        over_names = e.x() < self._left-12
        self._hover_row = self._row(e.y())
        self._hover = None if over_names else self._track_frame(e.x())
        if self._right_anchor:
            x, frame, _ = self._right_anchor
            if abs(e.x()-x) >= 3:
                self.set_selection((frame, self._frame(e.x())))
        elif self._drag:
            self._move(e.x())
        else:
            self.setCursor(Qt.ArrowCursor if over_names else
                           Qt.SizeHorCursor if self._handle(e.x(), e.y()) else Qt.PointingHandCursor)
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.RightButton and self._right_anchor:
            x, frame, row = self._right_anchor
            self._right_anchor = None
            if abs(e.x()-x) >= 3:
                self.set_selection((frame, self._frame(e.x())))
            self.rangeRequested.emit(e.globalPos(), frame, row if row is not None else -1)
            return
        if e.button() == Qt.LeftButton and self._drag:
            self._hover_row = self._row(e.y())
            self._move(e.x())
            self._drag = None
            self.setSliderDown(False)
            self.update()

    def leaveEvent(self, e):
        self._hover = self._hover_row = None
        self.update()
        super().leaveEvent(e)

    def _paint_tracks(self, p, grid):
        first, last = self.visible_frames
        left, right = self._left, self.width()-self._margin
        scale = (right-left)/max(1, last-first)
        p.save()
        font = QFont("Segoe UI")
        font.setPixelSize(min(12, self.ROW_HEIGHT-3))
        p.setFont(font)
        p.setPen(QColor("#536a80"))
        caption = "BEHAVIOR" if len(self._names) <= self.MAX_ROWS else f"TRACKS  {self._offset_row+1}-{self._offset_row+self._rows} / {len(self._names)}"
        p.drawText(2, 30, left-10, 24, Qt.AlignLeft | Qt.AlignVCenter, caption)
        frame = self.sliderPosition()
        for row in range(self._rows):
            i = self._offset_row + row
            y = self.TRACK_TOP + row*self.ROW_HEIGHT
            color = QColor(TRACK_COLORS[i % len(TRACK_COLORS)])
            active = 0 <= frame < len(self._flags[i]) and self._flags[i][frame]
            p.fillRect(left, y+2, right-left+1, self.ROW_HEIGHT-4,
                       QColor("#d5e5ee" if self._hover_row == i else "#edf2f6"))
            p.setPen(QColor("#d7e0e9"))
            for x in grid:
                p.drawLine(x, y+2, x, y+self.ROW_HEIGHT-3)
            selection = self._visible_selection()
            if selection:
                a, b = selection
                p.fillRect(a, y+2, max(1, b-a+1), self.ROW_HEIGHT-4, QColor(40, 109, 212, 21))
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(QRectF(3, y+(self.ROW_HEIGHT-8)/2, 8, 8), 2, 2)
            runs = self._intervals(i)
            index = max(0, bisect_right(runs, (first, self.maximum()))-1)
            # At low zoom several frames may share a pixel. Even a single
            # labeled frame must leave a visible mark.
            for j in range(index, len(runs)):
                start, end = runs[j]
                if start > last:
                    break
                if end < first:
                    continue
                x0 = max(left, round(left + (start-first-.5)*scale))
                x1 = min(right+1, round(left + (end-first+.5)*scale))
                if scale < 1:
                    x0 = max(left, self._x(start))
                    x1 = min(right+1, self._x(end)+1)
                p.fillRect(x0, y+4, max(1, x1-x0), self.ROW_HEIGHT-8, color)
            if i in self.pending_intervals:
                a, b, erase = self.pending_intervals[i]
                if a <= last and b >= first:
                    x0 = max(left, round(left + (a-first-.5)*scale))
                    x1 = min(right, round(left + (b-first+.5)*scale))
                    accent = QColor("#c5223e") if erase else color
                    tint = QColor(accent)
                    tint.setAlpha(70)
                    p.setPen(QPen(accent, 1.5, Qt.DashLine))
                    p.setBrush(tint)
                    p.drawRect(QRectF(x0, y+1, max(2, x1-x0), self.ROW_HEIGHT-2))
                    for x in (x0, x1):
                        p.fillRect(x-1, y+1, 3, self.ROW_HEIGHT-2, accent)
            p.setPen(color if active else QColor("#354e65"))
            font.setBold(bool(active))
            p.setFont(font)
            text = p.fontMetrics().elidedText(self._names[i], Qt.ElideRight, left-24)
            p.drawText(18, y, left-22, self.ROW_HEIGHT, Qt.AlignVCenter | Qt.AlignLeft, text)
        p.restore()

    def _stamp(self, frame):
        minutes, ms = divmod(round(frame*1000/self.fps), 60000)
        return f"{minutes:02d}:{ms/1000:06.3f}"

    def _hover_text(self, frame):
        text = f"{self._stamp(frame)}  F{frame}"
        i = self._hover_row
        if i is not None:
            text = f"{self._names[i]}   {text}"
            runs = self._intervals(i)
            j = bisect_right(runs, (frame, self.maximum()))-1
            if j >= 0 and frame <= runs[j][1]:
                a, b = runs[j]
                text += f"   |   {self._stamp(a)} - {self._stamp(b)}  (F{a}-{b})"
        return text

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        font = QFont("Consolas")
        font.setPixelSize(12)
        p.setFont(font)
        left, right = self._left, self.width() - self._margin
        width = right - left
        cursor = max(left, min(right, self._x(self.sliderPosition())))
        bottom = self.height()-10
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#d9e3ec"))
        p.drawRoundedRect(QRectF(left, 35, width, 16), 4, 4)
        p.setBrush(QColor("#92adc1"))
        p.drawRoundedRect(QRectF(left, 35, cursor-left, 16), 4, 4)
        if not self.maximum() and not self._rows:
            return
        first, last = self.visible_frames
        duration = (last-first) / self.fps
        spacing = duration / max(1, width // 78)
        steps = (.01, .02, .05, .1, .25, .5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600)
        step = next((s for s in steps if s >= spacing), max(3600, round(spacing)))
        grid = []
        for i in range(int(duration*5/step)+1):
            t = first/self.fps + i*step/5
            x = left + round(width*i*step/5/max(.001, duration))
            major = i % 5 == 0
            p.setPen(QColor("#7c91a6" if major else "#bdcad8"))
            p.drawLine(x, 21 if major else 26, x, 30)
            if major:
                grid.append(x)
                minutes, sec = divmod(int(t), 60)
                text = self._stamp(first + i*step*self.fps/5) if self.zoomed or step < 1 else f"{minutes:02d}:{sec:02d}"
                tx = min(max(x-34, 0), self.width()-68)
                p.setPen(QColor("#53687e"))
                p.drawText(tx, 0, 68, 18, Qt.AlignCenter, text)
        if self._rows:
            self._paint_tracks(p, grid)
        if self.record_span:
            start, stop = self.record_span
            a, b = max(first, start), min(last, stop-1)
            if a <= b:
                # Cover each frame's full width, including a single frame at high zoom.
                half = width / max(1, last-first) / 2
                x0 = max(left, round(self._x(a)-half))
                x1 = min(right+1, round(self._x(b)+half))
                p.fillRect(x0, 35, max(1, x1-x0), 16, QColor("#f6929f"))
        selection = self._visible_selection()
        if selection:
            a, b = selection
            p.setPen(Qt.NoPen)
            if not self.record_span:
                p.fillRect(a, 35, max(1, b-a), 16, QColor("#bfd9ff"))
            p.setPen(QPen(QColor("#2d6acf"), 2))
            p.drawLine(a, 35, b, 35)
            p.drawLine(a, 51, b, 51)
            for endpoint, edge, x in zip(self.selection, (a, b), (a-9, b)):
                if not first <= endpoint <= last:
                    continue
                if self._rows:
                    p.setPen(QPen(QColor(40, 109, 212, 155), 1, Qt.DashLine))
                    p.drawLine(edge, 57, edge, bottom)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#2d6acf"))
                p.drawRoundedRect(QRectF(x, 30, 9, 27), 2, 2)
                p.setPen(QPen(QColor("#ffffff"), 1.5))
                p.drawLine(x+4, 38, x+4, 49)
        if self.record_span and self.record_span[1] > self.maximum()+1 and last == self.maximum():
            p.fillRect(right-3, 35, 4, 16, QColor("#c5223e"))
        if first <= self.sliderPosition() <= last:
            p.setPen(QPen(QColor(255, 255, 255, 190), 4))
            p.drawLine(cursor, 26, cursor, bottom)
            p.setPen(QPen(QColor("#123954"), 2))
            p.drawLine(cursor, 26, cursor, bottom)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#123954"))
            p.drawPolygon(QPolygonF([QPointF(cursor-5, 21), QPointF(cursor+5, 21), QPointF(cursor+5, 27),
                                     QPointF(cursor, 32), QPointF(cursor-5, 27)]))
        if self._hover is not None or self._drag:
            frame = self.sliderPosition() if self._drag else self._hover
            x = self._x(frame)
            p.setPen(QColor("#334e68"))
            p.drawLine(x, 32, x, bottom)
            text = p.fontMetrics().elidedText(self._hover_text(frame), Qt.ElideRight, self.width()-20)
            size = p.fontMetrics().horizontalAdvance(text)+18
            bx = max(0, min(x-size//2, self.width()-size))
            p.fillRect(bx, 0, size, 19, QColor("#dceaf3"))
            p.drawText(bx, 0, size, 19, Qt.AlignCenter, text)
