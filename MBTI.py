import sys, os, cv2, time
import csv
import json
import mmap
import re
import tempfile
from pathlib import Path
import mbti_recovery as recovery
from mbti_version import VERSION
from bisect import bisect_right
from collections import OrderedDict, deque
from math import isfinite
from struct import unpack_from
from threading import Event, Thread
from zlib import crc32
from mbti_player import BehaviorBadge, PaneSplitter, Selector, Timeline, symbol, STYLE, TRACK_COLORS
from PyQt5.QtCore import Qt, QSize, QThread, pyqtSignal, pyqtSlot, QTimer, QEvent, QSignalBlocker, QSettings
from PyQt5.QtGui import QImage, QPixmap, QColor, QFont, QKeySequence, QTransform
from PyQt5.QtWidgets import (
     QApplication, QMainWindow, QWidget, QFileDialog, QSizePolicy,
     QGraphicsView, QGraphicsScene, QGraphicsPixmapItem, QListWidgetItem,
     QPushButton, QLineEdit, QLabel, QCheckBox, QSpinBox, QDoubleSpinBox,
    QListWidget, QMessageBox, QGridLayout, QVBoxLayout, QHBoxLayout,
    QGroupBox, QDialog, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QScrollArea, QTabWidget, QRadioButton, QMenu, QUndoStack, QUndoCommand, QButtonGroup,
    QStyledItemDelegate
 )

def sparse_avi_frame_slots(path, frame_count):
    """Return the AVI time slot of each stored image when the file contains empty chunks."""
    if not path.lower().endswith('.avi') or frame_count <= 0:
        return None
    try:
        with open(path, 'rb') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
            def chunks(start, end):
                while start + 8 <= end:
                    tag, size = unpack_from('<4sI', data, start)
                    payload = start + 8
                    start = payload + size + (size & 1)
                    if start > end:
                        raise ValueError('Incomplete AVI chunk')
                    yield tag, payload, size

            def video_chunks(start, end):
                for tag, payload, size in chunks(start, end):
                    if tag == b'LIST' and data[payload:payload + 4] == b'rec ':
                        yield from video_chunks(payload + 4, payload + size)
                    elif tag[:2].isdigit() and tag[2:] in (b'dc', b'db'):
                        yield tag[:2], size

            slots = []
            slot_count = 0
            video_stream = None
            for tag, payload, size in chunks(0, len(data)):
                if tag != b'RIFF' or data[payload:payload + 4] not in (b'AVI ', b'AVIX'):
                    continue
                for subtag, start, length in chunks(payload + 4, payload + size):
                    if subtag != b'LIST' or data[start:start + 4] != b'movi':
                        continue
                    for track, image_size in video_chunks(start + 4, start + length):
                        if video_stream is None:
                            video_stream = track
                        elif track != video_stream:
                            return None
                        if image_size:
                            slots.append(slot_count)
                        slot_count += 1
            if slot_count == frame_count and 0 < len(slots) < slot_count:
                return slots
    except (OSError, ValueError, OverflowError):
        return None
    return None


# ------------------------------ Video Playback Thread ------------------------------
class VideoThread(QThread):
    frameReady = pyqtSignal(QImage, int)
    positionReady = pyqtSignal(int)
    seekFinished = pyqtSignal(int, QImage, int, int)
    finished = pyqtSignal()

    def __init__(self, video_path: str, parent=None, *, frame_slots=None):
        super().__init__(parent)
        self.video_path = video_path
        self.cap = None
        self.fps = 0.0
        self.total_frames = 0
        self.current_index = 0
        self.frame_slots = frame_slots
        self._next_slot = 0
        self._decoded_index = 0
        self._frame_cache = OrderedDict()
        self._seek_index = None
        self._seek_cap = None
        self._seek_in_progress = False
        self._decoder_was_seeked = False
        self.playing = False
        self.stopped = False
        self._wake = Event()
        self._seek_requests = deque(maxlen=1)
        self._seek_id = 0
        self.speed = 1.0
        ## playback fix ##
        from PyQt5.QtCore import QElapsedTimer
        self._timer = QElapsedTimer()
        self._next_deadline_ms = None
        ##################

    def open_video(self):
        self.cap = cv2.VideoCapture(self.video_path)
        if not self.cap.isOpened():
            raise RuntimeError(f"Failed to open video: {self.video_path}")
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 30.0
        self.total_frames = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
        self.current_index = int(self.cap.get(cv2.CAP_PROP_POS_FRAMES)) or 0

    def run(self):
        try:
            self.open_video()
        except Exception as e:
            print("Video open error:", e)
            return
        ## playback fix ##
        try:
            cv2.setUseOptimized(True)
            cv2.setNumThreads(max(1, cv2.getNumberOfCPUs() // 2))
        except Exception:
            pass
        self._timer.start()
        self._next_deadline_ms = self._timer.elapsed()
        ##################
        index_thread = None
        if self.frame_slots is not None:
            index_thread = Thread(target=self._index_sparse_video, daemon=True)
            index_thread.start()
        while not self.stopped:
            try:
                request = self._seek_requests.popleft()
            except IndexError:
                request = None
            if request is not None:
                request_id, target, slot, resume_frame = request
                self._seek_in_progress = True
                try:
                    frame, actual = self._seek_frame(target)
                finally:
                    self._seek_in_progress = False
                if self._seek_requests or self.stopped:
                    continue
                if frame is not None:
                    self.current_index = actual + 1
                    self._next_slot = slot + 1
                elif self.frame_slots is None:
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, resume_frame)
                    self.current_index = resume_frame
                self._next_deadline_ms = self._timer.elapsed()
                image = QImage() if frame is None else self._to_qimage(frame)
                self.seekFinished.emit(request_id, image, actual, slot if self.frame_slots is not None else actual)
                continue
            if self.playing:
                if self.frame_slots is None:
                    _, frame = self.cap.read()
                elif self._next_slot >= self.total_frames:
                    frame = None
                elif (self.current_index >= len(self.frame_slots) or
                      self._next_slot < self.frame_slots[self.current_index]):
                    self.positionReady.emit(self._next_slot)
                    self._next_slot += 1
                    self._wait_for_next_slot()
                    continue
                else:
                    frame = self._read_sparse_frame(self.current_index)
                if self._seek_requests or self.stopped:
                    continue
                if frame is None:
                    self.playing = False
                    self.finished.emit()
                    continue
                idx = self.current_index
                self.current_index += 1
                self._next_slot += 1
                self._emit_frame(frame, idx)
                self._wait_for_next_slot()
            else:
                self._wake.wait()
                self._wake.clear()
        self.cap.release()
        if self._seek_cap is not None:
            self._seek_cap.release()
        if index_thread is not None:
            index_thread.join()

    def _wait_for_next_slot(self):
        period = 1000.0 / (self.fps * self.speed)
        self._next_deadline_ms += period
        now = self._timer.elapsed()
        delay = int(self._next_deadline_ms - now)
        if delay > 0:
            QThread.msleep(delay)
        else:
            self._next_deadline_ms = now

    def _timestamp_slot(self, capture):
        milliseconds = capture.get(cv2.CAP_PROP_POS_MSEC)
        return round(milliseconds * self.fps / 1000) if isfinite(milliseconds) and milliseconds > 0 else None

    def _index_sparse_video(self):
        capture = cv2.VideoCapture(self.video_path)
        timestamps = {}
        checksums = []
        try:
            for index in range(len(self.frame_slots)):
                while self._seek_in_progress and not self.stopped:
                    time.sleep(0.005)
                if self.stopped:
                    return
                ok, frame = capture.read()
                if not ok:
                    return
                checksums.append(crc32(frame))
                slot = self._timestamp_slot(capture)
                if slot is not None:
                    timestamps[slot] = None if slot in timestamps else index
            if timestamps:
                self._seek_index = (timestamps, checksums)
        finally:
            capture.release()

    def _seek_sparse_frame(self, target):
        timestamps, checksums = self._seek_index
        if self._seek_cap is None:
            self._seek_cap = cv2.VideoCapture(self.video_path)
        if not self._seek_cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, target - 16)):
            return None
        index = None
        for _ in range(96):
            if self.stopped or self._seek_requests or not self._seek_cap.grab():
                return None
            exact_index = timestamps.get(self._timestamp_slot(self._seek_cap))
            if exact_index is not None:
                index = exact_index
            elif index is not None:
                index += 1
            if index == target:
                ok, frame = self._seek_cap.retrieve()
                if not ok or crc32(frame) != checksums[target]:
                    return None
                self.cap, self._seek_cap = self._seek_cap, self.cap
                self._decoded_index = target + 1
                self._decoder_was_seeked = True
                self._cache_frame(target, frame)
                return frame
            if index is not None and index > target:
                return None
        return None

    def _cache_frame(self, index, frame):
        self._frame_cache[index] = frame
        self._frame_cache.move_to_end(index)
        capacity = max(1, min(16, (24 * 1024 * 1024) // frame.nbytes))
        while len(self._frame_cache) > capacity:
            self._frame_cache.popitem(last=False)

    def _reopen_sparse_video(self):
        self.cap.release()
        self.cap = cv2.VideoCapture(self.video_path)
        self._decoded_index = 0
        self._decoder_was_seeked = False

    def _read_sparse_frame(self, target):
        # The AVI seek index counts empty chunks. Sequential decode preserves the
        # old CSV's image numbering, including for streams with reordered frames.
        if target in self._frame_cache:
            return self._frame_cache[target]
        if self._seek_index is not None and not 0 <= target - self._decoded_index <= 32:
            frame = self._seek_sparse_frame(target)
            if frame is not None or self.stopped or self._seek_requests:
                return frame
        if target < self._decoded_index:
            self._reopen_sparse_video()
        while self._decoded_index <= target:
            if self.stopped or self._seek_requests:
                return None
            index = self._decoded_index
            if index < target - 8:
                if not self.cap.grab():
                    if self._decoder_was_seeked:
                        self._reopen_sparse_video()
                        continue
                    return None
            else:
                ok, frame = self.cap.read()
                if self._decoder_was_seeked and (not ok or crc32(frame) != self._seek_index[1][index]):
                    self._reopen_sparse_video()
                    continue
                if not ok:
                    return None
                self._cache_frame(index, frame)
            self._decoded_index += 1
        return self._frame_cache[target]

    def _read_at(self, target):
        if self.cap.set(cv2.CAP_PROP_POS_FRAMES, target):
            _, frame = self.cap.read()
            return frame
        if target == 0:
            self.cap.release()
            self.cap = cv2.VideoCapture(self.video_path)
            _, frame = self.cap.read()
            return frame
        return None

    def _seek_frame(self, target):
        if self.frame_slots is not None:
            return self._read_sparse_frame(target), target
        frame = self._read_at(target)
        if frame is not None or target == 0:
            return frame, target
        # Some containers advertise a tail beyond the last readable frame.
        low, high, actual = 0, target - 1, None
        while low <= high and not self.stopped and not self._seek_requests:
            middle = (low + high) // 2
            if self._read_at(middle) is None:
                high = middle - 1
            else:
                actual = middle
                low = middle + 1
        return (None, target) if actual is None else (self._read_at(actual), actual)

    def _emit_frame(self, cv_frame, frame_index):
        self.frameReady.emit(self._to_qimage(cv_frame), frame_index)

    def _to_qimage(self, cv_frame):
        rgb = cv2.cvtColor(cv_frame, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        return QImage(rgb.data, w, h, ch * w, QImage.Format_RGB888).copy()

    @pyqtSlot()
    def stop(self):
        self.stopped = True
        self.playing = False
        self._wake.set()

    @pyqtSlot()
    def play(self):
        self._next_deadline_ms = self._timer.elapsed()
        self.playing = True
        self._wake.set()

    @pyqtSlot()
    def pause(self):
        self.playing = False

    def seek(self, frame_index: int, resume_frame: int, *, slot=None):
        self.pause()
        self._seek_id += 1
        if slot is None:
            slot = frame_index
        self._seek_requests.append((self._seek_id, frame_index, slot, resume_frame))
        self._wake.set()
        return self._seek_id

    @pyqtSlot(float)
    def set_speed(self, speed: float):
        self.speed = max(0.1, float(speed))
        ## playback fix ##
        self._next_deadline_ms = self._timer.elapsed()
        ##################

# ------------------------------ Video Viewer (zoom/pan) ------------------------------
class VideoFileDelegate(QStyledItemDelegate):
    """Keep the open video distinct from the selection used by Load video."""
    def paint(self, painter, option, index):
        if not index.data(Qt.UserRole):
            return super().paint(painter, option, index)
        painter.save()
        rect = option.rect
        painter.fillRect(rect, QColor("#dbeafe"))
        painter.fillRect(rect.left(), rect.top(), 4, rect.height(), QColor("#2563d4"))
        font = QFont(option.font)
        font.setWeight(QFont.DemiBold)
        font.setPixelSize(12)
        painter.setFont(font)
        badge = rect.adjusted(0, 5, -8, -5)
        badge.setLeft(badge.right() - painter.fontMetrics().horizontalAdvance("Loaded") - 15)
        painter.setRenderHint(painter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#215dc4"))
        painter.drawRoundedRect(badge, 5, 5)
        painter.setPen(Qt.white)
        painter.drawText(badge, Qt.AlignCenter, "Loaded")
        font = QFont(option.font)
        font.setWeight(QFont.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor("#123f85"))
        name = rect.adjusted(10, 0, 0, 0)
        name.setRight(badge.left() - 8)
        text = painter.fontMetrics().elidedText(index.data(), Qt.ElideMiddle, name.width())
        painter.drawText(name, Qt.AlignLeft | Qt.AlignVCenter, text)
        painter.restore()


class VideoViewer(QGraphicsView):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setViewportUpdateMode(QGraphicsView.MinimalViewportUpdate)
        self.setOptimizationFlag(QGraphicsView.DontAdjustForAntialiasing, True)
        self.setOptimizationFlag(QGraphicsView.DontSavePainterState, True)
        self._panning = False
        self._last = None
        self._base = 1.0
        self._zoom = 1.0
        self._content_w = 0
        self._content_h = 0

    def wheelEvent(self, e):
        step_up, step_dn = 1.25, 0.8
        factor = step_up if e.angleDelta().y() > 0 else step_dn
        self._zoom = max(1.0, self._zoom * factor)
        self._apply_transform()
        e.accept()

    def reset_to_100(self):
        self._zoom = 1.0
        self.update_fit_base()
        self._apply_transform()

    def set_content_size(self, w: int, h: int):
        """Update the fit-to-view base scale from the video frame size."""
        self._content_w, self._content_h = int(w), int(h)
        self.update_fit_base()
        self._apply_transform()

    def update_fit_base(self):
        """Compute the base scale that fits the content in the viewport."""
        vw, vh = self.viewport().width(), self.viewport().height()
        if self._content_w > 0 and self._content_h > 0 and vw > 0 and vh > 0:
            sx = vw / self._content_w
            sy = vh / self._content_h
            self._base = min(sx, sy)
        else:
            self._base = 1.0

    def _apply_transform(self):
        t = QTransform()
        scale = self._base * self._zoom
        t.scale(scale, scale)
        self.setTransform(t)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.update_fit_base()
        self._apply_transform()

    def mousePressEvent(self, e):
        if e.button() == Qt.MiddleButton or (e.button() == Qt.LeftButton and (e.modifiers() & Qt.ControlModifier)):
            self.setCursor(Qt.ClosedHandCursor)
            self._panning, self._last = True, e.pos()
            e.accept()
        else:
            super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._panning and (e.buttons() & (Qt.MiddleButton | Qt.LeftButton)):
            d = e.pos() - self._last
            self._last = e.pos()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - d.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - d.y())
            e.accept()
        else:
            super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._panning and (e.button() in (Qt.MiddleButton, Qt.LeftButton)):
            self._panning = False
            self.setCursor(Qt.ArrowCursor)
            e.accept()
        else:
            super().mouseReleaseEvent(e)


# ------------------------------ Main Window ------------------------------
class RecordingLimitInput(QSpinBox):
    def stepBy(self, steps):
        # The limit is edited as text, never stepped with keys or the wheel.
        pass

    def wheelEvent(self, event):
        event.ignore()


class EraseLabelsDialog(QDialog):
    """Select behaviors and an inclusive CSV frame interval without modifying labels."""

    def __init__(self, window):
        super().__init__(window)
        self.video = window
        self.setWindowTitle("Erase labels")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        heading = QLabel("Erase labels")
        heading.setStyleSheet("font-size: 18px; font-weight: 600;")
        layout.addWidget(heading)
        scope = QHBoxLayout()
        self.custom = QRadioButton("Selected range")
        self.full = QRadioButton("Entire video")
        self.custom.setChecked(True)
        scope.addWidget(self.custom)
        scope.addWidget(self.full)
        scope.addStretch()
        layout.addLayout(scope)

        self.bounds = QWidget()
        grid = QGridLayout(self.bounds)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.addWidget(QLabel("CSV frame"), 0, 1)
        grid.addWidget(QLabel("Time (mm:ss.mmm)"), 0, 2)
        self.frames, self.times = [], []
        selected = window.slider.selection or (window._current_position, window._current_position)
        for i, name in enumerate(("Start", "End")):
            frame = QSpinBox()
            frame.setRange(0, window.total_frames - 1)
            frame.setValue(selected[i])
            clock = QLineEdit(self._timestamp(frame.value()))
            clock.setToolTip("Enter mm:ss or mm:ss.mmm. Times snap to the nearest CSV frame.")
            current = QPushButton("Use current")
            self.frames.append(frame)
            self.times.append(clock)
            frame.valueChanged.connect(lambda _, n=i: self._sync_frame(n))
            clock.textChanged.connect(lambda _, n=i: self._sync_time(n))
            clock.editingFinished.connect(lambda n=i: self._normalize_time(n))
            current.clicked.connect(lambda _, n=i: self._use_current(n))
            grid.addWidget(QLabel(name), i+1, 0)
            grid.addWidget(frame, i+1, 1)
            grid.addWidget(clock, i+1, 2)
            grid.addWidget(current, i+1, 3)
        layout.addWidget(self.bounds)
        self.range_info = QLabel()
        layout.addWidget(self.range_info)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("<b>Behaviors</b>"))
        controls.addStretch()
        for label, checked in (("Select all", True), ("Clear selection", False)):
            button = QPushButton(label)
            button.clicked.connect(lambda _, value=checked: self._select_all(value))
            controls.addWidget(button)
        layout.addLayout(controls)
        self.table = QTableWidget(len(window.behaviors), 3)
        self.table.setHorizontalHeaderLabels(["Behavior", "In range", "CSV total"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in (1, 2):
            self.table.setColumnWidth(col, max(105, self.fontMetrics().horizontalAdvance(self._timestamp(window.total_frames)) + 20))
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.Fixed)
        self.table.verticalHeader().hide()
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.checks = []
        for i, name in enumerate(window.behaviors):
            check = QCheckBox(name.replace("&", "&&"))
            check.setToolTip(name)
            check.setStyleSheet("padding-left: 6px;")
            self.checks.append(check)
            self.table.setCellWidget(i, 0, check)
            self.table.setItem(i, 1, QTableWidgetItem())
            self.table.setItem(i, 2, QTableWidgetItem(self._timestamp(window.frame_flags[i].count(1))))
            for col in (1, 2):
                self.table.item(i, col).setTextAlignment(Qt.AlignCenter)
            check.toggled.connect(self._update_summary)
        self.table.setMinimumHeight(40 + min(5, len(self.checks)) * self.table.verticalHeader().defaultSectionSize())
        layout.addWidget(self.table)
        self.summary = QLabel()
        self.summary.setStyleSheet("background: #fff0eb; color: #8a311e; padding: 9px; border-radius: 4px;")
        layout.addWidget(self.summary)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.review = QPushButton("Review erase...")
        self.review.setStyleSheet("QPushButton { padding: 7px 14px; border-radius: 4px; background: #e0e3e6; }"
                                  "QPushButton:enabled { background: #a63821; color: white; }")
        self.review.clicked.connect(self._confirm)
        buttons.addWidget(cancel)
        buttons.addWidget(self.review)
        layout.addLayout(buttons)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.full.toggled.connect(self._refresh)
        self._refresh()

    def _timestamp(self, frame):
        return self.video._fmt_ms(self.video._frame_ms(frame), precise=True)

    def _time_frame(self, i):
        match = re.fullmatch(r"(\d{1,7}):([0-5]\d)(?:\.(\d{1,3}))?", self.times[i].text().strip())
        if match:
            minutes, seconds, fraction = match.groups()
            ms = (int(minutes) * 60 + int(seconds)) * 1000 + int((fraction or "").ljust(3, "0"))
            frame = round(ms * self.video.fps / 1000)
            if 0 <= frame < self.video.total_frames:
                return frame
        return None

    def _sync_frame(self, i):
        with QSignalBlocker(self.times[i]):
            self.times[i].setText(self._timestamp(self.frames[i].value()))
        self._refresh()

    def _sync_time(self, i):
        frame = self._time_frame(i)
        if frame is not None:
            with QSignalBlocker(self.frames[i]):
                self.frames[i].setValue(frame)
        self._refresh()

    def _normalize_time(self, i):
        if self._time_frame(i) is not None:
            self._sync_frame(i)

    def _use_current(self, i):
        self.frames[i].setValue(self.video._current_position)
        self._sync_frame(i)

    def _select_all(self, checked):
        for check in self.checks:
            with QSignalBlocker(check):
                check.setChecked(checked)
        self._update_summary()

    def _refresh(self):
        full = self.full.isChecked()
        self.bounds.setVisible(not full)
        first, last = (0, self.video.total_frames - 1) if full else (f.value() for f in self.frames)
        self.interval = (first, last + 1)
        self.error = ""
        if not full and any(self._time_frame(i) is None for i in range(2)):
            self.error = "Enter a time within the video using mm:ss.mmm."
        elif first > last:
            self.error = "End must be at or after Start."
        self.range_info.setText(f"Frames {first:,} to {last:,} inclusive    |    {self._timestamp(last-first+1)}" if not self.error else "")
        self.counts = []
        for i, flags in enumerate(self.video.frame_flags):
            count = flags.count(1, first, last+1) if not self.error else 0
            self.counts.append(count)
            self.table.item(i, 1).setText(self._timestamp(count) if not self.error else "-")
        self._update_summary()

    def _update_summary(self):
        self.selected = [i for i, check in enumerate(self.checks) if check.isChecked()]
        count = sum(self.counts[i] for i in self.selected)
        self.review.setEnabled(count > 0)
        if self.error:
            message = self.error
        elif not self.selected:
            message = "Select one or more behaviors."
        elif not count:
            message = "No labels to erase in this selection."
        else:
            message = f"Selected behaviors: {len(self.selected)}    |    Labels to erase: {count:,}"
        self.summary.setText(message)

    def _confirm(self):
        if not self.review.isEnabled():
            return
        start, stop = self.interval
        scope = "the entire video" if (start, stop) == (0, self.video.total_frames) else f"frames {start:,} to {stop-1:,} inclusive"
        box = QMessageBox(self)
        box.setWindowTitle("Confirm erase")
        box.setIcon(QMessageBox.Warning)
        box.setTextFormat(Qt.PlainText)
        box.setText(f"Erase labels from {scope}?")
        names = ", ".join(self.video.behaviors[i] for i in self.selected)
        count = sum(self.counts[i] for i in self.selected)
        box.setInformativeText(f"{names}\n{count:,} labels will be removed.\n\nThe saved CSV stays unchanged until export.")
        erase = box.addButton("Erase labels", QMessageBox.DestructiveRole)
        cancel = box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec_()
        if box.clickedButton() is erase:
            self.accept()


# Qt can report either the base key or the resulting symbol on Korean/US keyboards.
SHIFTED_KEYS = str.maketrans("!@#$%^&*()_+{}|:\"<>?~", "1234567890-=[]\\;',./`")


def reserved_for_erase(key):
    return key == Qt.Key_Shift or key in SHIFTED_KEYS


class KeySlotsDialog(QDialog):
    """Keep edits local until Apply. A key is captured only on explicit request."""
    def __init__(self, window):
        super().__init__(window)
        self.setWindowTitle("Key slots")
        self.setMinimumWidth(488)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        header = QLabel("Key slots")
        header.setStyleSheet("font-size: 18px; font-weight: 600;")
        layout.addWidget(header)
        note = QLabel("Apply saves shortcuts by slot for future sessions. "
                      "Behavior assignments are not saved with the keys.")
        note.setWordWrap(True)
        note.setStyleSheet("background: #e5efff; color: #1b4f98; padding: 7px; border-radius: 4px;")
        layout.addWidget(note)
        self.message = QLabel("Choose a behavior, then click its key to change it.")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        grid = QGridLayout()
        layout.addLayout(grid)
        grid.setColumnStretch(1, 1)
        for i, title in enumerate(("Slot", "Behavior", "Shortcut")):
            heading = QLabel(title)
            heading.setObjectName("caption")
            grid.addWidget(heading, 0, i)
        self.combos, self.buttons = [], []
        self.keys = [sl['key'] for sl in window.slots]
        self.capturing = None
        for i, sl in enumerate(window.slots):
            combo = Selector()
            combo.addItem("Unassigned")
            combo.addItems(window.behaviors)
            combo.setCurrentIndex(0 if sl['behavior'] is None else sl['behavior']+1)
            combo.setSizeAdjustPolicy(Selector.AdjustToMinimumContentsLengthWithIcon)
            self.combos.append(combo)
            button = QPushButton()
            button.setMinimumWidth(100)
            self.buttons.append(button)
            self._show_key(i)
            button.clicked.connect(lambda _, n=i: self.capture(n))
            grid.addWidget(QLabel(f"{i+1:02d}"), i+1, 0)
            grid.addWidget(combo, i+1, 1)
            grid.addWidget(button, i+1, 2)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        reset = QPushButton("Reset 1–0")
        reset.setToolTip("Reset shortcuts to 1 through 9 and 0 without changing behaviors.")
        reset.clicked.connect(self.reset_keys)
        actions.addWidget(reset)
        actions.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        apply = QPushButton("Apply")
        apply.setObjectName("primary")
        apply.clicked.connect(self.apply_slots)
        actions.addWidget(apply)
        for btn in self.findChildren(QPushButton):
            btn.setAutoDefault(False)

    def reset_keys(self):
        self._cancel_capture()
        for i in range(len(self.keys)):
            self.keys[i] = (Qt.Key_0 + (i+1) % 10, 0)
            self._show_key(i)

    def _show_key(self, i):
        self.buttons[i].setText(QKeySequence(self.keys[i][0]).toString().replace("&", "&&") if self.keys[i] else "Set key")

    def capture(self, index):
        self._cancel_capture()
        self.capturing = index
        self.buttons[index].setText("Press key...")
        self.message.setText("Press a key without Shift. Shift + key erases a label. Esc cancels.")
        self.setFocus()

    def _cancel_capture(self):
        if self.capturing is not None:
            self._show_key(self.capturing)
            self.capturing = None
        self.message.setText("Choose a behavior, then click its key to change it.")

    def keyPressEvent(self, event):
        if self.capturing is None:
            return super().keyPressEvent(event)
        key = event.key()
        if event.isAutoRepeat():
            return
        if key == Qt.Key_Escape:
            self._cancel_capture()
            return
        if event.modifiers() & Qt.ShiftModifier or reserved_for_erase(key):
            self.message.setText("Shift is reserved for erasing. Press a key without Shift or Esc to cancel.")
            return
        if key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Space, Qt.Key_Control,
                   Qt.Key_Meta, Qt.Key_Alt, Qt.Key_Tab, Qt.Key_unknown):
            self.message.setText("This key is reserved. Choose another key or press Esc.")
            return
        self.keys[self.capturing] = (key, event.nativeScanCode())
        self._cancel_capture()

    def apply_slots(self):
        self._cancel_capture()
        used, shortcuts = set(), {}
        for i, combo in enumerate(self.combos):
            bi = combo.currentIndex()
            if not self.keys[i] or reserved_for_erase(self.keys[i][0]):
                self.message.setText(f"Slot {i+1} needs a key without Shift.")
                return
            if self.keys[i][0] in shortcuts:
                self.message.setText(f"Slots {shortcuts[self.keys[i][0]]} and {i+1} need different shortcuts.")
                return
            shortcuts[self.keys[i][0]] = i+1
            if bi and bi in used:
                self.message.setText(f"Check slot {i+1}. Each behavior can be assigned only once.")
                return
            used.add(bi)
        self.accept()


class OverwriteEdit(QUndoCommand):
    """Undo one uninterrupted pass, including all simultaneous behavior keys."""
    def __init__(self, columns, start, indices):
        super().__init__()
        self.columns = columns
        self.start = self.stop = start
        self.before = {i: bytearray() for i in indices}

    def extend(self, stop):
        for i, original in self.before.items():
            original.extend(self.columns[i][self.stop:stop])
        self.stop = stop

    def finish(self):
        self.after = {i: self.columns[i][self.start:self.stop] for i in self.before}
        self.setText(f"Overwrite labels on F{self.start:,} - F{self.stop-1:,}")
        return self.after != self.before

    def redo(self):
        for i, values in self.after.items():
            self.columns[i][self.start:self.stop] = values

    def undo(self):
        for i, values in self.before.items():
            self.columns[i][self.start:self.stop] = values


class LabelEdit(QUndoCommand):
    """One user operation on a half-open interval of the CSV columns."""
    def __init__(self, columns, start, before, value):
        size = len(next(iter(before.values())))
        super().__init__(f"{'Add' if value else 'Clear'} labels on F{start:,} - F{start+size-1:,}")
        self.columns, self.start, self.before, self.value = columns, start, before, value

    def redo(self):
        for i, old in self.before.items():
            self.columns[i][self.start:self.start+len(old)] = bytes([self.value]) * len(old)

    def undo(self):
        for i, old in self.before.items():
            self.columns[i][self.start:self.start+len(old)] = old


def video_info(path, resume_at=None):
    cap = cv2.VideoCapture(path)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if not cap.isOpened() or not isfinite(fps) or fps <= 0 or not 0 < count <= 2147483647:
            raise ValueError("Invalid video metadata")
        slots = sparse_avi_frame_slots(path, count)
        if resume_at is not None:
            if not 0 <= resume_at < count or not cap.read()[0]:
                raise ValueError("Unreadable video")
            if resume_at and slots is None:
                if not cap.set(cv2.CAP_PROP_POS_FRAMES, resume_at) or not cap.read()[0]:
                    raise ValueError("Unreadable saved frame")
        return fps, count, slots
    finally:
        cap.release()


def read_csv_labels(path, total_frames, frame_slots, *, restoring=False):
    """Parse into temporary columns so failed reads do not change the editor."""
    with open(path, encoding="utf-8-sig", newline="") as fp:
        reader = csv.reader(fp, strict=restoring)
        timeline = False
        for row in reader:
            if row and row[0].strip().lower() == "frame":
                break
            if row[:2] == ["Frame basis", "Timeline"]:
                timeline = True
        else:
            raise ValueError("No header 'Frame,...' found.")
        columns = {}
        for i, name in enumerate(row[1:], start=1):
            if name.strip():
                columns.setdefault(name.strip(), i)
        if not columns:
            raise ValueError("No behavior columns found.")
        width = len(row)
        if restoring and len(columns) != width-1:
            raise ValueError("Invalid behavior columns")
        flags = [bytearray(total_frames) for _ in columns]
        legacy = frame_slots if not timeline else None
        skipped = loaded = 0
        for row in reader:
            if not row:
                continue
            try:
                frame = int(row[0])
            except ValueError:
                if restoring:
                    raise
                continue
            if restoring and (len(row) != width or any(s.strip() not in ("0", "1") for s in row[1:])):
                raise ValueError("Invalid label data")
            if not 0 <= frame < total_frames:
                if restoring:
                    raise ValueError("Frame outside video")
                skipped += 1
                continue
            # Older sparse AVI exports use decoded image numbers rather than time slots.
            if legacy is not None:
                if frame >= len(legacy):
                    continue
                start = legacy[frame]
                end = legacy[frame+1] if frame+1 < len(legacy) else total_frames
            else:
                start, end = frame, frame+1
            for values, column in zip(flags, columns.values()):
                if column < len(row):
                    values[start:end] = bytes([int(row[column].strip() == "1")]) * (end-start)
            loaded += 1
        if restoring and not loaded:
            raise ValueError("No frame data")
        return list(columns), flags, legacy is not None, skipped


class MainWindow(QMainWindow):
    SLOTS = 10

    def __init__(self, settings=None, recovery_dir=None):
        super().__init__()
        self.settings = settings
        self.shortcuts = self._read_shortcuts()
        previous = self._read_setup("behavior_setup") or self._read_setup("last_session")
        self.behavior_names = previous["names"] if previous else []
        self.working_setup = None
        self.recovery_dir = Path(recovery_dir) if recovery_dir is not None else None
        self._draft = self._writer = None
        self._autosave_pending = False
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setTimerType(Qt.PreciseTimer)
        self._autosave_timer.setInterval(60_000)
        self._autosave_timer.timeout.connect(self._autosave)
        self.setWindowTitle(f"MBTI {VERSION}  |  Behavior annotation")
        self.setMinimumSize(1200, 800)
        self.setStyleSheet(STYLE)
        w = QWidget()
        self.setCentralWidget(w)
        root = QHBoxLayout(w)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        stage = QWidget()
        stage.setObjectName("stage")
        self.panes = PaneSplitter(Qt.Horizontal)
        root.addWidget(self.panes)
        self.panes.addWidget(stage)
        self.stage = stage
        deck = QVBoxLayout(stage)
        deck.setContentsMargins(0, 0, 0, 0)
        deck.setSpacing(0)
        bar = QHBoxLayout()
        bar.setContentsMargins(18, 10, 16, 10)
        bar.setSpacing(8)
        mark = QLabel()
        mark.setPixmap(symbol("logo", "#215fca").pixmap(24, 24))
        bar.addWidget(mark)
        brand = QLabel("MBTI")
        brand.setObjectName("brand")
        bar.addWidget(brand)
        bar.addSpacing(6)
        self.video_title = QLabel("No video loaded")
        self.video_title.setTextFormat(Qt.PlainText)
        self.video_title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        bar.addWidget(self.video_title, 1)
        self.combo_preview_quality = Selector()
        self.combo_preview_quality.setObjectName("quality")
        self.combo_preview_quality.addItems(["Original", "Preview 85%", "Preview 70%"])
        self.combo_preview_quality.setToolTip("Preview resolution")
        bar.addWidget(self.combo_preview_quality)
        fit = QPushButton(symbol("fit"), "Fit")
        fit.setToolTip("Reset zoom and fit video")
        bar.addWidget(fit)
        deck.addLayout(bar)
        self.view = VideoViewer()
        fit.clicked.connect(self.view.reset_to_100)
        self.view.setObjectName("viewer")
        self.video_panes = PaneSplitter(Qt.Vertical)
        deck.addWidget(self.video_panes, 1)
        self.view.setMinimumHeight(140)
        self.video_panes.addWidget(self.view)
        self.scene = self.view.scene()
        self.pix_item = QGraphicsPixmapItem()
        self.scene.addItem(self.pix_item)
        self.empty_title = QLabel("Open a video folder", self.view.viewport())
        self.empty_title.setObjectName("emptyTitle")
        self.empty_title.setAlignment(Qt.AlignCenter)
        self.empty_open = QPushButton("Open folder", self.view.viewport())
        self.empty_open.setObjectName("primary")
        self.empty_open.clicked.connect(self.open_folder_dialog)

        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        self.panes.addWidget(sidebar)
        self.panes.setStretchFactor(0, 1)
        self.panes.setStretchFactor(1, 0)
        self.panes.handle(1).setToolTip("Drag to resize the side panel")
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(10, 8, 10, 10)
        self.navigation = QTabWidget()
        self.navigation.setDocumentMode(True)
        self.navigation.setUsesScrollButtons(False)
        self.navigation.setElideMode(Qt.ElideNone)
        self.navigation.tabBar().setExpanding(True)
        self.navigation.tabBar().setDrawBase(False)
        side_layout.addWidget(self.navigation)

        # The tabs stay put while each page scrolls independently.
        self.g_file = QWidget()
        self.g_file.setObjectName("listPage")
        self.navigation.addTab(self.g_file, "Video files")
        f = QVBoxLayout(self.g_file)
        f.setContentsMargins(10, 12, 10, 10)
        f.setSpacing(8)
        search = QHBoxLayout()
        self.video_search = QLineEdit()
        self.video_search.setPlaceholderText("Search video files")
        self.video_search.setClearButtonEnabled(True)
        self.video_search.setAccessibleName("Search video files")
        self.video_count = QLabel("0 files")
        self.video_count.setObjectName("caption")
        search.addWidget(self.video_search, 1)
        search.addWidget(self.video_count)
        f.addLayout(search)
        self.btn_open_folder = QPushButton("Open folder")
        self.list_videos = QListWidget()
        self.list_videos.setItemDelegate(VideoFileDelegate(self.list_videos))
        self._loaded_video_file = None
        self._loaded_video_item = None
        self.list_videos.setUniformItemSizes(True)
        self.list_videos.setTextElideMode(Qt.ElideMiddle)
        self.list_videos.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.btn_load_video = QPushButton("Load video")
        self.btn_load_video.setObjectName("primary")
        self.btn_load_video.setEnabled(False)
        f.addWidget(self.list_videos, 1)
        file_buttons = QHBoxLayout()
        file_buttons.addWidget(self.btn_open_folder)
        file_buttons.addWidget(self.btn_load_video)
        f.addLayout(file_buttons)

        self.recording_tab = QScrollArea()
        self.recording_tab.setWidgetResizable(True)
        self.recording_tab.setFrameShape(QScrollArea.NoFrame)
        self.navigation.addTab(self.recording_tab, "Behavior recording")
        self.inspector = QWidget()
        self.inspector.setObjectName("inspector")
        self.recording_tab.setWidget(self.inspector)
        r = QVBoxLayout(self.inspector)
        r.setContentsMargins(0, 8, 0, 0)
        r.setSpacing(8)

        # Group: Behaviors (input line -> set)
        self.g_beh = QGroupBox("Behaviors"); r.addWidget(self.g_beh)
        b = QVBoxLayout(self.g_beh)
        b.setContentsMargins(10, 8, 10, 10)
        hl = QHBoxLayout()
        self.edit_behaviors = QLineEdit(); self.edit_behaviors.setPlaceholderText("Enter behaviors, comma-separated")
        self.btn_set_behaviors = QPushButton("Set")
        self.btn_set_behaviors.setToolTip("Create a new, empty set of behavior labels")
        hl.addWidget(self.edit_behaviors); hl.addWidget(self.btn_set_behaviors)
        b.addLayout(hl)

        self.g_rec = QGroupBox("Recording")
        r.addWidget(self.g_rec)
        rec = QGridLayout(self.g_rec)
        rec.setContentsMargins(10, 8, 10, 10)
        rec.setVerticalSpacing(6)
        rec.setColumnStretch(1, 1)
        self.capture_modes = QButtonGroup(self)
        self.live_mode = QPushButton("Live")
        self.interval_mode = QPushButton("Interval")
        self.live_mode.setToolTip("Labels follow held keys during playback. Recording ends at the limit.")
        self.interval_mode.setToolTip("Hold a key, step or play, then release to label both endpoints and "
                                      "every frame between. Playback pauses at the limit. Esc cancels.")
        modes = QHBoxLayout()
        modes.setSpacing(3)
        for index, btn in enumerate((self.live_mode, self.interval_mode)):
            btn.setObjectName("captureMode")
            btn.setCheckable(True)
            self.capture_modes.addButton(btn, index)
            modes.addWidget(btn)
        self.live_mode.setChecked(True)
        rec.addLayout(modes, 0, 0, 1, 4)
        self.record_mode = Selector()
        self.record_mode.addItems(["Add labels", "Overwrite labels"])
        rec.addWidget(self.record_mode, 1, 0, 1, 2)
        self.check_record = QPushButton(symbol("record", "#ffffff"), "Record labels")
        self.check_record.setObjectName("record")
        self.check_record.setCheckable(True)
        self.check_record.setToolTip("Start or stop labeling. Use Play to advance the video.")
        rec.addWidget(self.check_record, 1, 2, 1, 2)
        self.spin_limit = RecordingLimitInput()
        self.spin_limit_sec = RecordingLimitInput()
        self.limit_controls = QWidget()
        limit_row = QHBoxLayout(self.limit_controls)
        limit_row.setContentsMargins(0, 0, 0, 0)
        limit_row.setSpacing(4)
        limit_row.addWidget(QLabel("Limit"))
        for field, maximum, suffix, unit in ((self.spin_limit, 999, " min", "minutes"),
                                             (self.spin_limit_sec, 59, " sec", "seconds")):
            field.setRange(0, maximum)
            field.setSuffix(suffix)
            field.setButtonSymbols(QSpinBox.NoButtons)
            field.setAccessibleName(f"Recording limit in {unit}")
            field.setToolTip(f"Recording limit in {unit} (0-{maximum})")
            field.setAlignment(Qt.AlignCenter)
            limit_row.addWidget(field, 1)
        self.spin_limit.setValue(1)
        self.lbl_rec_total_title = QLabel("Session  00:00.000")
        rec.addWidget(self.lbl_rec_total_title, 2, 0, 1, 2)
        rec.addWidget(self.limit_controls, 2, 2, 1, 2)
        self.selection_limit = QLabel()
        self.selection_limit.setAlignment(Qt.AlignCenter)
        self.selection_limit.setStyleSheet("background: #e5efff; color: #1b4f98; font-weight: 600; border-radius: 4px; padding: 5px;")
        self.selection_limit.hide()
        rec.addWidget(self.selection_limit, 2, 2, 1, 2)
        self.mode_hint = QLabel()
        self.mode_hint.setAlignment(Qt.AlignCenter)
        rec.addWidget(self.mode_hint, 3, 0, 1, 4)
        self.btn_slots = QPushButton("Key slots...")
        self.btn_slots.clicked.connect(self.configure_slots)
        self.review_title = QLabel("Frame review")
        self.review_title.setObjectName("section")
        self.review_title.setToolTip("Pause and click ON or OFF to edit just this frame.")
        rec.addWidget(self.review_title, 4, 0, 1, 2)
        rec.addWidget(self.btn_slots, 4, 2, 1, 2)
        for col, text in enumerate(("Key", "Behavior", "Frame", "CSV total")):
            header = QLabel(text)
            header.setObjectName("caption")
            header.setAlignment((Qt.AlignLeft if col == 1 else Qt.AlignCenter) | Qt.AlignVCenter)
            rec.addWidget(header, 5, col)
        self.slot_ui = []
        for i in range(self.SLOTS):
            keylab = QLabel("-")
            keylab.setObjectName("shortcut")
            keylab.setAlignment(Qt.AlignCenter)
            keylab.setFixedWidth(48)
            name = QLabel()
            name.setTextFormat(Qt.PlainText)
            name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            switch = QPushButton("OFF")
            switch.setObjectName("toggle")
            switch.setCheckable(True)
            switch.setToolTip("Toggle this behavior on the current CSV frame")
            switch.clicked.connect(lambda _, index=i: self.toggle_frame_label(index))
            title = QLabel("--:--.---")
            title.setObjectName("total")
            title.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            title.setMinimumWidth(90)
            title.setToolTip("Total labeled time across the video (mm:ss.mmm)")
            for col, widget in enumerate((keylab, name, switch, title)):
                rec.addWidget(widget, 6+i, col)
            self.slot_ui.append(dict(name=name, switch=switch, keylab=keylab, title=title))
        bottom = 6 + self.SLOTS
        self.check_overlay = QCheckBox("Show overlay"); self.check_overlay.setChecked(True)
        self.check_erase = QCheckBox("Erase mode")
        self.check_erase.setToolTip("Keep erasing with plain behavior keys. Shift + key also erases when this is off.")
        self.check_erase.toggled.connect(self._update_mode_hint)
        shortcuts = QHBoxLayout()
        shortcuts.addWidget(self.check_overlay)
        shortcuts.addStretch()
        shortcuts.addWidget(self.check_erase)
        shortcuts.addStretch()
        erase_hint = QLabel("Shift + key to erase")
        erase_hint.setObjectName("caption")
        erase_hint.setToolTip("Hold Shift when pressing a behavior key to erase only that behavior.")
        shortcuts.addWidget(erase_hint)
        rec.addLayout(shortcuts, bottom, 0, 1, 4)
        self.btn_erase_range = QPushButton("Erase labels...")
        self.btn_erase_range.setObjectName("erase")
        self.btn_erase_range.setToolTip("Pause and choose behaviors to erase by time or CSV frame.")
        self.btn_erase_range.clicked.connect(self.erase_range)
        self.history = QUndoStack(self)
        self.history.setUndoLimit(20)
        self.history.indexChanged.connect(self._history_changed)
        self.btn_undo = QPushButton("Undo")
        self.btn_redo = QPushButton("Redo")
        self.btn_undo.clicked.connect(self.history.undo)
        self.btn_redo.clicked.connect(self.history.redo)
        rec.addWidget(self.btn_erase_range, bottom+1, 0, 1, 2)
        edits = QHBoxLayout()
        edits.addWidget(self.btn_undo)
        edits.addWidget(self.btn_redo)
        rec.addLayout(edits, bottom+1, 2, 1, 2)

        # Group: Bookmarks
        self.g_bm = QWidget()
        self.g_bm.setObjectName("listPage")
        self.navigation.addTab(self.g_bm, "Bookmarks")
        bm = QVBoxLayout(self.g_bm)
        bm.setContentsMargins(10, 12, 10, 10)
        bm.setSpacing(8)
        self.list_bookmarks = QListWidget()
        self.list_bookmarks.setUniformItemSizes(True)
        bmhl = QHBoxLayout()
        self.btn_add_bm = QPushButton("Add")
        self.btn_go_bm  = QPushButton("Go to")
        self.btn_del_bm = QPushButton("Delete")
        bmhl.addWidget(self.btn_add_bm); bmhl.addWidget(self.btn_go_bm); bmhl.addWidget(self.btn_del_bm)
        bm.addWidget(self.list_bookmarks, 1); bm.addLayout(bmhl)

        # Group: Data
        self.g_data = QGroupBox("Label file"); r.addWidget(self.g_data)
        data_layout = QVBoxLayout(self.g_data)
        data_layout.setContentsMargins(10, 8, 10, 10)
        data_layout.setSpacing(3)
        self.lbl_csv = QLabel("No video loaded")
        self.lbl_csv.setTextFormat(Qt.PlainText)
        self.lbl_csv.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        data_layout.addWidget(self.lbl_csv)
        dl = QHBoxLayout()
        data_layout.addLayout(dl)
        self.btn_import = QPushButton("Import CSV")
        self.btn_export = QPushButton("Export CSV")
        self.btn_export.setObjectName("primary")
        self.btn_preview = QPushButton("Preview")
        dl.addWidget(self.btn_import); dl.addWidget(self.btn_preview); dl.addWidget(self.btn_export)

        r.addStretch()
        sidebar.setMinimumWidth(max(355, self.inspector.minimumSizeHint().width() + 20
                                    + self.recording_tab.verticalScrollBar().sizeHint().width()))
        self.panes.setSizes([800, 394])
        self._build_player(self.video_panes)
        self.video_panes.setStretchFactor(0, 1)
        self.video_panes.setStretchFactor(1, 0)
        self.video_panes.handle(1).setToolTip("Drag to resize the video and timeline")
        self._track_height = Timeline.DEFAULT_ROW_HEIGHT
        self.video_panes.splitterMoved.connect(self._track_resized)
        self.slider.rowsChanged.connect(self._fit_tracks)

        # State
        self.video_thread = None
        self.video_loaded = False
        self.video_folder = ""
        self.current_video_path = None
        self.default_csv_path = None
        self.csv_path = None
        self.current_frame_idx = 0
        self._current_position = 0
        self._frame_slots = None
        self.fps = 30.0
        self.total_frames = 0
        self.recording = False
        self.record_start_position = None
        self.record_total_ms = 0
        self.record_limit_end_position = None
        self._recording_selection = False
        self._record_arming_pending = False
        self._overwrite_edit = None
        self._overwrite_next = None
        self._auto_cleared = set()
        self._fit_initialized = False
        self.data_modified = False
        self._csv_caption = self.lbl_csv.text()
        self.is_playing = False
        self._at_video_end = False
        self._pending_seek = None
        # Windows can stop repeating a held arrow when another key is used.
        # Interval navigation has its own repeat cycle until the arrow is up.
        self._held_arrow = None
        self._arrow_timer = QTimer(self)
        self._arrow_timer.setTimerType(Qt.PreciseTimer)
        self._arrow_timer.timeout.connect(self._repeat_arrow)

        self.behaviors = []
        self.frame_flags = []           # [n_behaviors][total_frames]

        # Behavior key slots
        self.slots = [{'key': None, 'behavior': None, 'pressed': False,
                       'last_position': None} for _ in range(self.SLOTS)]
        self.key_to_slot = {}  # (qt_key, scan) -> slot_idx
        self.overlay_labels = [BehaviorBadge(self.view.viewport()) for _ in range(self.SLOTS)]
        self.check_overlay.toggled.connect(self._position_overlays)
        self._position_overlays()
        self.view.viewport().installEventFilter(self)

        # Connect
        self.btn_open_folder.clicked.connect(self.open_folder_dialog)
        self.video_search.textChanged.connect(self._filter_videos)
        self.video_search.returnPressed.connect(self.btn_load_video.click)
        self.list_videos.currentRowChanged.connect(lambda row: self.btn_load_video.setEnabled(row >= 0))
        self.btn_load_video.clicked.connect(self.load_selected_video)
        self.list_videos.itemDoubleClicked.connect(self.load_selected_video)
        self.btn_play.clicked.connect(self.toggle_play_pause)
        self.slider.setTracking(False)
        self.slider.sliderPressed.connect(self.on_slider_pressed)
        self.slider.sliderReleased.connect(self.on_slider_released)
        self.slider.valueChanged.connect(self.on_slider_value_changed)

        self.btn_set_behaviors.clicked.connect(self.define_behaviors)
        self.check_record.toggled.connect(self.on_record_toggled)
        self.spin_limit.valueChanged.connect(self._limit_changed)
        self.spin_limit_sec.valueChanged.connect(self._limit_changed)
        self.btn_add_bm.clicked.connect(self.add_bookmark)
        self.btn_go_bm.clicked.connect(self.jump_to_bookmark)
        self.list_bookmarks.itemDoubleClicked.connect(self.jump_to_bookmark)
        self.btn_del_bm.clicked.connect(self.delete_bookmark)
        self.btn_import.clicked.connect(self.import_labels)
        self.btn_export.clicked.connect(self.export_labels)
        self.btn_preview.clicked.connect(self.preview_result)
        self.spin_speed.valueChanged.connect(self.on_speed_changed)

        self.record_mode.currentIndexChanged.connect(self._change_record_mode)
        self.interval_mode.toggled.connect(self._change_capture_mode)
        self._reset_slots()
        self.update_ui_state()
        self.edit_behaviors.returnPressed.connect(self.btn_set_behaviors.click)
        self.setFocusPolicy(Qt.StrongFocus)
        self.apply_no_focus()
        ## playback fix ##
        self._ui_update_stride = 2
        self._last_ui_update_idx = -999
        ###################
        self._preview_scale_map = {0: 1.0, 1: 0.85, 2: 0.70}
        self._last_scene_size = None
        self.combo_preview_quality.currentIndexChanged.connect(self.on_preview_quality_changed)

    def _track_resized(self):
        if self.slider._rows:
            self._track_height = self.slider.ROW_HEIGHT

    def _fit_tracks(self):
        controls = self.g_play.layout()
        controls.invalidate()
        controls.activate()
        height = controls.sizeHint().height() + (self._track_height-Timeline.DEFAULT_ROW_HEIGHT)*self.slider._rows
        self.video_panes.setSizes([max(140, self.video_panes.height()-height-self.video_panes.handleWidth()), height])

    def _build_player(self, deck):
        self._range_stop = None
        self.g_play = QWidget()
        self.g_play.setObjectName("player")
        controls = QVBoxLayout(self.g_play)
        controls.setContentsMargins(16, 12, 16, 14)
        controls.setSpacing(4)
        row = QGridLayout()
        row.setColumnStretch(0, 1)
        row.setColumnStretch(4, 1)
        controls.addLayout(row)
        self.lbl_time = QLabel("00:00.000 / 00:00.000")
        self.lbl_time.setObjectName("clock")
        self.lbl_frame = QLabel("Frame 0")
        self.lbl_frame.setObjectName("frameCount")
        timing = QHBoxLayout()
        timing.addWidget(self.lbl_time)
        timing.addSpacing(8)
        self.btn_tracks = QPushButton("Tracks")
        self.btn_tracks.setCheckable(True)
        self.btn_tracks.setChecked(True)
        self.btn_tracks.setToolTip("Show or hide behavior tracks. Hover a colored block to see the labeled frames.")
        timing.addWidget(self.btn_tracks)
        self.btn_zoom_out = QPushButton("-")
        self.btn_zoom_in = QPushButton("+")
        for button, scale, label in ((self.btn_zoom_out, .5, "out"), (self.btn_zoom_in, 2, "in")):
            button.setFixedWidth(28)
            button.setStyleSheet("font-size: 16px; padding: 2px;")
            button.setToolTip(f"Zoom {label} on timeline. Wheel to zoom, Shift + wheel to pan.")
            button.clicked.connect(lambda _, factor=scale: self.slider.zoom_by(factor))
            timing.addWidget(button)
        timing.addStretch()
        row.addLayout(timing, 0, 0)
        self.spin_speed = QDoubleSpinBox()
        self.spin_speed.setDecimals(1)
        self.spin_speed.setRange(0.3, 10.0)
        self.spin_speed.setSingleStep(0.1)
        self.spin_speed.setValue(1.0)
        self.spin_speed.setSuffix("x")
        self.spin_speed.setAccelerated(True)
        self.spin_speed.setToolTip("Playback speed")
        self.btn_previous = QPushButton(symbol("previous"), "")
        self.btn_play = QPushButton()
        self.btn_play.setObjectName("play")
        self.btn_next = QPushButton(symbol("next"), "")
        self.btn_previous.clicked.connect(lambda: self._step_frame(-1))
        self.btn_next.clicked.connect(lambda: self._step_frame(1))
        for column, (button, hint) in enumerate(((self.btn_previous, "Previous frame (Left)"),
                             (self.btn_play, "Play / Pause (Space)"), (self.btn_next, "Next frame (Right)")), 1):
            button.setFixedSize(38, 32)
            button.setToolTip(hint)
            button.setAccessibleName(hint)
            button.setIconSize(QSize(20, 20))
            row.addWidget(button, 0, column)
        details = QHBoxLayout()
        details.addStretch()
        details.addWidget(self.lbl_frame)
        details.addSpacing(12)
        details.addWidget(QLabel("Speed"))
        details.addWidget(self.spin_speed)
        row.addLayout(details, 0, 4)
        self.slider = Timeline()
        self.slider.rangeRequested.connect(self._range_menu)
        self.slider.setToolTip("Wheel to zoom  |  Shift + wheel to pan  |  Right-drag to edit a range\n"
                               "Right-click a selection to start recording or edit labels.\n"
                               "Shift + drag to select  |  Alt + wheel to scroll extra tracks")
        self._timeline_tip = self.slider.toolTip()
        self.btn_tracks.toggled.connect(self.slider.show_tracks)
        controls.addWidget(self.slider, 1)
        bounds = QHBoxLayout()
        self.btn_in = QPushButton(symbol("in", "#215fca"), "Set In")
        self.btn_out = QPushButton(symbol("out", "#215fca"), "Set Out")
        self.btn_in.setToolTip("Set first frame at the cursor")
        self.btn_out.setToolTip("Set last frame at the cursor")
        self.btn_in.clicked.connect(lambda: self._mark_bound(True))
        self.btn_out.clicked.connect(lambda: self._mark_bound(False))
        self.range_text = QLabel()
        self.range_text.setObjectName("rangeText")
        self.btn_zoom_range = QPushButton("Zoom range")
        self.btn_zoom_range.setToolTip("Expand the selected frames for detailed review, or return to the full timeline.")
        self.btn_zoom_range.clicked.connect(self.slider.zoom_range)
        self.btn_range = QPushButton(symbol("range"), "Play range")
        self.btn_range.clicked.connect(self.play_range)
        self.btn_clear = QPushButton(symbol("clear"), "")
        self.btn_clear.setToolTip("Clear selection only. Labels are preserved.")
        self.btn_clear.clicked.connect(lambda: self.slider.set_selection(None))
        self.btn_clear.setFixedWidth(34)
        for button in (self.btn_in, self.btn_out):
            bounds.addWidget(button)
        bounds.addSpacing(8)
        bounds.addWidget(self.range_text, 1)
        bounds.addWidget(self.btn_zoom_range)
        bounds.addWidget(self.btn_range)
        bounds.addWidget(self.btn_clear)
        controls.addLayout(bounds)
        deck.addWidget(self.g_play)
        self.slider.selectionChanged.connect(self._update_transport)
        self.slider.selectionChanged.connect(self._queue_autosave)
        self.slider.viewChanged.connect(self._update_transport)
        self.slider.editStarted.connect(self._pause_for_edit)
        self.slider.sliderMoved.connect(self._scrub)
        self._scrub_timer = QTimer(self)
        self._scrub_timer.setSingleShot(True)
        self._scrub_timer.setInterval(65)
        self._scrub_timer.timeout.connect(self._preview_cursor)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "g_data"):
            return
        compact = self.height() < 890
        inset = 6 if compact else 12
        self.inspector.layout().setContentsMargins(0, inset, 0, 0)
        self.inspector.layout().setSpacing(4 if compact else 8)
        self.g_rec.layout().setVerticalSpacing(1 if compact else 6)
        for group in (self.g_beh, self.g_rec, self.g_data):
            group.layout().setContentsMargins(10, 4 if compact else 8, 10, 5 if compact else 10)

    def _scrub(self, frame):
        self.lbl_time.setText(self._clock_text(frame))
        self.lbl_frame.setText(f"Frame {frame:,}")
        if not self._scrub_timer.isActive():
            self._scrub_timer.start()

    def _preview_cursor(self):
        if self.slider.isSliderDown():
            self.on_slider_value_changed(self.slider.sliderPosition())

    def _clock_text(self, frame):
        return (self._fmt_ms(self._frame_ms(frame), True) + " / " +
                self._fmt_ms(self._frame_ms(self.total_frames), True))

    def _update_transport(self):
        self.btn_play.setIcon(symbol("pause" if self.is_playing else "play", "#ffffff"))
        bounds = self.slider.selection
        for button in (self.btn_previous, self.btn_next, self.btn_in, self.btn_out):
            button.setEnabled(not self.is_playing)
        self.btn_clear.setEnabled(bool(bounds) and not self.is_playing)
        self.btn_range.setEnabled(bool(bounds) and not self.is_playing)
        self.btn_tracks.setEnabled(bool(self.behaviors))
        first, last = self.slider.visible_frames
        self.btn_zoom_in.setEnabled(last-first > 1)
        self.btn_zoom_out.setEnabled(self.slider.zoomed)
        self.btn_zoom_range.setText("Full view" if self.slider.zoomed else "Zoom range")
        self.btn_zoom_range.setEnabled(not self.is_playing and
                                       (self.slider.zoomed or bool(bounds and bounds[0] < bounds[1])))
        if bounds:
            start, end = bounds
            times = [self._fmt_ms(self._frame_ms(f), True) for f in (start, end, end-start+1)]
            self.range_text.setText(f"{times[0]}  -  {times[1]}    ({times[2]})")
            self.range_text.setToolTip(f"CSV frames {start:,} to {end:,} inclusive  /  {end-start+1:,} frames")
        else:
            self.range_text.setText("Right-drag to record or edit a range")
            self.range_text.setToolTip("Or use Set In and Set Out at the current frame.")

    def _mark_bound(self, first):
        pos = self._current_position if self._pending_seek is None else self._pending_seek[2]
        a, b = self.slider.selection or (0, max(0, self.total_frames-1))
        if first:
            self.slider.set_selection((pos, b if b >= pos else self.total_frames-1))
        else:
            self.slider.set_selection((a if a <= pos else 0, pos))

    def _stop_arrow(self):
        self._held_arrow = None
        self._arrow_timer.stop()

    def _repeat_arrow(self):
        if self._held_arrow is None or not self._in_interval() or self.is_playing:
            self._stop_arrow()
            return
        if self._arrow_timer.interval() != 33:
            self._arrow_timer.setInterval(33)
        # Let slow decoders finish each step instead of cancelling their reads.
        if self._pending_seek is None:
            self._step_frame(-1 if self._held_arrow == Qt.Key_Left else 1)

    def _step_frame(self, delta):
        if not self.video_loaded or not self.video_thread:
            return
        if not self.interval_mode.isChecked() and any(sl['pressed'] for sl in self.slots):
            return
        self._pause_for_edit()
        current = self._cursor_frame()
        target = current + delta
        if self.recording:
            if self.record_start_position is None:
                return
            target = self._clamp_record_frame(target)
        if target != current:
            self.on_slider_value_changed(target)

    def _cursor_frame(self):
        return self._pending_seek[2] if self._pending_seek else self._current_position

    def _clamp_record_frame(self, frame):
        last = min(self.record_limit_end_position, self.total_frames) - 1
        return max(self.record_start_position, min(frame, last))

    def _pause_for_edit(self):
        if self.is_playing:
            self._pause_playback()
            self.update_ui_state()

    def play_range(self):
        if self.slider.selection is None or self.is_playing or not self.video_thread:
            return
        self._stop_arrow()
        start, self._range_stop = self.slider.selection
        if self._in_interval() or self._recording_selection:
            if start > self._clamp_record_frame(start) or self._range_stop < self.record_start_position:
                self._range_stop = None
                return
            start = self._clamp_record_frame(start)
        else:
            self._end_all_holds()
        self.is_playing = True
        self._request_seek(start)
        self.update_ui_state()

    def _check_range_stop(self):
        if self._range_stop is not None and self._current_position >= self._range_stop:
            if not self._in_interval():
                self._end_all_holds()
            self._pause_playback()
            self.update_ui_state()

    def apply_no_focus(self):
        for w in self.findChildren(QWidget):
            if w in (self.video_search, self.edit_behaviors, self.spin_limit, self.spin_limit.lineEdit(),
                     self.spin_limit_sec, self.spin_limit_sec.lineEdit()):
                w.setFocusPolicy(Qt.ClickFocus)
            else:
                w.setFocusPolicy(Qt.NoFocus)
        self.setFocusPolicy(Qt.StrongFocus)
        self.activateWindow()
        self.raise_()
        self.setFocus(Qt.ActiveWindowFocusReason)

    def eventFilter(self, obj, ev):
        if obj is self.view.viewport() and ev.type() == QEvent.Resize:
            self._position_overlays()
        return super().eventFilter(obj, ev)

    def _guard_unsaved(self, reason_text: str) -> bool:
        """Warn about unsaved labels before continuing."""
        if not getattr(self, 'data_modified', False):
            return True
        box = QMessageBox(self)
        box.setWindowTitle("Unsaved labels")
        box.setIcon(QMessageBox.Warning)
        box.setText(f"There are unsaved label changes.\nDo you want to export them before you {reason_text}?")
        btn_export  = box.addButton("Export now", QMessageBox.AcceptRole)
        btn_discard = box.addButton("Continue without saving", QMessageBox.DestructiveRole)
        btn_cancel  = box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(btn_cancel)
        box.exec_()
        clicked = box.clickedButton()
        if clicked is btn_export:
            return self.export_labels()
        return clicked is btn_discard

    def _position_overlays(self):
        vp = self.view.viewport()
        w, h = vp.width(), vp.height()
        self.empty_title.setGeometry(0, h//2-46, w, 34)
        self.empty_open.setGeometry((w-146)//2, h//2, 146, 34)
        active = []
        for sl, ui, badge in zip(self.slots, self.slot_ui, self.overlay_labels):
            if not self.check_overlay.isChecked() or not sl['pressed'] or sl['behavior'] is None:
                badge.hide()
                continue
            bi = sl['behavior']
            badge.configure(ui["keylab"].text(), self.behaviors[bi], bi, sl['erasing'])
            active.append(badge)
        if not active:
            return
        # Only held keys occupy space. Keep two rows at typical video widths.
        margin, gap, height = 10, 6, 34
        available = max(1, w - 2*margin)
        columns = min(len(active), 5, max(1, (available+gap)//146))
        max_rows = max(1, (h-2*margin+gap)//(height+gap))
        columns = max(columns, (len(active)+max_rows-1)//max_rows)
        cell = max(1, (available+gap)//columns - gap)
        for i, badge in enumerate(active):
            if i % columns == 0:
                x = margin
            width = min(cell, 260, badge.preferred_width)
            badge.setGeometry(x, margin + (i//columns)*(height+gap), width, height)
            badge.show()
            badge.raise_()
            x += width + gap

    # ---------- UI states ----------
    def _limit_seconds(self):
        return self.spin_limit.value() * 60 + self.spin_limit_sec.value()

    def _limit_changed(self):
        self._update_mode_hint()
        self._queue_autosave()

    def _change_record_mode(self):
        if self.record_mode.currentIndex() == 1:
            self.check_erase.setChecked(False)
        self.check_erase.setEnabled(self.record_mode.currentIndex() == 0)
        self._update_mode_hint()

    def _in_interval(self):
        return self.recording and self.interval_mode.isChecked()

    def _change_capture_mode(self):
        self._stop_arrow()
        if self._overwrite_next is not None:
            self._overwrite_next = self._current_position
        self._update_mode_hint()
        self._queue_autosave()

    def _update_capture_buttons(self):
        enabled = (not self.is_playing and self._pending_seek is None
                   and not any(sl['pressed'] for sl in self.slots))
        if self.recording and self.record_start_position is not None:
            enabled = enabled and self._current_position == self._clamp_record_frame(self._current_position)
        self.live_mode.setEnabled(enabled)
        self.interval_mode.setEnabled(enabled)

    def _can_start_recording(self, selection=None):
        # A pending seek can resolve to a different frame if decoding fails.
        if selection is not None:
            return (self.video_loaded and self.video_thread is not None and not self.recording
                    and not self.is_playing and self._pending_seek is None and not self.slider.isSliderDown()
                    and 0 <= selection[0] <= selection[1] < self.total_frames)
        return (not self.is_playing and self._limit_seconds() > 0 and
                ((self.record_mode.currentIndex() == 0 and not self.interval_mode.isChecked()) or
                 (self._pending_seek is None and not self.slider.isSliderDown())))

    def _update_mode_hint(self):
        overwrite = self.record_mode.currentIndex() == 1
        interval = self.interval_mode.isChecked()
        erasing = any(sl.get('erasing') for sl in self.slots)
        self.record_mode.setToolTip(
            "Add keeps existing labels. Overwrite replaces assigned labels only inside a released interval."
            if interval else "Add keeps existing labels. Overwrite replaces assigned labels on played frames.")
        valid_limit = self._recording_selection or self._limit_seconds() > 0
        self.check_record.setEnabled(self.recording or self._can_start_recording())
        if not valid_limit:
            hint = "Set a recording limit of at least 1 second"
        elif self.is_playing and not self.recording:
            hint = "Reviewing  /  Pause to edit a frame"
        elif erasing and not interval:
            hint = "Erasing only the selected behaviors.\nRelease the behavior key to stop erasing."
        elif interval:
            action = "erase" if self.check_erase.isChecked() else "overwrite" if overwrite else "label"
            hint = f"Hold a key, use \u2190 / \u2192 or Play, release to {action}.\nAt the limit, only playback stops."
        else:
            action = ("Hold a key to erase during playback." if self.check_erase.isChecked() else
                      "Overwrite assigned labels as video plays." if overwrite else
                      "Hold keys during playback to add labels.")
            hint = action + "\nAt the limit, playback and recording stop."
        self.mode_hint.setText(hint)
        warning = not valid_limit or self.check_erase.isChecked() or erasing or overwrite
        colors = "background: #ffeddf; color: #953917;" if warning else "background: #e5efff; color: #1b4f98;"
        self.mode_hint.setStyleSheet(colors + "font-size: 12px; font-weight: 600; padding: 4px; border-radius: 4px;")

    def _refresh_slot_title_styles(self):
        pos = self._current_position
        self._update_capture_buttons()
        if self._in_interval():
            self._preview_intervals()
        self.check_record.setEnabled(self.recording or self._can_start_recording())
        self.review_title.setText(f"Frame review   {pos:,}" if self.video_loaded else "Frame review")
        can_edit = (self.video_loaded and not self.is_playing and self._pending_seek is None
                    and not self.slider.isSliderDown() and not any(sl['pressed'] for sl in self.slots)
                    and 0 <= pos < self.total_frames)
        for sl, ui in zip(self.slots, self.slot_ui):
            bi = sl['behavior']
            active = bool(bi is not None and 0 <= pos < self.total_frames and self.frame_flags[bi][pos])
            switch = ui['switch']
            switch.setEnabled(can_edit and bi is not None)
            if switch.isChecked() != active:
                switch.setChecked(active)
            switch.setText("ON" if active else "OFF")

    def toggle_frame_label(self, index):
        bi = self.slots[index]['behavior']
        if (bi is not None and self.video_loaded and not self.is_playing and self._pending_seek is None
                and not self.slider.isSliderDown() and not any(sl['pressed'] for sl in self.slots)
                and 0 <= self._current_position < self.total_frames):
            pos = self._current_position
            self._edit_labels([bi], pos, pos+1, 1-self.frame_flags[bi][pos])
        self._refresh_slot_title_styles()

    def _set_group_enabled(self, group: QGroupBox, enabled: bool, exceptions: tuple = ()):
        """Enable or disable a group, optionally leaving specific children enabled."""
        if not exceptions:
            group.setEnabled(enabled)
            for w in group.findChildren(QWidget):
                w.setEnabled(enabled)
            return
        group.setEnabled(True)
        ex_set = set(exceptions)
        for w in group.findChildren(QWidget):
            w.setEnabled(w in ex_set)

    def update_ui_state(self):
        ready = self.video_loaded and bool(self.behaviors)
        paused = not self.is_playing
        self._update_mode_hint()
        if self.recording:
            self.navigation.setCurrentWidget(self.recording_tab)
        for page in (self.g_file, self.g_bm):
            self.navigation.setTabEnabled(self.navigation.indexOf(page), not self.recording)
        self._set_group_enabled(self.g_beh, self.video_loaded and not self.recording)
        self.g_bm.setEnabled(self.video_loaded and not self.recording)
        if ready and not self.recording:
            self._set_group_enabled(self.g_data, True)
        else:
            allowed = (self.lbl_csv, self.btn_import) if self.video_loaded and not self.recording else (self.lbl_csv,)
            self._set_group_enabled(self.g_data, False, exceptions=allowed)
        self.g_rec.setEnabled(ready)
        self.btn_slots.setEnabled(paused and not self.recording)
        self.check_record.setText("Stop recording" if self.recording else "Record labels")
        self.check_record.setIcon(symbol("stop" if self.recording else "record", "#ffffff"))
        self.record_mode.setEnabled(paused and not self.recording)
        self.spin_limit.setEnabled(paused and not self.recording)
        self.spin_limit_sec.setEnabled(paused and not self.recording)
        self.limit_controls.setVisible(not self._recording_selection)
        self.selection_limit.setVisible(self._recording_selection)
        self.check_erase.setEnabled(paused and self.record_mode.currentIndex() == 0
                                    and not any(sl['pressed'] for sl in self.slots))
        self._update_erase_buttons()
        self._refresh_slot_title_styles()
        self.g_play.setEnabled(self.video_loaded)
        self.slider.setEnabled(not (self.recording and self.is_playing))
        self.spin_speed.setEnabled(not (self.recording and self.is_playing))
        self._update_transport()

    def _update_erase_buttons(self):
        paused = (self.video_loaded and bool(self.behaviors) and self.total_frames > 0
                  and not self.is_playing and not any(sl['pressed'] for sl in self.slots))
        self.btn_erase_range.setEnabled(paused)
        for button, label, count, shortcut, action in (
                (self.btn_undo, "Undo", self.history.index(), "Ctrl+Z", self.history.undoText()),
                (self.btn_redo, "Redo", self.history.count()-self.history.index(), "Ctrl+Y", self.history.redoText())):
            button.setEnabled(paused and count > 0)
            button.setText(f"{label} ({count})" if count else label)
            button.setToolTip(f"{label} ({shortcut})   {action}")

    def erase_range(self):
        if not self.btn_erase_range.isEnabled():
            return
        dialog = EraseLabelsDialog(self)
        try:
            if dialog.exec_() == QDialog.Accepted:
                if not dialog.full.isChecked():
                    self.slider.set_selection((dialog.interval[0], dialog.interval[1]-1))
                self._erase_labels(dialog.selected, *dialog.interval)
        finally:
            dialog.deleteLater()

    def _range_menu(self, point, frame, row):
        if not self.btn_erase_range.isEnabled() or self._pending_seek is not None:
            return
        menu = self._make_range_menu(frame, row)
        try:
            menu.exec_(point)
        finally:
            menu.deleteLater()

    def _make_range_menu(self, frame, row):
        start, end = self.slider.edit_interval(frame, row)
        stop = end+1
        menu = QMenu(self)
        scope = "Selection" if self.slider.selection else "Label" if start != end else "Frame"
        frames = f"F{start:,} - F{end:,}" if start != end else f"F{start:,}"
        menu.addAction(f"{scope}    {frames}    ({stop-start:,})").setEnabled(False)
        menu.addSeparator()
        if self.slider.selection and not self.recording:
            record = menu.addAction(symbol("record", "#dd304a"), "Start recording")
            record.setEnabled(self._can_start_recording((start, end)))
            record.triggered.connect(lambda: self.start_recording((start, end)))
            menu.addSeparator()
        counts = [flags.count(1, start, stop) for flags in self.frame_flags]

        def add_action(parent, i, value, prefix=""):
            name = self.behaviors[i].replace("&", "&&")
            action = parent.addAction(prefix + name)
            action.setEnabled(counts[i] < stop-start if value else counts[i] > 0)
            action.triggered.connect(lambda: self._edit_labels([i], start, stop, value))

        if 0 <= row < len(self.behaviors):
            add_action(menu, row, 1, "Add   ")
            add_action(menu, row, 0, "Clear   ")
            menu.addSeparator()
        for label, value in (("Add behavior", 1), ("Clear behavior", 0)):
            submenu = menu.addMenu(label)
            for i in range(len(self.behaviors)):
                add_action(submenu, i, value)
        menu.addSeparator()
        clear = menu.addAction("Clear all behaviors...")
        clear.setEnabled(any(counts))

        def confirm_clear():
            answer = QMessageBox.question(
                self, "Clear all behaviors",
                f"Clear all behaviors on {frames} inclusive?\n{sum(counts):,} labels will be removed.",
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
            if answer == QMessageBox.Yes:
                self._erase_labels(range(len(self.behaviors)), start, stop)

        clear.triggered.connect(confirm_clear)
        return menu

    def _erase_labels(self, indices, start, stop):
        self._edit_labels(indices, start, stop, 0)

    def _edit_labels(self, indices, start, stop, value):
        if not 0 <= start < stop <= self.total_frames:
            return
        before = {i: self.frame_flags[i][start:stop] for i in indices
                  if self.frame_flags[i].count(1-value, start, stop)}
        if before:
            self.history.push(LabelEdit(self.frame_flags, start, before, value))

    def _history_changed(self):
        self.data_modified = not self.history.isClean()
        if self.data_modified:
            self._queue_autosave()
        else:
            self._clear_draft()
        self.lbl_csv.setText(("Unsaved | " if self.data_modified else "") + self._csv_caption)
        self.slider.labels_changed()
        for i in range(self.SLOTS):
            self._update_slot_title(i)
        self._refresh_slot_title_styles()
        self._update_erase_buttons()

    # ---------- helpers ----------
    @staticmethod
    def _fmt_ms(ms, precise=False):
        minutes, remainder = divmod(ms, 60000)
        seconds, millis = divmod(remainder, 1000)
        text = f"{minutes:02d}:{seconds:02d}"
        return f"{text}.{millis:03d}" if precise else text

    def _set_total_label_text(self, ms):
        self.lbl_rec_total_title.setText(f"Session  {self._fmt_ms(ms, precise=True)}")

    def _behavior_total(self, bi):
        # A single binary timeline is authoritative, including during a key hold.
        frames = self.frame_flags[bi].count(1)
        return frames, self._frame_ms(frames)

    def _update_slot_title(self, i):
        bi = self.slots[i]['behavior']
        text = "--:--.---" if bi is None else self._fmt_ms(self._behavior_total(bi)[1], precise=True)
        self.slot_ui[i]['title'].setText(text)

    def _frame_ms(self, frames):
        return round(frames * 1000 / self.fps) if self.fps else frames * 33

    def _preview_scale(self):
        return self._preview_scale_map.get(self.combo_preview_quality.currentIndex(), 1.0)

    def _prepare_display_image(self, image: QImage):
        scale = self._preview_scale()
        if scale >= 0.999:
            return image
        w = max(1, int(image.width() * scale))
        h = max(1, int(image.height() * scale))
        return image.scaled(w, h, Qt.IgnoreAspectRatio, Qt.FastTransformation)

    def _update_video_pixmap(self, image: QImage):
        display_image = self._prepare_display_image(image)
        self.pix_item.setPixmap(QPixmap.fromImage(display_image))
        for lab in self.overlay_labels:
            if lab.isVisible():
                lab.raise_()
        scene_size = (display_image.width(), display_image.height())
        if scene_size != self._last_scene_size:
            self.scene.setSceneRect(self.pix_item.boundingRect())
            self._last_scene_size = scene_size

    def _sync_position(self):
        if not self.slider.isSliderDown():
            first, last = self.slider.visible_frames
            if self.slider.value() != self._current_position and (
                    not self.is_playing or first <= self.slider.value() <= last):
                self.slider.reveal(self._current_position)
            with QSignalBlocker(self.slider):
                self.slider.setValue(self._current_position)
            self.update_time_labels(self.current_frame_idx)
        self._refresh_slot_title_styles()
        self._last_ui_update_idx = self._current_position

    def _update_recording_timers(self):
        end = self._current_position + 1
        if self.record_limit_end_position is not None:
            end = min(end, self.record_limit_end_position)
        self.record_total_ms = self._frame_ms(max(0, end - self.record_start_position))
        self._set_total_label_text(self.record_total_ms)
        for i, sl in enumerate(self.slots):
            if sl['pressed'] or (self._overwrite_edit is not None and sl['behavior'] is not None):
                self._update_slot_title(i)

    def on_preview_quality_changed(self, _index):
        self._last_scene_size = None
        if self.video_loaded and self.video_thread and not self.is_playing:
            self._refresh_preview_frame()

    def _rebuild_key_index(self):
        self.key_to_slot.clear()
        for i, sl in enumerate(self.slots):
            if sl['behavior'] is not None and sl['key'] is not None:
                self.key_to_slot[sl['key']] = i

    def _key_to_slot(self, event):
        key, scan = event.key(), event.nativeScanCode()
        if key == Qt.Key_Shift:
            return None
        shifted = bool(event.modifiers() & Qt.ShiftModifier)
        if key in SHIFTED_KEYS and not shifted and event.type() == QEvent.KeyPress:
            return None
        if scan and (shifted or event.type() == QEvent.KeyRelease):
            # Shift can change the Qt key code between press and release.
            for i, slot in enumerate(self.slots):
                if slot['behavior'] is not None and slot['key'] and slot['key'][1] == scan:
                    return i
        qk = SHIFTED_KEYS.get(key, key)
        idx = self.key_to_slot.get((qk, scan))
        if idx is not None:
            return idx
        for i, sl in enumerate(self.slots):
            if sl['behavior'] is not None and sl['key'] and sl['key'][0] == qk:
                return i
        return None

    # ---------- crash recovery ----------
    def _queue_autosave(self):
        # Keep one fixed cadence even during long key holds and repeated edits.
        if self.recovery_dir is None or not self.data_modified:
            return
        self._autosave_pending = True
        if not self._autosave_timer.isActive():
            self._autosave_timer.start()

    def _autosave(self):
        if not self._autosave_pending or not self.data_modified or not self.frame_flags or self.recovery_dir is None:
            return
        if self._writer is not None:
            return
        self._autosave_pending = False
        try:
            if self._draft is None:
                self._draft = recovery.Draft.create(self.recovery_dir)
            state = self._session_state()
            self._writer = recovery.DraftWriter(self._draft.path, state, self.frame_flags)
            self._writer.finished.connect(self._autosave_finished)
            self._writer.start()
        except (OSError, ValueError, TypeError, MemoryError) as exc:
            self._autosave_failed(str(exc))

    def _autosave_finished(self):
        writer = self.sender()
        if writer is None or writer is not self._writer:
            return
        self._writer = None
        if writer.error:
            self._autosave_failed(writer.error)
        else:
            self.g_data.setTitle("Label file    |    Recovery copy " + time.strftime("%H:%M:%S"))
        writer.deleteLater()

    def _autosave_failed(self, reason):
        self.g_data.setTitle("Label file    |    Autosave failed")
        self.statusBar().showMessage(f"Autosave failed. Export CSV to save your labels. {reason}", 8000)
        self._queue_autosave()

    def _clear_draft(self):
        self._autosave_timer.stop()
        self._autosave_pending = False
        if self._writer is not None:
            # An old write must never recreate a discarded or exported draft.
            self._writer.wait()
            self._writer.deleteLater()
            self._writer = None
        if self._draft is not None:
            try:
                self._draft.discard()
            except OSError:
                self.statusBar().showMessage("Could not remove the old recovery copy.", 5000)
            self._draft = None
        self.g_data.setTitle("Label file")

    def _ask_recovery(self, state, draft):
        box = QMessageBox(self)
        box.setWindowTitle("Recover unsaved labels")
        box.setTextFormat(Qt.PlainText)
        box.setIcon(QMessageBox.Question)
        box.setText("Recover the unsaved labels from your last session?")
        stamp = time.strftime("%Y-%m-%d  %H:%M:%S", time.localtime(draft.path.stat().st_mtime))
        box.setInformativeText(f"{os.path.basename(state['video'])}\n{stamp}    |    Frame {state['frame']:,}\n\n"
                               "Recovery opens a temporary copy. Your CSV stays unchanged.")
        restore = box.addButton("Recover", QMessageBox.AcceptRole)
        later = box.addButton("Later", QMessageBox.RejectRole)
        discard = box.addButton("Discard copy", QMessageBox.DestructiveRole)
        box.setDefaultButton(restore)
        box.setEscapeButton(later)
        box.exec_()
        if box.clickedButton() is restore:
            return "recover"
        return "discard" if box.clickedButton() is discard else "later"

    def _try_recovery(self):
        try:
            for draft in recovery.Draft.available(self.recovery_dir):
                try:
                    state = draft.metadata()
                    choice = self._ask_recovery(state, draft)
                    if choice == "discard":
                        draft.discard()
                    elif choice == "recover":
                        if self._restore_state(state, draft):
                            return True
                        QMessageBox.warning(self, "Recovery unavailable",
                                            "Check the video and recovery file. The copy has been kept.\n"
                                            + state["video"])
                except recovery.READ_ERRORS:
                    self.statusBar().showMessage("Unreadable recovery copy. The file has been kept.", 6000)
                finally:
                    if self._draft is not draft and draft.lock.isLocked():
                        draft.lock.unlock()
        except OSError:
            self.statusBar().showMessage("Cannot access the recovery folder.", 6000)
        return False

    # ---------- reusable behavior and key settings ----------
    def _key_setup(self):
        return dict(names=list(self.behaviors),
                    keys=[[sl["behavior"], *(sl["key"] or (0, 0))] for sl in self.slots])

    @staticmethod
    def _validate_names(names):
        if (not isinstance(names, list) or any(not isinstance(n, str) or not n.strip() for n in names)
                or len(set(names)) != len(names)):
            raise ValueError("Invalid behavior list")

    @classmethod
    def _validate_setup(cls, names, keys):
        cls._validate_names(names)
        if not isinstance(keys, list) or len(keys) != cls.SLOTS:
            raise ValueError("Invalid key slots")
        used, shortcuts = set(), set()
        for index, key, scan in keys:
            if not (type(key) is int and 0 <= key <= 0x1ffffff and type(scan) is int and scan >= 0):
                raise ValueError("Invalid key")
            if index is not None:
                if type(index) is not int or not 0 <= index < len(names) or index in used or key in shortcuts:
                    raise ValueError("Invalid key mapping")
                used.add(index)
                if key:
                    shortcuts.add(key)

    def _read_setup(self, setting):
        if self.settings is None:
            return None
        try:
            saved = json.loads(self.settings.value(setting, "null"))
            if saved:
                if setting == "default_key_slots":
                    self._validate_setup(saved["names"], saved["keys"])
                    # In the earlier all-slots format, unused numeric slots
                    # were still available when adding more behaviors.
                    saved.setdefault("saved", [i for i, (bi, key, _) in enumerate(saved["keys"])
                                                if bi is not None or key != Qt.Key_0 + (i+1) % 10])
                    rows = saved["saved"]
                    if not isinstance(rows, list) or any(type(i) is not int or not 0 <= i < self.SLOTS for i in rows):
                        return None
                    return saved
                self._validate_names(saved["names"])
                if saved["names"]:
                    return dict(names=saved["names"])
        except (KeyError, TypeError, ValueError, RecursionError):
            pass
        return None

    def _read_shortcuts(self):
        # Shortcuts are indexed by slot, independent of the video's CSV columns.
        numbers = [(Qt.Key_0 + (i+1) % 10, 0) for i in range(self.SLOTS)]
        if self.settings is None:
            return numbers
        if self.settings.contains("slot_shortcuts"):
            try:
                keys = json.loads(self.settings.value("slot_shortcuts"))
                if isinstance(keys, list) and len(keys) == self.SLOTS and all(
                        type(key) is int and 0 < key <= 0x1ffffff and not reserved_for_erase(key)
                        and type(scan) is int and scan >= 0 for key, scan in keys
                ) and len({key for key, _ in keys}) == self.SLOTS:
                    return [(key, scan) for key, scan in keys]
            except (TypeError, ValueError, RecursionError):
                pass
            return numbers

        # Older versions saved a behavior with each key. Keep just the keys,
        # giving explicitly saved slots priority over the automatic digits.
        legacy = self._read_setup("default_key_slots")
        if not legacy:
            return numbers
        keys = numbers.copy()
        used = set()
        rows = legacy["saved"]
        for i in sorted(range(self.SLOTS), key=lambda i: (i not in rows, legacy["keys"][i][0] is None)):
            _, key, scan = legacy["keys"][i]
            if i in rows and key and not reserved_for_erase(key) and key not in used:
                keys[i] = key, scan
            elif keys[i][0] in used:
                keys[i] = next(pair for pair in numbers if pair[0] not in used)
            used.add(keys[i][0])
        return keys

    def _save_preference(self, name, value):
        if self.settings is None:
            return False
        self.settings.setValue(name, json.dumps(value))
        self.settings.sync()
        if self.settings.status() != QSettings.NoError:
            QMessageBox.warning(self, "Settings", "Could not save your changes for the next launch.")
            return False
        return True

    def _remember_behaviors(self):
        self.behavior_names = list(self.behaviors)
        self.working_setup = self._key_setup()
        self._save_preference("behavior_setup", {"names": self.behavior_names})

    # ---------- folder/video ----------
    def _session_state(self):
        path = os.path.abspath(self.video_thread.video_path)
        return dict(
            video=path, size=os.path.getsize(path), count=self.total_frames,
            csv=self.csv_path, frame=self._current_position, **self._key_setup(),
            limit=self.spin_limit.value(), limit_sec=self.spin_limit_sec.value(), selection=self.slider.selection,
            interval_mode=self.interval_mode.isChecked(),
            sidebar=self.panes.sizes()[1], row_height=self._track_height, compact_tracks=True,
            bookmarks=[self.list_bookmarks.item(i).data(Qt.UserRole+1)
                       for i in range(self.list_bookmarks.count())])

    def _save_session(self):
        """Remember the last open document, never edits the user chose to discard."""
        if self.settings is None or not self.video_loaded:
            return
        try:
            session = self._session_state()
            session["csv_size"] = os.path.getsize(self.csv_path) if self.csv_path else None
            self.settings.setValue("last_session", json.dumps(session))
        except (OSError, ValueError, TypeError):
            self.settings.remove("last_session")
        self.settings.sync()

    def restore_last_session(self):
        if self.video_loaded:
            return False
        if self.recovery_dir is not None and self._try_recovery():
            return True
        if self.settings is None:
            return False
        raw = self.settings.value("last_session")
        if not raw:
            return False
        try:
            if self._restore_state(json.loads(raw)):
                return True
        except (TypeError, ValueError, RecursionError):
            pass
        self.settings.remove("last_session")
        return False

    def _restore_state(self, state, draft=None):
        try:
            path, csv_path = state["video"], state["csv"]
            if not isinstance(path, str) or not os.path.isfile(path) or os.path.getsize(path) != state["size"]:
                raise ValueError("Video missing or changed")
            pos = int(state["frame"])
            info = video_info(path, pos)
            _, count, slots = info
            if count != state["count"]:
                raise ValueError("Video length changed")
            names, flags = state["names"], None
            keys = state["keys"]
            self._validate_setup(names, keys)
            if draft is not None:
                if csv_path is not None and not isinstance(csv_path, str):
                    return False
                flags = draft.labels(names, count)
            elif csv_path is not None:
                if (not isinstance(csv_path, str) or not os.path.isfile(csv_path)
                        or os.path.getsize(csv_path) != state["csv_size"]):
                    raise ValueError("Label file missing or changed")
                columns, flags, _, _ = read_csv_labels(csv_path, count, slots, restoring=True)
                if names != columns:
                    raise ValueError("Behavior columns changed")
            selection = state["selection"]
            if selection is not None:
                start, end = map(int, selection)
                if not 0 <= start <= end < count:
                    raise ValueError("Invalid selection")
                selection = start, end
            bookmarks = [int(n) for n in state["bookmarks"]]
            if any(not 0 <= n < count for n in bookmarks):
                raise ValueError("Invalid bookmarks")
            limit = max(0, min(999, int(state["limit"])))
            limit_sec = max(0, min(59, int(state.get("limit_sec", 0))))
            sidebar = max(355, min(self.width()-700, int(state["sidebar"])))
            height = int(state["row_height"])
            if height == 19 and "compact_tracks" not in state:
                height = Timeline.DEFAULT_ROW_HEIGHT
            row_height = max(Timeline.MIN_ROW_HEIGHT, min(45, height))
            self._show_folder(os.path.dirname(path), os.path.basename(path))
        except recovery.READ_ERRORS + (csv.Error, cv2.error):
            return False

        self.panes.setSizes([self.width()-sidebar-6, sidebar])
        self._track_height = row_height
        self._open_video(path, info, resume_at=pos)
        self.spin_limit.setValue(limit)
        self.spin_limit_sec.setValue(limit_sec)
        self.capture_modes.button(int(state.get("interval_mode") is True)).setChecked(True)
        if names:
            # CSV and recovery files own their columns, never the shortcuts.
            self._set_behaviors(names, flags)
            if not self.behavior_names:
                self._remember_behaviors()
            self._set_csv_source(csv_path, "Recovered" if draft else "Imported")
        self.slider.set_selection(selection)
        for bookmark in bookmarks:
            self._add_bookmark_at(bookmark)
        if draft is not None:
            self._draft = draft
            self.history.resetClean()
            self.data_modified = True
            self.lbl_csv.setText("Unsaved | " + self._csv_caption)
            self.statusBar().showMessage("Labels recovered. Use Export CSV to save them.", 7000)
        else:
            self.statusBar().showMessage(f"Resumed {self.current_video_path} at frame {pos:,}.", 4500)
        if any(sl["behavior"] is not None and not sl["key"] for sl in self.slots):
            self.statusBar().showMessage("Shift is reserved for erasing. Assign missing keys in Key slots.", 10000)
        return True

    def open_folder_dialog(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Video Folder", self.video_folder or os.getcwd())
        if not folder:
            return
        self._show_folder(folder)

    def _show_folder(self, folder, selected=None):
        files = [f for f in os.listdir(folder)
                 if os.path.isfile(os.path.join(folder, f)) and f.lower().split('.')[-1] in ('mp4','avi','mov','mkv','wmv')]
        files.sort()
        self.navigation.setCurrentWidget(self.g_file)
        with QSignalBlocker(self.video_search):
            self.video_search.clear()
        self._loaded_video_item = None
        self.list_videos.clear()
        self.list_videos.addItems(files)
        for row, filename in enumerate(files):
            self.list_videos.item(row).setToolTip(filename)
        self.video_count.setText("1 file" if len(files) == 1 else f"{len(files):,} files")
        self.video_folder = folder
        self._mark_loaded_video()
        if files:
            if selected in files:
                self.list_videos.setCurrentRow(files.index(selected))
            else:
                self.list_videos.setCurrentItem(self._loaded_video_item or self.list_videos.item(0))
        if not self.video_loaded:
            self.empty_title.setText("Select a video to begin" if files else "No videos in this folder")
            self.empty_open.setText("Open another folder")

    def _mark_loaded_video(self):
        if self._loaded_video_item is not None:
            self._loaded_video_item.setData(Qt.UserRole, None)
            self._loaded_video_item.setData(Qt.AccessibleDescriptionRole, None)
            self._loaded_video_item = None
        if not self._loaded_video_file:
            return
        folder, filename = os.path.split(self._loaded_video_file)
        if folder != os.path.normcase(os.path.abspath(self.video_folder)):
            return
        matches = self.list_videos.findItems(filename, Qt.MatchFixedString)
        if matches:
            self._loaded_video_item = matches[0]
            self._loaded_video_item.setData(Qt.UserRole, True)
            self._loaded_video_item.setData(Qt.AccessibleDescriptionRole, "Loaded video")

    def _filter_videos(self, text):
        query = text.strip().casefold()
        videos = self.list_videos
        total = videos.count()
        first, matches = -1, 0
        for row in range(total):
            item = videos.item(row)
            visible = query in item.text().casefold()
            item.setHidden(not visible)
            if visible:
                matches += 1
                if first < 0:
                    first = row
        if not videos.currentItem() or videos.currentItem().isHidden():
            videos.setCurrentRow(first)
        self.video_count.setText(f"{matches:,} / {total:,}" if query else
                                 ("1 file" if total == 1 else f"{total:,} files"))

    def load_selected_video(self):
        item = self.list_videos.currentItem()
        if not item or item.isHidden() or not self._guard_unsaved("load a new video"):
            return
        path = os.path.join(self.video_folder, item.text())
        try:
            info = video_info(path)
        except (ValueError, cv2.error, OSError, OverflowError):
            QMessageBox.warning(self, "Open Video", f"Could not open {item.text()}.")
            return
        self._open_video(path, info)

    def _open_video(self, path, info, resume_at=None):
        if self.recording:
            with QSignalBlocker(self.check_record):
                self.check_record.setChecked(False)
            self.stop_recording()
        if self.video_thread:
            self.video_thread.stop(); self.video_thread.wait(); self.video_thread = None
        self.current_video_path = os.path.basename(path)
        self.video_title.setText(self.current_video_path)
        self.video_title.setToolTip(path)
        self.empty_open.hide()
        self.empty_title.hide()
        self.default_csv_path = os.path.splitext(path)[0] + "_labels.csv"
        self.fps, self.total_frames, self._frame_slots = info
        self.video_thread = VideoThread(path, frame_slots=self._frame_slots)
        self.video_thread.speed = self.spin_speed.value()
        self.video_thread.frameReady.connect(self.on_frame_ready)
        self.video_thread.positionReady.connect(self.on_position_ready)
        self.video_thread.seekFinished.connect(self.on_seek_finished)
        self.video_thread.finished.connect(self.on_video_finished)
        self.video_thread.start()
        ## playback fix ##
        try:
            self.video_thread.setPriority(QThread.HighPriority)
        except Exception:
            pass
        ##################

        with QSignalBlocker(self.slider):
            self.slider.setSliderDown(False)
            self.slider.configure(self.total_frames, self.fps)
        self.slider.unsetCursor()
        self._pending_seek = None
        self._at_video_end = False
        self.is_playing = False
        self._range_stop = None
        self.current_frame_idx = 0
        self._current_position = 0
        self.pix_item.setPixmap(QPixmap())
        self._fit_initialized = False
        self._last_scene_size = None
        self._sync_position()

        self.video_loaded = True
        self._loaded_video_file = os.path.normcase(os.path.abspath(path))
        self._mark_loaded_video()
        self.list_bookmarks.clear()

        # A new document reuses the setup, never the previous video's flags.
        # Restored documents get their own saved layout and labels below.
        self.frame_index = list(range(self.total_frames))
        setup = self.working_setup if resume_at is None else None
        names = setup["names"] if setup else self.behavior_names
        self._set_behaviors(list(names) if resume_at is None else [], setup=setup)
        self._position_overlays()
        self._request_seek(resume_at or 0)
        self.navigation.setCurrentWidget(self.recording_tab)
        self.recording_tab.verticalScrollBar().setValue(0)
        self.apply_no_focus()
        self._set_csv_source()
        self.update_ui_state()
        self._refresh_slot_title_styles()
        if resume_at is None and os.path.isfile(self.default_csv_path):
            box = QMessageBox(self)
            box.setWindowTitle("Existing labels found")
            box.setTextFormat(Qt.PlainText)
            box.setText(f"A CSV already exists for this video.\n{self.default_csv_path}")
            box.setInformativeText("Load its labels or start with empty labels? Neither choice changes the file.")
            load = box.addButton("Load CSV", QMessageBox.AcceptRole)
            new = box.addButton("Start New", QMessageBox.RejectRole)
            box.setDefaultButton(new)
            box.exec_()
            if box.clickedButton() is load:
                self._import_csv(self.default_csv_path)

    # ---------- playback ----------
    def _frame_position(self, frame_index):
        if self._frame_slots is None:
            return frame_index
        return self._frame_slots[max(0, min(frame_index, len(self._frame_slots) - 1))]

    def _request_seek(self, position):
        position = max(0, min(int(position), self.total_frames - 1))
        if self._in_interval() or self._recording_selection:
            position = self._clamp_record_frame(position)
        elif self.recording and self.record_mode.currentIndex() == 0 and self.record_start_position is not None:
            self._record_arming_pending = position < self.record_start_position
        if position != self._current_position and not self._in_interval():
            self._end_all_holds()
        target = position
        if self._frame_slots is not None:
            target = max(0, bisect_right(self._frame_slots, position) - 1)
        resume_frame = 0 if self.pix_item.pixmap().isNull() else self.current_frame_idx + 1
        request_id = self.video_thread.seek(target, resume_frame, slot=position)
        self._pending_seek = (request_id, target, position)
        self.slider.setCursor(Qt.BusyCursor)
        self._refresh_slot_title_styles()

    def _refresh_preview_frame(self):
        position = self._current_position if self._pending_seek is None else self._pending_seek[2]
        self._request_seek(position)

    def _pause_playback(self):
        self.video_thread.pause()
        self._finish_overwrite()
        self._queue_autosave()
        self.is_playing = False
        self._range_stop = None
        self._sync_position()
        if self.recording and self.record_start_position is not None:
            self._update_recording_timers()

    def toggle_play_pause(self):
        if not self.video_loaded or not self.video_thread: return
        self._stop_arrow()
        if self.is_playing:
            self._pause_playback()
        else:
            self.is_playing = True
            self._range_stop = None
            if (self.recording and self.record_limit_end_position is not None
                    and self._pending_seek is None
                    and self._current_position + 1 >= min(self.record_limit_end_position, self.total_frames)):
                self._finish_record_playback()
                return
            if self._pending_seek is None and not self.slider.isSliderDown():
                if self._at_video_end or self._current_position >= self.total_frames - 1:
                    self._request_seek(0)
                else:
                    self.video_thread.play()
        self.update_ui_state()

    def on_slider_pressed(self):
        self._stop_arrow()
        self._range_stop = None
        if not self._in_interval():
            self._end_all_holds()
        self._refresh_slot_title_styles()
        if self.video_thread and getattr(self, 'is_playing', False):
            self.video_thread.pause()

    def on_slider_value_changed(self, value):
        if not self.video_loaded or not self.video_thread: return
        self._request_seek(value)

    def on_slider_released(self):
        self._scrub_timer.stop()
        position = self.slider.sliderPosition()
        with QSignalBlocker(self.slider):
            self.slider.setValue(position)
        if self._pending_seek is not None and self._pending_seek[2] == position:
            return
        if self._pending_seek is not None or self._current_position != position:
            self.on_slider_value_changed(position)
            return
        self._sync_position()
        if self.video_thread and self.is_playing:
            self.video_thread.play()

    def on_seek_finished(self, request_id: int, image: QImage, frame_index: int, position: int):
        if (self.sender() is not self.video_thread or self._pending_seek is None or
                self._pending_seek[0] != request_id):
            return
        self._pending_seek = None
        self.slider.unsetCursor()
        if image.isNull() or (self._recording_selection and position != self._clamp_record_frame(position)):
            self._stop_arrow()
            self._pause_playback()
            if self._recording_selection:
                self.check_record.setChecked(False)
            self.update_ui_state()
            self.statusBar().showMessage("Could not read the requested video position.", 3000)
            return
        self._at_video_end = False
        self._display_frame(image, frame_index, seeked=True, position=position)
        if self.is_playing and not self.slider.isSliderDown():
            self.video_thread.play()

    def on_frame_ready(self, image: QImage, frame_index: int):
        if self.sender() is not self.video_thread:
            return
        if self.is_playing and self._pending_seek is None and not self.slider.isSliderDown():
            self._display_frame(image, frame_index)

    def on_position_ready(self, position: int):
        if (self.sender() is self.video_thread and self.is_playing and self._pending_seek is None
                and not self.slider.isSliderDown()):
            self._current_position = position
            self._arm_recording()
            self._record_playback()
            self._update_position_display()
            self._check_record_limit()
            self._check_range_stop()

    def _display_frame(self, image: QImage, frame_index: int, seeked=False, position=None):
        target = self._frame_position(frame_index) if position is None else position
        if seeked and target != self._current_position:
            if not self._in_interval():
                self._end_all_holds()
            self._finish_overwrite()
            if self._overwrite_next is not None:
                self._overwrite_next = target
        self.current_frame_idx = frame_index
        self._current_position = target
        self._update_video_pixmap(image)
        self._arm_recording()
        if not self._fit_initialized:
            display_image = self.pix_item.pixmap().toImage()
            self.view.set_content_size(display_image.width(), display_image.height())
            self.view.reset_to_100()
            self._position_overlays()
            self._fit_initialized = True
        if self.is_playing and not seeked:
            self._record_playback()
        self._update_position_display(seeked)
        self._check_record_limit()
        self._check_range_stop()

    def _update_position_display(self, seeked=False):
        if seeked or not self.is_playing or self._current_position - self._last_ui_update_idx >= self._ui_update_stride:
            self._sync_position()
        if (self.recording and self.record_start_position is not None and
                (seeked or (self._current_position % self._ui_update_stride == 0))):
            self._update_recording_timers()

    def _arm_recording(self):
        if not self.recording or not self._record_arming_pending:
            return
        self.record_start_position = self._current_position
        self.record_limit_end_position = self._show_record_range(self.record_start_position)
        self._record_arming_pending = False
        self._update_recording_timers()

    def _record_range(self, start):
        """Return the requested and video-clipped stops, both exclusive."""
        stop = start + max(1, round(self._limit_seconds()*self.fps))
        return stop, min(self.total_frames, stop)

    def _show_record_range(self, start, stop=None):
        if stop is None:
            stop, end = self._record_range(start)
        else:
            end = stop
        self.slider.set_record_span(start, stop)
        first, last = (self._fmt_ms(self._frame_ms(n), True) for n in (start, end))
        warning = stop > self.total_frames
        message = "Limit exceeds video. Recording stops at video end." if warning else "Recording range"
        self.slider.setToolTip(f"{message}\n{first} - {last}    |    F{start:,} - F{end-1:,} inclusive")
        return stop

    def _check_record_limit(self):
        # Reaching the final frame by stepping never ends either session.
        if (self.recording and self.is_playing and self.record_limit_end_position is not None
                and self._current_position + 1 >= self.record_limit_end_position):
            self._finish_record_playback()

    def _finish_record_playback(self):
        self._pause_playback()
        if self.recording and not self._in_interval():
            with QSignalBlocker(self.check_record):
                self.check_record.setChecked(False)
            self.stop_recording()
        else:
            self.update_ui_state()

    def on_video_finished(self):
        if (self.sender() is not self.video_thread or self._pending_seek is not None
                or self.slider.isSliderDown()):
            return
        self._at_video_end = True
        self._finish_record_playback()

    def update_time_labels(self, frame_index: int):
        pos = self._current_position
        self.lbl_frame.setText(f"Frame {pos:,} / {self.total_frames:,}")
        self.lbl_frame.setToolTip(f"CSV frame {pos:,}, decoded image {frame_index:,}")
        self.lbl_time.setText(self._clock_text(pos))

    def on_speed_changed(self, value):
        v = float(value)
        if self.video_thread:
            self.video_thread.set_speed(v)

    # ---------- behaviors ----------
    def define_behaviors(self):
        if not self.video_loaded: return False
        text = self.edit_behaviors.text().strip()
        if not text: return False
        names = []
        for t in [s.strip() for s in text.split(',') if s.strip()]:
            if t not in names: names.append(t)
        if not names:
            return False
        if self.data_modified:
            if not self._guard_unsaved("reset all labels and change behaviors"):
                return False
        elif self.csv_path and QMessageBox.question(
                self, "Start new labels?",
                "Setting behaviors starts a new CSV with empty labels. The saved file will remain unchanged. Continue?",
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            return False
        self._set_behaviors(names)
        self._remember_behaviors()
        self._set_csv_source()
        self.statusBar().showMessage("Behavior setup saved. Use Key slots to change shortcuts.", 4500)
        return True

    def _set_behaviors(self, names, flags=None, *, setup=None):
        self.history.clear()
        if setup is None:
            setup = self.working_setup
        self.behaviors = names
        self.edit_behaviors.setText(", ".join(names))
        self.edit_behaviors.setCursorPosition(0)
        self.frame_flags = flags if flags is not None else [bytearray(self.total_frames) for _ in names]
        self.check_erase.setChecked(False)
        self.record_mode.setCurrentIndex(0)
        self._reset_slots(setup)
        self.record_total_ms = 0
        self._set_total_label_text(0)

        # enable export/preview only when there is data later
        self.btn_preview.setEnabled(True)
        self.btn_export.setEnabled(True)
        self.update_ui_state()
        self._refresh_slot_title_styles()

    def _reset_slots(self, setup=None):
        # Keep manual selections for the same list in this session only.
        # Different CSV columns always start in their own order.
        same_list = setup and setup["names"] == self.behaviors
        for i, key in enumerate(self.shortcuts):
            bi = setup["keys"][i][0] if same_list else (i if i < len(self.behaviors) else None)
            self.slots[i].update(behavior=bi, key=key, pressed=False, last_position=None)
            self.overlay_labels[i].hide()
        self._refresh_slots()

    def _refresh_slots(self):
        self.slider.set_tracks(self.behaviors, self.frame_flags)
        for i, (sl, ui) in enumerate(zip(self.slots, self.slot_ui)):
            bi = sl['behavior']
            assigned = bi is not None
            name = self.behaviors[bi] if assigned else ""
            for widget in ui.values():
                widget.setVisible(assigned)
            ui['name'].setText(name)
            ui['name'].setToolTip(name)
            color = TRACK_COLORS[bi % len(TRACK_COLORS)] if assigned else "transparent"
            ui['name'].setStyleSheet(f"border-left: 4px solid {color}; padding-left: 6px;")
            key = sl['key'][0] if sl['key'] else None
            full = QKeySequence(key).toString() if key else "-"
            short = {Qt.Key_CapsLock: "Caps", Qt.Key_NumLock: "Num", Qt.Key_ScrollLock: "ScrL",
                     Qt.Key_Backspace: "Bksp", Qt.Key_Return: "Ret", Qt.Key_PageUp: "PgUp",
                     Qt.Key_PageDown: "PgDn", Qt.Key_Print: "PrtSc", Qt.Key_Insert: "Ins",
                     Qt.Key_Delete: "Del", Qt.Key_Pause: "Pau"}.get(key, full)
            keylab = ui['keylab']
            keylab.setText(short if len(short) <= 4 else
                           keylab.fontMetrics().elidedText(short, Qt.ElideRight, keylab.width()-6))
            keylab.setToolTip(full)
            self._update_slot_title(i)
        self._rebuild_key_index()
        self._refresh_slot_title_styles()

    def configure_slots(self):
        if self.recording or self.is_playing:
            return
        dialog = KeySlotsDialog(self)
        if dialog.exec_() == QDialog.Accepted:
            for sl, combo, key in zip(self.slots, dialog.combos, dialog.keys):
                sl['behavior'] = combo.currentIndex()-1 if combo.currentIndex() else None
                sl['key'] = key
            self._refresh_slots()
            self.working_setup = self._key_setup()
            self.shortcuts = list(dialog.keys)
            if self._save_preference("slot_shortcuts", self.shortcuts):
                self.statusBar().showMessage("Shortcuts saved by slot.", 4000)
            self._queue_autosave()
        dialog.deleteLater()
        self.setFocus()

    # ---------- recording ----------
    def on_record_toggled(self, checked):
        if checked:
            if not self.start_recording():
                self.check_record.setChecked(False)
        else:
            if self.recording and self.is_playing:
                self._pause_playback()
            self.stop_recording()
        self.update_ui_state()

    def _validate_recording_ready(self):
        beh_slots = [i for i in range(self.SLOTS) if self.slots[i]['behavior'] is not None]
        if not beh_slots:
            QMessageBox.warning(self, "Invalid", "Select at least one behavior for a slot.")
            return False
        missing = [i+1 for i in beh_slots if not self.slots[i]['key'] or reserved_for_erase(self.slots[i]['key'][0])]
        if missing:
            QMessageBox.warning(self, "Invalid", f"Slots with a behavior must have a physical key (check slots: {missing}).")
            return False
        keys = [self.slots[i]['key'] for i in beh_slots]
        if len(set(keys)) != len(keys):
            QMessageBox.warning(self, "Invalid", "Duplicate physical keys across behavior-assigned slots.")
            return False
        behs = [self.slots[i]['behavior'] for i in beh_slots]
        if len(set(behs)) != len(behs):
            QMessageBox.warning(self, "Invalid", "Behaviors must be unique across slots.")
            return False
        return True

    def start_recording(self, selection=None):
        if not self._can_start_recording(selection):
            return False
        if not self.behaviors:
            QMessageBox.warning(self, "No Behaviors", "Define behaviors first.")
            return False
        if not self._validate_recording_ready():
            return False
        self.update_ui_state()

        if selection is not None:
            start, last_frame = selection
            stop = last_frame + 1
        else:
            start = self._current_position
            _, stop = self._record_range(start)
        if self.record_mode.currentIndex() == 1:
            labeled = [sl['behavior'] for sl in self.slots if sl['behavior'] is not None
                       and self.frame_flags[sl['behavior']].count(1, start, stop)]
            if labeled:
                box = QMessageBox(self)
                box.setWindowTitle("Overwrite labels")
                box.setIcon(QMessageBox.Warning)
                box.setTextFormat(Qt.PlainText)
                interval = self.interval_mode.isChecked()
                box.setText("Replace assigned labels when you release a key?" if interval
                            else "Replace existing labels as the video plays?")
                names = ", ".join(self.behaviors[bi] for bi in labeled)
                first, last = (self._fmt_ms(self._frame_ms(n), True) for n in (start, stop))
                scope = ("Only the interval between key press and release is replaced. "
                         "Playback alone keeps existing labels." if interval else
                         "Only played frames are overwritten. Hold a key to mark its behavior. "
                         "Skipped frames and frames after you stop keep their labels.")
                box.setInformativeText(
                    f"{first} - {last}  (CSV frames {start:,} - {stop-1:,} inclusive)\n"
                    f"Behaviors: {names}\n\n{scope}")
                confirm = box.addButton("Start recording", QMessageBox.AcceptRole)
                cancel = box.addButton("Cancel", QMessageBox.RejectRole)
                box.setDefaultButton(cancel)
                box.setEscapeButton(cancel)
                box.exec_()
                if box.clickedButton() is not confirm:
                    return False
            self._overwrite_next = start

        # Refresh the totals from the labels retained by the selected mode.
        self.record_total_ms = 0
        self._set_total_label_text(0)
        for i in range(self.SLOTS):
            self._update_slot_title(i)

        # mark state
        self.recording = True
        self._recording_selection = selection is not None
        self.record_start_position = None
        self.record_limit_end_position = None
        self._record_arming_pending = not self._recording_selection

        if self._recording_selection:
            # Freeze the inclusive selection for this session. Keep the user's
            # minute/second limit untouched, even for a single-frame selection.
            with QSignalBlocker(self.check_record):
                self.check_record.setChecked(True)
            self.record_start_position = start
            self.record_limit_end_position = self._show_record_range(start, stop)
            self.selection_limit.setText(f"F{start:,} – F{stop-1:,}")
            self.selection_limit.setToolTip(f"Selected range  |  {stop-start:,} frames")
            if self._current_position != start:
                self._request_seek(start)
            self.statusBar().showMessage("Recording selection. Press Space to play.", 5000)
            self.setFocus()
        elif self._pending_seek is None:
            self._arm_recording()
            self._set_total_label_text(0)
        else:
            self._show_record_range(self._pending_seek[2])
        self._rebuild_key_index()
        self.update_ui_state()
        return True

    def _preview_intervals(self):
        if self.record_start_position is None:
            return
        end = self._clamp_record_frame(self._cursor_frame())
        spans = {}
        for slot in self.slots:
            if slot['pressed'] and 'interval_start' in slot:
                a, b = sorted((slot['interval_start'], end))
                spans[slot['behavior']] = (a, b, slot['erasing'])
        if spans:
            a, b, erase = next(iter(spans.values()))
            action = "erase" if erase else "overwrite" if self._overwrite_next is not None else "apply"
            label = f"F{a:,} - F{b:,}    ({b-a+1:,} frames)" if len(spans) == 1 else f"{len(spans)} pending intervals"
            instruction = f"Release to {action}" if len(spans) == 1 else "Release each key to confirm"
            self.mode_hint.setText(f"{label}\n{instruction}   |   Esc to cancel")
        elif self.slider.pending_intervals:
            self._update_mode_hint()
        self.slider.set_pending_intervals(spans)

    def _commit_interval(self, index):
        slot = self.slots[index]
        first, last = sorted((slot['interval_start'], self._clamp_record_frame(self._cursor_frame())))
        stop = last + 1
        behavior = slot['behavior']
        if slot['erasing'] or self._overwrite_next is None:
            self._edit_labels([behavior], first, stop, int(not slot['erasing']))
            return

        # One release is one reversible edit. Preserve overlaps that were
        # already committed by another key held during this same gesture.
        assigned = [s['behavior'] for s in self.slots if s['behavior'] is not None]
        edit = OverwriteEdit(self.frame_flags, first, assigned)
        edit.extend(stop)
        for bi in assigned:
            self.frame_flags[bi][first:stop] = bytes([int(bi == behavior)]) * (stop-first)
        for bi, left, right in slot.get('overlaps', ()):
            a, b = max(left, first), min(right, stop)
            if a < b and bi != behavior:
                self.frame_flags[bi][a:b] = edit.before[bi][a-first:b-first]
        for other in self.slots:
            if other is not slot and other['pressed']:
                other.setdefault('overlaps', []).append((behavior, first, stop))
        if edit.finish():
            self.history.push(edit)

    def _end_hold(self, i):
        sl = self.slots[i]
        if sl['pressed']:
            sl['pressed'] = False
            if sl.pop('erasing', False):
                self._update_mode_hint()
            sl.pop('interval_start', None)
            sl.pop('overlaps', None)
            original = sl.pop('original', None)
            if original and original.count(1-sl['hold_value']):
                self.history.push(LabelEdit(self.frame_flags, sl['hold_start'],
                                            {sl['behavior']: original}, sl['hold_value']))
            sl['last_position'] = None
            self._position_overlays()
            self._update_slot_title(i)
            self._refresh_slot_title_styles()
            if not self.is_playing:
                self.check_erase.setEnabled(self.record_mode.currentIndex() == 0 and not any(slot['pressed'] for slot in self.slots))
                self._update_erase_buttons()

    def _end_all_holds(self):
        for i in range(self.SLOTS):
            self._end_hold(i)

    def _record_playback(self):
        if self._in_interval():
            return
        if self._overwrite_next is None:
            self._apply_held_keys()
            return
        # A decoded frame can advance several timeline slots. A seek resets
        # the cursor instead, so the intervening labels are never touched.
        start = max(self._overwrite_next, self.record_start_position)
        stop = min(self._current_position + 1, self.record_limit_end_position, self.total_frames)
        if self._range_stop is not None:
            stop = min(stop, self._range_stop + 1)
        if start >= stop:
            return
        # A targeted erase suspends automatic clearing of unrelated behaviors.
        erasing = any(s.get('erasing') for s in self.slots)
        states = {s['behavior']: int(not s['erasing']) if s['pressed'] else (None if erasing else 0)
                  for s in self.slots if s['behavior'] is not None}
        if self._overwrite_edit is None:
            self._overwrite_edit = OverwriteEdit(self.frame_flags, start, states)
        self._overwrite_edit.extend(stop)
        self._overwrite_next = stop
        self._auto_cleared.clear()
        for i, value in states.items():
            if value is None:
                continue
            flags = self.frame_flags[i]
            if not erasing and not value and flags[stop-1]:
                self._auto_cleared.add(i)
            if flags.count(1-value, start, stop):
                flags[start:stop] = bytes([value]) * (stop-start)
                self.slider.labels_changed(i)
                self._mark_labels_modified()

    def _finish_overwrite(self):
        self._auto_cleared.clear()
        edit, self._overwrite_edit = self._overwrite_edit, None
        if edit is not None:
            if edit.finish():
                self.history.push(edit)
            elif self.data_modified != (not self.history.isClean()):
                self._history_changed()

    def _press_overwrite_key(self, index, erasing):
        # A press on the displayed frame affects only this behavior. Never
        # clear another label on a paused frame or advance the playback cursor.
        pos = self._current_position
        if not self.record_start_position <= pos < self.record_limit_end_position:
            return
        value = int(not erasing)
        edit = self._overwrite_edit
        if edit is not None and edit.start <= pos < edit.stop:
            # Playback can have cleared this same frame just before the press.
            self._auto_cleared.discard(index)
            if erasing:
                for other in self._auto_cleared:
                    self.frame_flags[other][pos] = 1
                    self.slider.labels_changed(other)
                self._auto_cleared.clear()
            if self.frame_flags[index][pos] == value:
                return
            self.frame_flags[index][pos] = value
            self.slider.labels_changed(index)
            self._mark_labels_modified()
        else:
            self._edit_labels([index], pos, pos+1, value)

    def _apply_held_keys(self):
        """Fill only forward playback gaps (never across a seek)."""
        if not self.recording:
            return
        end = self._current_position
        if self.record_start_position is not None and end < self.record_start_position:
            return
        if self.record_limit_end_position is not None:
            end = min(end, self.record_limit_end_position - 1)
        end = min(end, self.total_frames - 1)
        for i, sl in enumerate(self.slots):
            if not sl['pressed']:
                continue
            last = sl['last_position']
            if last is not None and end < last:
                self._end_hold(i)
                continue
            start = end if last is None else last + 1
            if start < 0 or start > end:
                continue
            flags = self.frame_flags[sl['behavior']]
            if last is None:
                sl['hold_start'] = start
                sl['hold_value'] = int(not sl['erasing'])
                sl['original'] = bytearray()
            value = sl['hold_value']
            sl['original'].extend(flags[start:end+1])
            if flags.count(1 - value, start, end + 1):
                flags[start:end+1] = bytes([value]) * (end + 1 - start)
                self.slider.labels_changed(sl['behavior'])
                self._mark_labels_modified()
            sl['last_position'] = end

    def stop_recording(self):
        if not self.recording:
            return
        self._stop_arrow()
        self._end_all_holds()
        self._finish_overwrite()
        self._overwrite_next = None
        self.check_erase.setChecked(False)
        # keep total timer label (do not reset)
        if self.record_start_position is not None:
            self._update_recording_timers()

        self.recording = False
        self._recording_selection = False
        self.slider.set_pending_intervals({})
        self.slider.set_record_span()
        self.slider.setToolTip(self._timeline_tip)
        self.record_mode.setCurrentIndex(0)
        self._record_arming_pending = False
        self.record_limit_end_position = None
        self.update_ui_state()

    # ---------- bookmarks ----------
    def add_bookmark(self):
        self._add_bookmark_at(self._current_position)

    def _add_bookmark_at(self, position):
        f = position if self._frame_slots is None else max(0, bisect_right(self._frame_slots, position)-1)
        mm, ss = divmod(int(position / self.fps) if self.fps else 0, 60)
        text = f"Frame {f} ({mm:02d}:{ss:02d})"
        for i in range(self.list_bookmarks.count()):
            it = self.list_bookmarks.item(i)
            if it.data(Qt.UserRole+1) == position:
                return
        it = QListWidgetItem(text)
        it.setData(Qt.UserRole, f)
        it.setData(Qt.UserRole + 1, position)
        self.list_bookmarks.addItem(it)
        self._queue_autosave()

    def jump_to_bookmark(self):
        item = self.list_bookmarks.currentItem()
        if not item or not self.video_thread: return
        frame = item.data(Qt.UserRole)
        if frame is None:
            parts = item.text().split()
            try: frame = int(parts[1])
            except: return
        position = item.data(Qt.UserRole + 1)
        if position is None:
            position = self._frame_position(frame)
        self.on_slider_value_changed(position)

    def delete_bookmark(self):
        for it in self.list_bookmarks.selectedItems():
            self.list_bookmarks.takeItem(self.list_bookmarks.row(it))
        self._queue_autosave()

    # ---------- preview/import/export (lightweight CSV) ----------
    def preview_result(self):
        if not self.behaviors or not self.frame_flags:
            QMessageBox.information(self, "Preview", "No data to preview.")
            return
        dlg = QDialog(self); dlg.setWindowTitle("Preview Result")
        dlg.setMinimumSize(900, 600)
        v = QVBoxLayout(dlg)
        meta = QWidget(dlg)
        meta.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        meta_v = QVBoxLayout(meta); meta_v.setContentsMargins(0,0,0,0)
        video_name = self.current_video_path or "N/A"
        hdr = QLabel(f"<b>Video:</b> {video_name} &nbsp;&nbsp; "
                     f"<b>Frames:</b> {self.total_frames} &nbsp;&nbsp; "
                     f"<b>FPS:</b> {self.fps:.2f}")
        meta_v.addWidget(hdr)
        lines = []
        for i, name in enumerate(self.behaviors):
            cnt, ms = self._behavior_total(i)
            lines.append(f"{name}: {self._fmt_ms(ms, precise=True)} ({ms/1000:.3f} s, {cnt} frames)")
        meta_v.addWidget(QLabel("<b>Totals per behavior</b><br>" + "<br>".join(lines)))
        frames_list = list(range(self.total_frames))
        basis = "Timeline frames (including AVI gaps)" if self._frame_slots is not None else "All frames"
        meta_v.addWidget(QLabel(f"{basis}: 0 .. {self.total_frames-1}"))
        v.addWidget(meta, 0)
        table = QTableWidget(len(frames_list), 1 + len(self.behaviors), dlg)
        headers = ["Frame"] + self.behaviors
        table.setHorizontalHeaderLabels(headers)
        small_font = table.font(); small_font.setPointSize(9)
        table.setFont(small_font)
        table.verticalHeader().setDefaultSectionSize(16)
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        for c in range(1, 1+len(self.behaviors)):
            table.horizontalHeader().setSectionResizeMode(c, QHeaderView.Stretch)
        for r, f in enumerate(frames_list):
            itf = QTableWidgetItem(str(f))
            itf.setTextAlignment(Qt.AlignCenter)
            itf.setFlags(itf.flags() & ~Qt.ItemIsEditable)
            table.setItem(r, 0, itf)
            for c in range(len(self.behaviors)):
                val = 1 if self.frame_flags[c][f] else 0
                it = QTableWidgetItem("1" if val else "0")
                it.setTextAlignment(Qt.AlignCenter)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                if val:
                    it.setBackground(QColor(255, 230, 160))
                table.setItem(r, 1+c, it)
        table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        table.setMinimumHeight(240)
        v.addWidget(table, 1)
        dlg.resize(1000, 700)
        dlg.exec_()

    def _mark_labels_modified(self):
        if not self.data_modified:
            self.data_modified = True
            self.lbl_csv.setText("Unsaved | " + self.lbl_csv.text())
        self._queue_autosave()

    def _set_csv_source(self, path=None, action="New"):
        self._clear_draft()
        if action == "Saved":
            self.history.setClean()
        else:
            self.history.clear()
        self.csv_path = path
        self.data_modified = False
        if path:
            text = f"{action} CSV: {os.path.basename(path)}"
        elif action == "Recovered":
            text = "Recovered labels"
        elif self.default_csv_path and os.path.isfile(self.default_csv_path):
            text = "New CSV (existing file not loaded)"
        else:
            text = "New CSV"
        self._csv_caption = text
        self.lbl_csv.setText(text)
        self.lbl_csv.setToolTip(path or self.default_csv_path or "")

    def import_labels(self):
        if not self.video_loaded:
            return
        folder = os.path.dirname(self.csv_path or self.default_csv_path or "")
        path, _ = QFileDialog.getOpenFileName(self, "Import Labels", folder, "CSV Files (*.csv)")
        if path and self._guard_unsaved("import labels"):
            self._import_csv(path)

    def _import_csv(self, path):
        try:
            names, flags, legacy, skipped = read_csv_labels(path, self.total_frames, self._frame_slots)
        except (OSError, ValueError, csv.Error) as e:
            QMessageBox.warning(self, "Import Failed", str(e))
            return
        self._set_behaviors(names, flags)
        if self.working_setup is None and not self.behavior_names:
            self._remember_behaviors()
        self._set_csv_source(path, "Imported")
        if legacy:
            QMessageBox.information(self, "AVI timeline", "This CSV uses image numbers. Labels now include the time each image stayed on screen. Export uses timeline frame numbers.")
        if skipped:
            self.statusBar().showMessage(f"Ignored {skipped} CSV rows outside the video frame range.", 5000)

    def _choose_csv_output(self):
        path = self.csv_path or self.default_csv_path or "labels.csv"
        while True:
            if os.path.isfile(path):
                box = QMessageBox(self)
                box.setWindowTitle("CSV already exists")
                box.setIcon(QMessageBox.Warning)
                box.setTextFormat(Qt.PlainText)
                box.setText(f"This file already exists.\n{path}")
                box.setInformativeText("Overwrite replaces the entire file. Save As keeps the original.")
                overwrite = box.addButton("Overwrite", QMessageBox.DestructiveRole)
                save_as = box.addButton("Save As...", QMessageBox.AcceptRole)
                cancel = box.addButton("Cancel", QMessageBox.RejectRole)
                box.setDefaultButton(save_as)
                box.setEscapeButton(cancel)
                box.exec_()
                if box.clickedButton() is overwrite:
                    return path, True
                if box.clickedButton() is not save_as:
                    return None, False
                stem = os.path.splitext(path)[0]
                path = stem + "_copy.csv"
                i = 2
                while os.path.exists(path):
                    path = f"{stem}_copy_{i}.csv"
                    i += 1
            path, _ = QFileDialog.getSaveFileName(
                self, "Export CSV", path, "CSV Files (*.csv)", options=QFileDialog.DontConfirmOverwrite
            )
            if not path:
                return None, False
            if not path.lower().endswith(".csv"):
                path += ".csv"
            if not os.path.exists(path):
                return path, False

    def export_labels(self):
        if not self.behaviors or not self.frame_flags:
            QMessageBox.information(self, "Export", "No data to export.")
            return False
        path, overwrite = self._choose_csv_output()
        if not path:
            return False
        temp_path = None
        try:
            # Finish writing before replacing a confirmed file. Never truncate a new collision.
            if overwrite:
                output = tempfile.NamedTemporaryFile(mode="w", dir=os.path.dirname(os.path.abspath(path)),
                                                     encoding="utf-8", newline="", delete=False)
                temp_path = output.name
            else:
                output = open(path, "x", encoding="utf-8", newline="")
            with output as fp:
                writer = csv.writer(fp)
                writer.writerow(["Video name", self.current_video_path or "N/A"])
                writer.writerow(["Video fps", self.fps])
                totals = [self._behavior_total(i) for i in range(len(self.behaviors))]
                writer.writerow(["Total seconds", *(ms / 1000 for _, ms in totals)])
                writer.writerow(["Total frames", *(count for count, _ in totals)])
                if self._frame_slots is not None:
                    writer.writerow(["Frame basis", "Timeline"])
                writer.writerow(["Frame", *self.behaviors])
                for f in range(self.total_frames):
                    writer.writerow([f, *(flags[f] for flags in self.frame_flags)])
            if overwrite:
                os.replace(temp_path, path)
                temp_path = None
            self._set_csv_source(path, "Saved")
            QMessageBox.information(self, "Export", f"Saved CSV to\n{path}")
            return True
        except (OSError, csv.Error) as e:
            QMessageBox.critical(self, "Export Failed", str(e))
            return False
        finally:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError:
                    self.statusBar().showMessage(f"Temporary file left at {temp_path}")

    # ---------- key events ----------
    def changeEvent(self, event):
        # A release may go to a different application after Alt+Tab.
        if event.type() == QEvent.ActivationChange and not self.isActiveWindow() and getattr(self, 'recording', False):
            self._stop_arrow()
            self._end_all_holds()
        super().changeEvent(event)

    def keyPressEvent(self, event):
        k = event.key()
        if event.modifiers() & Qt.ControlModifier and k in (Qt.Key_Z, Qt.Key_Y):
            if not event.isAutoRepeat():
                redo = k == Qt.Key_Y or event.modifiers() & Qt.ShiftModifier
                (self.btn_redo if redo else self.btn_undo).click()
            return
        # Live and review use native repeats. Interval repeats independently.
        if k in (Qt.Key_Left, Qt.Key_Right):
            if self.video_loaded and self.video_thread and (self.slider.isEnabled() or self.recording):
                if self._in_interval():
                    if event.isAutoRepeat() or self._held_arrow == k:
                        return
                    self._held_arrow = k
                    self._arrow_timer.start(250)
                self._step_frame(-1 if k == Qt.Key_Left else 1)
            return
        if event.isAutoRepeat():
            return
        if k == Qt.Key_Escape and self._in_interval():
            self._end_all_holds()
            return
        if event.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            return super().keyPressEvent(event)

        # 2) slot press handling (recording)
        slot_idx = self._key_to_slot(event)
        if slot_idx is not None and self.recording:
            sl = self.slots[slot_idx]
            bi = sl['behavior']
            if (bi is not None and not sl['pressed'] and (self._pending_seek is None or self._in_interval())
                    and not self.slider.isSliderDown() and 0 <= self._current_position < self.total_frames):
                self._arm_recording()
                sl['pressed'] = True
                # Latch per behavior so releasing Shift first cannot turn erase into add.
                sl['erasing'] = self.check_erase.isChecked() or bool(event.modifiers() & Qt.ShiftModifier)
                sl['last_position'] = None
                if sl['erasing']:
                    self._update_mode_hint()
                self.check_erase.setEnabled(False)
                self._update_erase_buttons()
                if self._in_interval():
                    sl['interval_start'] = self._clamp_record_frame(self._cursor_frame())
                elif self._overwrite_next is None:
                    self._apply_held_keys()
                else:
                    self._press_overwrite_key(bi, sl['erasing'])
                self._update_slot_title(slot_idx)
                self._refresh_slot_title_styles()
                self._position_overlays()
            return

        # 3) globals
        if k == Qt.Key_Space:
            if not self.btn_play.isEnabled():
                return
            self.toggle_play_pause(); return

        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.isAutoRepeat(): return
        if event.key() in (Qt.Key_Left, Qt.Key_Right):
            if event.key() == self._held_arrow:
                self._stop_arrow()
            return
        slot_idx = self._key_to_slot(event)
        if slot_idx is not None and self.recording:
            if self._in_interval() and self.slots[slot_idx]['pressed']:
                self._commit_interval(slot_idx)
            self._end_hold(slot_idx)
            return
        super().keyReleaseEvent(event)

    # ---------- close ----------
    def closeEvent(self, e):
        if self.recording:
            if self.is_playing:
                self._pause_playback()
            self.check_record.setChecked(False)
        if not self._guard_unsaved("exit"):
            e.ignore()
            return
        self._save_session()
        self._clear_draft()
        if self.video_thread:
            self.video_thread.stop(); self.video_thread.wait()
        e.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setApplicationVersion(VERSION)
    m = MainWindow(QSettings("MBTI", "BehaviorAnnotation"), recovery.recovery_folder())
    m.showMaximized()
    QTimer.singleShot(0, m.restore_last_session)
    sys.exit(app.exec_())
