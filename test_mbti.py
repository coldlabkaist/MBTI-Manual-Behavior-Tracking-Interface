"""Run with the MBTI environment using python -m unittest test_mbti."""
import csv
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtGui import QKeyEvent, QMouseEvent, QWheelEvent, QFontDatabase
from PyQt5.QtCore import QPoint
from PyQt5.QtTest import QTest
import MBTI as m


class LabelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = m.QApplication.instance() or m.QApplication([])
        # The Windows offscreen plugin may not find system fonts automatically.
        if os.name == "nt":
            for name in ("segoeui", "seguisb", "segoeuib", "consola", "consolab"):
                QFontDatabase.addApplicationFont(f"C:/Windows/Fonts/{name}.ttf")

    def setUp(self):
        self.w = w = m.MainWindow()
        w.video_loaded = True
        w.current_video_path = "sample.mp4"
        w.total_frames = 3600
        w.video_thread = Mock()
        w._set_behaviors(["A", "B"])
        w._set_csv_source()
        for i in range(2):
            w.slots[i]["key"] = (m.Qt.Key_A + i, 0)
        self.image = m.QImage(8, 8, m.QImage.Format_RGB32)
        self.image.fill(0)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "out.csv"
        info = patch.object(m.QMessageBox, "information")
        info.start()
        self.addCleanup(info.stop)
        self.addCleanup(w.deleteLater)

    def start(self):
        self.w.check_record.click()
        self.assertTrue(self.w.recording)
        self.w.btn_play.click()
        self.show(0)

    def key(self, down, i=0):
        event = QKeyEvent(m.QEvent.KeyPress if down else m.QEvent.KeyRelease,
                          m.Qt.Key_A + i, m.Qt.NoModifier, chr(97 + i))
        (self.w.keyPressEvent if down else self.w.keyReleaseEvent)(event)

    def show(self, frame, seek=False):
        self.w._display_frame(self.image, frame, seeked=seek)

    def export(self):
        w = self.w
        if w.is_playing:
            w.btn_play.click()
        if w.recording:
            w.check_record.click()
        with patch.object(w, "_choose_csv_output", return_value=(str(self.path), False)):
            self.assertTrue(w.export_labels())
        with self.path.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.reader(stream))
        header = next(i for i, row in enumerate(rows) if row[0] == "Frame")
        for i in range(2):
            flags = [int(row[i + 1]) for row in rows[header + 1:]]
            self.assertEqual(flags, list(w.frame_flags[i]))
            self.assertEqual(int(rows[3][i+1]), sum(flags))
            seconds = float(rows[2][i+1])
            self.assertAlmostEqual(seconds, sum(flags) / w.fps, delta=0.000501)
            self.assertEqual(w.slot_ui[i]["title"].text(), w._fmt_ms(round(seconds*1000), True))
        return rows

    def test_replay_overlap_and_erase(self):
        w = self.w
        self.start()
        self.key(True)
        self.key(True, 1)
        self.show(119)
        self.key(False, 1)
        self.key(False)
        self.assertEqual(w.slot_ui[0]["title"].text(), "00:04.000")
        w._set_csv_source()
        for hold in [False, True]:
            self.show(0, seek=True)
            if hold:
                self.key(True)
            for f in range(1, 120):
                self.show(f)
            self.key(False)
            self.assertFalse(w.data_modified)
            self.assertEqual(w._behavior_total(0), (120, 4000))
        w.btn_play.click()
        w.check_erase.click()
        self.assertTrue(w.check_erase.isChecked())
        self.show(30, seek=True)
        self.key(True)
        w.btn_play.click()
        self.show(59)
        self.key(False)
        self.show(119)
        self.assertEqual(w._behavior_total(0), (90, 3000))
        self.assertEqual(w._behavior_total(1), (120, 4000))
        self.assertTrue(w.data_modified)
        self.export()
        self.assertFalse(w.check_erase.isChecked())

    def test_short_bouts_reassignment_and_import(self):
        w = self.w
        self.start()
        for start, end in [(1720, 1728), (1747, 1755), (1767, 1777), (1791, 1794)]:
            self.show(start)
            self.key(True)
            self.show(end)
            self.key(False)
        self.assertEqual(w.slot_ui[0]["title"].text(), "00:01.100")
        self.assertEqual(self.export()[2][1], "1.1")
        def swap(dialog):
            dialog.combos[0].setCurrentIndex(2)
            dialog.combos[1].setCurrentIndex(1)
            dialog.apply_slots()
            return dialog.result()
        with patch.object(m.KeySlotsDialog, "exec_", swap):
            w.configure_slots()
        self.assertEqual(w.slot_ui[1]["title"].text(), "00:01.100")
        self.assertEqual(w.slot_ui[0]["title"].text(), "00:00.000")
        w._reset_slots()
        self.assertEqual(w.slot_ui[0]["title"].text(), "00:01.100")
        w._import_csv(str(self.path))
        # Reimport uses the last applied setup, including the swapped slots.
        self.assertEqual(w.slot_ui[1]["name"].text(), "A")
        self.assertEqual(w.slot_ui[1]["title"].text(), "00:01.100")

    def test_seek_and_wrap_do_not_fill_intervening_frames(self):
        w = self.w
        w.spin_limit.setValue(3)
        self.start()
        self.key(True)
        self.show(900, seek=True)
        self.key(False)
        self.assertEqual(w._behavior_total(0), (1, 33))
        w.btn_play.click()
        self.show(3599, seek=True)
        self.key(True)
        w.btn_play.click()
        self.assertFalse(w.slots[0]["pressed"])
        w._pending_seek = None
        self.show(0, seek=True)
        self.show(35)
        self.key(False)
        self.assertEqual(w._behavior_total(0), (2, 67))
        self.export()

    def test_limit_clips_skipped_preview_frames(self):
        self.w.fps = 29.97
        self.w.spin_limit.setValue(1)
        self.start()
        self.key(True)
        self.show(1805)
        self.assertFalse(self.w.recording)
        self.assertEqual(self.w._behavior_total(0), (1798, 59993))
        self.export()

    def test_one_minute_includes_last_frame_exactly_once(self):
        self.start()
        self.key(True)
        self.show(1798)
        self.assertTrue(self.w.recording)
        self.show(1799)
        self.assertFalse(self.w.recording)
        self.assertEqual(self.w.record_total_ms, 60000)
        self.assertEqual(self.w.slot_ui[0]["title"].text(), "01:00.000")
        self.assertEqual(self.export()[2][1], "60.0")

    def test_seconds_limit_input_and_inclusive_end(self):
        w = self.w
        self.show(100, seek=True)
        w.spin_limit.selectAll()
        QTest.keyClicks(w.spin_limit, "0")
        self.assertFalse(w.check_record.isEnabled())
        self.assertFalse(w.start_recording())
        w.spin_limit_sec.selectAll()
        QTest.keyClicks(w.spin_limit_sec, "15")
        self.assertTrue(w.check_record.isEnabled())
        w.check_record.click()
        self.assertFalse(w.spin_limit_sec.isEnabled())
        self.assertEqual(w.slider.record_span, (100, 550))
        self.assertEqual(w.record_limit_end_position, 550)
        w.btn_play.click()
        self.key(True)
        self.show(548)
        self.assertTrue(w.recording)
        self.show(549)
        self.assertFalse(w.recording)
        self.assertTrue(w.spin_limit_sec.isEnabled())
        self.assertEqual(w.slider._intervals(0), [(100, 549)])
        self.assertEqual(w.record_total_ms, 15000)
        self.assertEqual(self.export()[2][1], "15.0")

    def test_mixed_limit_and_fractional_fps(self):
        w = self.w
        w.fps = 29.97
        w.spin_limit.setValue(1)
        w.spin_limit_sec.setValue(30)
        self.start()
        self.assertEqual(w.slider.record_span, (0, 2697))
        self.key(True)
        self.show(2700)
        self.assertEqual(sum(w.frame_flags[0]), 2697)
        self.assertFalse(w.recording)
        self.assertEqual(w._autosave_timer.interval(), 60_000)

    def test_erase_range_inclusive_and_undo(self):
        w = self.w
        for flags in w.frame_flags:
            flags[29:61] = bytes([1]) * 32
        w._erase_labels([0], 30, 60)
        self.assertEqual(w._behavior_total(0), (2, 67))
        self.assertEqual(w.frame_flags[0][29], 1)
        self.assertEqual(w.frame_flags[0][60], 1)
        self.assertEqual(w._behavior_total(1), (32, 1067))
        self.assertEqual(w.slot_ui[0]["title"].text(), "00:00.067")
        self.assertTrue(w.data_modified)
        w.btn_undo.click()
        self.assertEqual(w.frame_flags[0], w.frame_flags[1])
        self.assertFalse(w.data_modified)
        self.assertFalse(w.btn_undo.isEnabled())
        w._erase_labels([0], 30, 60)
        self.export()
        self.assertTrue(w.btn_undo.isEnabled())
        self.assertFalse(w.data_modified)
        w.btn_undo.click()
        self.assertTrue(w.data_modified)
        w.btn_redo.click()
        self.assertFalse(w.data_modified)
        self.assertTrue(w.lbl_csv.text().startswith("Saved CSV"))

    def test_dialog_time_bounds_and_full_video(self):
        w = self.w
        w.frame_flags[0][30] = 1
        w.frame_flags[1][3599] = 1
        dlg = m.EraseLabelsDialog(w)
        self.addCleanup(dlg.deleteLater)
        dlg.checks[0].click()
        self.assertFalse(dlg.review.isEnabled())
        dlg.times[0].setText("00:01")
        self.assertFalse(dlg.review.isEnabled())
        dlg.times[1].setText("00:01.000")
        self.assertEqual(dlg.interval, (30, 31))
        self.assertTrue(dlg.review.isEnabled())
        dlg.times[1].setText("03:99")
        self.assertFalse(dlg.review.isEnabled())
        dlg.full.click()
        self.assertEqual(dlg.interval, (0, 3600))
        dlg._select_all(True)
        self.assertEqual(dlg.selected, [0, 1])
        self.assertEqual(dlg.counts, [1, 1])
        self.assertTrue(dlg.review.isEnabled())
        dlg._select_all(False)
        self.assertFalse(dlg.review.isEnabled())

    def test_bulk_erase_confirmation_and_cancel(self):
        w = self.w
        for flags in w.frame_flags:
            flags[0] = flags[-1] = 1

        def choose(dialog):
            dialog.full.click()
            dialog.checks[1].click()
            dialog.review.click()
            return dialog.result()

        def click_confirmation(box):
            next(b for b in box.buttons() if b.text() == choice).click()

        with patch.object(m.EraseLabelsDialog, "exec_", choose), patch.object(m.QMessageBox, "exec_", click_confirmation):
            choice = "Cancel"
            w.btn_erase_range.click()
            self.assertEqual(w._behavior_total(1), (2, 67))
            self.assertFalse(w.data_modified)
            choice = "Erase labels"
            w.btn_erase_range.click()
        self.assertEqual(w._behavior_total(1), (0, 0))
        self.assertEqual(w._behavior_total(0), (2, 67))
        w._erase_labels([0, 1], 0, w.total_frames)
        self.assertEqual(w._behavior_total(0), (0, 0))
        w.btn_undo.click()
        self.assertTrue(w.data_modified)
        self.assertEqual(w._behavior_total(0), (2, 67))
        self.assertEqual(w._behavior_total(1), (0, 0))

    def test_erase_guard_and_new_edits(self):
        w = self.w
        self.start()
        self.assertFalse(w.btn_erase_range.isEnabled())
        self.key(True)
        w.btn_play.click()
        self.assertFalse(w.btn_erase_range.isEnabled())
        self.key(False)
        self.assertTrue(w.btn_erase_range.isEnabled())
        w._erase_labels([0], 0, 1)
        self.assertTrue(w.btn_undo.isEnabled())
        self.key(True, 1)
        self.key(False, 1)
        self.assertEqual(w.history.count(), 3)
        w.btn_undo.click()
        self.assertEqual([sum(c) for c in w.frame_flags], [0, 0])
        w.btn_undo.click()
        self.assertEqual([sum(c) for c in w.frame_flags], [1, 0])
        w.btn_undo.click()
        self.assertFalse(w.data_modified)

    def test_sparse_avi_roundtrip_and_legacy_conversion(self):
        w = self.w
        w._frame_slots = list(range(0, 3600, 2))
        self.start()
        self.key(True)
        self.show(15)
        self.key(False)
        self.assertEqual(w._behavior_total(0), (31, 1033))
        rows = self.export()
        self.assertIn(["Frame basis", "Timeline"], rows)
        w._import_csv(str(self.path))
        self.assertEqual(w._behavior_total(0), (31, 1033))
        self.path.write_text("Frame,A,B\n1,1,0\n2,0,1\n", encoding="utf-8")
        w._import_csv(str(self.path))
        self.assertEqual(list(w.frame_flags[0][:6]), [0, 0, 1, 1, 0, 0])

    def test_add_and_overwrite_modes(self):
        w = self.w
        w.frame_flags[0][8] = w.frame_flags[1][30] = 1
        for frame in (29, 30, 31, 1829, 1830):
            w.frame_flags[0][frame] = 1
        original = [bytes(flags) for flags in w.frame_flags]
        w.slots[1]["behavior"] = None
        w._refresh_slots()
        self.start()
        self.show(30)
        w.btn_play.click()
        w.check_record.click()
        self.assertEqual(w.frame_flags[0][8], 1)
        self.assertFalse(w.data_modified)
        w.slider.set_selection((20, 30))
        w.record_mode.setCurrentIndex(1)

        def answer(box):
            self.assertIn("00:01.000 - 01:01.000", box.informativeText())
            self.assertIn("30 - 1,829 inclusive", box.informativeText())
            next(b for b in box.buttons() if b.text() == choice).click()

        with patch.object(m.QMessageBox, "exec_", answer):
            choice = "Cancel"
            w.check_record.click()
            self.assertFalse(w.recording)
            self.assertEqual(w.frame_flags, original)
            self.assertEqual(w.history.count(), 0)
            choice = "Start recording"
            w.check_record.click()
        self.assertTrue(w.recording)
        self.assertEqual(w.slider.record_span, (30, 1830))
        self.assertEqual(w.frame_flags, original)
        self.assertFalse(w.data_modified)
        self.key(True)
        w.btn_play.click()
        self.show(30)
        self.key(False)
        self.show(35)
        w.btn_play.click()
        self.assertEqual(w.frame_flags[0][30], 1)
        self.assertEqual(w.frame_flags[0][31], 0)
        self.assertEqual(w.frame_flags[1], original[1])
        w.btn_undo.click()
        self.assertEqual(w.frame_flags, original)
        w.btn_redo.click()
        w.check_record.click()
        self.assertEqual(w.record_mode.currentIndex(), 0)
        self.assertEqual(w.slider._intervals(0), [(8, 8), (29, 30), (1829, 1830)])
        w._reset_slots()
        self.export()

    def test_overwrite_no_overlap_and_rewind(self):
        w = self.w
        w.spin_limit.setValue(0)
        w.spin_limit_sec.setValue(1)
        w.record_mode.setCurrentIndex(1)
        w.frame_flags[0][99] = w.frame_flags[0][130] = 1
        w.on_slider_value_changed(100)
        self.assertFalse(w.check_record.isEnabled())
        self.assertFalse(w.start_recording())
        w._pending_seek = None
        self.show(100, seek=True)
        with patch.object(m.QMessageBox, "exec_") as confirm:
            w.check_record.click()
            confirm.assert_not_called()
        self.assertTrue(w.recording)
        self.assertFalse(w.data_modified)
        w.on_slider_value_changed(80)
        w._pending_seek = None
        self.show(80, seek=True)
        self.assertEqual(w.slider.record_span, (100, 130))
        self.key(True, 1)
        self.key(False, 1)
        self.assertEqual(sum(w.frame_flags[1]), 0)
        self.show(100, seek=True)
        self.key(True, 1)
        w.btn_play.click()
        self.show(135)
        self.assertFalse(w.recording)
        self.assertEqual(w.slider._intervals(0), [(99, 99), (130, 130)])
        self.assertEqual(w.slider._intervals(1), [(100, 129)])

    def test_overwrite_clips_at_video_end_and_undo_restores_all(self):
        w = self.w
        self.show(3590, seek=True)
        w.record_mode.setCurrentIndex(1)
        w.spin_limit.setValue(0)
        w.spin_limit_sec.setValue(1)
        for flags in w.frame_flags:
            flags[3589:] = bytes([1])*11
        def answer(box):
            self.assertIn("3,590 - 3,599 inclusive", box.informativeText())
            next(b for b in box.buttons() if b.text() == "Start recording").click()
        with patch.object(m.QMessageBox, "exec_", answer):
            w.check_record.click()
        self.assertIn("exceeds", w.slider.toolTip())
        self.assertEqual([sum(col) for col in w.frame_flags], [11, 11])
        w.btn_play.click()
        self.show(3599)
        w.check_record.click()
        self.assertEqual([sum(col) for col in w.frame_flags], [1, 1])
        self.assertEqual(w.history.count(), 1)
        w.btn_undo.click()
        self.assertEqual([sum(col) for col in w.frame_flags], [11, 11])
        self.assertFalse(w.data_modified)

    def arm_overwrite(self):
        w = self.w
        w.record_mode.setCurrentIndex(1)
        def accept(box):
            next(b for b in box.buttons() if b.text() == "Start recording").click()
        with patch.object(m.QMessageBox, "exec_", accept):
            w.check_record.click()
        self.assertTrue(w.recording)

    def test_overwrite_early_stop_and_replacement(self):
        w = self.w
        w.frame_flags[0][:] = bytes([1])*w.total_frames
        self.show(90, seek=True)
        self.arm_overwrite()
        w.check_record.click()
        self.assertFalse(w.data_modified)
        self.assertEqual(w.history.count(), 0)
        self.assertEqual(sum(w.frame_flags[0]), w.total_frames)
        self.arm_overwrite()
        w.btn_play.click()
        self.show(104)
        self.assertEqual(w.slider._intervals(0), [(0, 89), (105, 3599)])
        self.assertEqual(w.slot_ui[0]["title"].text(), "01:59.500")
        self.key(True, 1)
        self.show(115)
        self.key(False, 1)
        self.show(119)
        w.check_record.click()
        self.assertFalse(w.recording or w.is_playing)
        self.assertEqual(w.slider._intervals(0), [(0, 89), (120, 3599)])
        self.assertEqual(w.slider._intervals(1), [(104, 115)])
        self.assertEqual(w.history.count(), 1)
        w.btn_undo.click()
        self.assertEqual([sum(c) for c in w.frame_flags], [3600, 0])
        w.btn_redo.click()
        self.assertEqual([sum(c) for c in w.frame_flags], [3570, 12])
        self.export()

    def test_overwrite_pause_resume_and_seek_gaps(self):
        w = self.w
        w.frame_flags[0][:] = bytes([1])*w.total_frames
        self.show(100, seek=True)
        self.arm_overwrite()
        w.btn_play.click()
        self.show(109)
        self.key(True)
        self.key(False)
        w.btn_play.click()
        self.assertEqual(w.slider._intervals(0), [(0, 99), (109, 3599)])
        w.btn_play.click()
        self.show(113)
        w.btn_play.click()
        self.assertEqual(w.slider._intervals(0), [(0, 99), (109, 109), (114, 3599)])
        self.show(190, seek=True)
        self.show(200, seek=True)
        self.assertEqual(w.frame_flags[0][200], 1)
        w.btn_play.click()
        self.show(204)
        w.check_record.click()
        self.assertEqual(w.slider._intervals(0), [(0, 99), (109, 109), (114, 199), (205, 3599)])
        w.btn_undo.click()
        self.assertEqual(w.slider._intervals(0), [(0, 99), (109, 109), (114, 3599)])

    def test_frame_switch_is_local_and_locked_during_seek(self):
        w = self.w
        self.show(32)
        switch = w.slot_ui[0]["switch"]
        switch.click()
        self.assertEqual(list(w.frame_flags[0][31:34]), [0, 1, 0])
        self.assertTrue(w.data_modified)
        self.assertEqual(w.slot_ui[0]["title"].text(), "00:00.033")
        w.btn_next.click()
        self.assertEqual(w._pending_seek[2], 33)
        self.assertFalse(switch.isEnabled())
        w._pending_seek = None
        self.show(33, seek=True)
        self.assertFalse(switch.isChecked())
        w.btn_play.click()
        self.assertFalse(switch.isEnabled())
        w.btn_play.click()
        self.show(32, seek=True)
        switch.click()
        self.assertEqual(sum(w.frame_flags[0]), 0)
        self.assertEqual(w._behavior_total(0), (0, 0))

    def test_badges_follow_behavior_colors_and_only_show_held_keys(self):
        w = self.w
        w._set_behaviors([f"Behavior {i+1}" for i in range(9)] + ["A long name " * 10])
        w.slots[0]["behavior"], w.slots[9]["behavior"] = 9, 0
        w._refresh_slots()
        w.resize(1200, 800)
        w.show()
        self.app.processEvents()
        w.interval_mode.click()
        w.check_record.click()
        badges = w.overlay_labels
        QTest.keyPress(w, m.Qt.Key_0, m.Qt.ShiftModifier)
        self.assertTrue(badges[9].erasing)
        self.assertEqual(badges[9].color.name(), m.TRACK_COLORS[0])
        self.assertEqual(badges[9].key, "0")
        self.assertEqual(badges[9].x(), 10)
        for i in range(1, 10):
            QTest.keyPress(w, m.Qt.Key_0+i)
        self.app.processEvents()
        self.assertEqual(len(set(b.color.name() for b in badges)), 10)
        self.assertEqual(badges[0].name, w.behaviors[9])
        for i, badge in enumerate(badges):
            self.assertTrue(badge.isVisible())
            self.assertTrue(w.view.viewport().rect().contains(badge.geometry()))
            self.assertFalse(any(badge.geometry().intersects(b.geometry()) for b in badges[:i]))
        w.check_overlay.click()
        self.assertTrue(all(b.isHidden() for b in badges))
        w.check_overlay.click()
        self.assertTrue(all(b.isVisible() for b in badges))
        QTest.keyRelease(w, m.Qt.Key_1)
        self.assertTrue(badges[0].isHidden())
        self.assertEqual(badges[1].x(), 10)
        QTest.keyClick(w, m.Qt.Key_Escape)
        self.assertTrue(all(b.isHidden() for b in badges))
        w.hide()

    def test_shift_is_reserved_in_key_slots(self):
        dialog = m.KeySlotsDialog(self.w)
        self.addCleanup(dialog.deleteLater)
        original = dialog.keys[0]
        dialog.capture(0)
        for key in (m.Qt.Key_Shift, m.Qt.Key_A, m.Qt.Key_1, m.Qt.Key_Exclam):
            dialog.keyPressEvent(QKeyEvent(m.QEvent.KeyPress, key, m.Qt.ShiftModifier))
            self.assertEqual(dialog.capturing, 0)
        for symbol in '!@#$%^&*()_+{}|:"<>?~':
            dialog.keyPressEvent(QKeyEvent(m.QEvent.KeyPress, ord(symbol), m.Qt.NoModifier, symbol))
            self.assertEqual(dialog.capturing, 0)
        self.assertEqual(dialog.keys[0], original)
        QTest.keyClick(dialog, m.Qt.Key_1)
        self.assertEqual(dialog.keys[0][0], m.Qt.Key_1)
        self.assertIsNone(dialog.capturing)

    def test_live_shift_number_erase_and_release_shift_first(self):
        w = self.w
        w._reset_slots()
        w._edit_labels([0, 1], 0, 20, 1)
        self.start()
        self.show(5)
        w.keyPressEvent(QKeyEvent(m.QEvent.KeyPress, m.Qt.Key_Exclam, m.Qt.ShiftModifier, "!"))
        self.show(9)
        w.keyReleaseEvent(QKeyEvent(m.QEvent.KeyRelease, m.Qt.Key_Shift, m.Qt.NoModifier))
        self.show(11)
        QTest.keyRelease(w, m.Qt.Key_1)
        self.show(16)
        w.btn_play.click()
        self.assertEqual(w.slider._intervals(0), [(0, 4), (12, 19)])
        self.assertEqual(w.slider._intervals(1), [(0, 19)])
        w.btn_undo.click()
        self.assertEqual(w.slider._intervals(0), [(0, 19)])
        self.show(25, seek=True)
        QTest.keyClick(w, m.Qt.Key_1)
        self.assertTrue(w.frame_flags[0][25])

    def test_interval_shift_reverse_erase_and_cancel(self):
        w = self.w
        w._edit_labels([0, 1], 0, 20, 1)
        w.interval_mode.click()
        w.check_record.click()
        self.show(15, seek=True)
        QTest.keyPress(w, m.Qt.Key_A, m.Qt.ShiftModifier)
        self.show(5, seek=True)
        self.assertEqual(w.slider.pending_intervals, {0: (5, 15, True)})
        self.assertEqual(w.slider._intervals(0), [(0, 19)])
        QTest.keyRelease(w, m.Qt.Key_A, m.Qt.ShiftModifier)
        self.assertEqual(w.slider._intervals(0), [(0, 4), (16, 19)])
        QTest.keyPress(w, m.Qt.Key_B, m.Qt.ShiftModifier)
        self.show(18, seek=True)
        QTest.keyClick(w, m.Qt.Key_Escape)
        QTest.keyRelease(w, m.Qt.Key_B, m.Qt.ShiftModifier)
        self.assertEqual(w.slider._intervals(1), [(0, 19)])
        w.btn_undo.click()
        self.assertEqual(w.slider._intervals(0), [(0, 19)])

    def test_interval_shift_preserves_other_overwrite_tracks(self):
        w = self.w
        w._edit_labels([0, 1], 0, 20, 1)
        w.interval_mode.click()
        self.arm_overwrite()
        self.show(5, seek=True)
        QTest.keyPress(w, m.Qt.Key_A, m.Qt.ShiftModifier)
        self.show(10, seek=True)
        QTest.keyRelease(w, m.Qt.Key_A, m.Qt.ShiftModifier)
        self.assertEqual(w.slider._intervals(0), [(0, 4), (11, 19)])
        self.assertEqual(w.slider._intervals(1), [(0, 19)])

    def test_live_shift_suspends_automatic_overwrite_for_other_tracks(self):
        w = self.w
        w._edit_labels([0, 1], 0, 20, 1)
        self.arm_overwrite()
        w.btn_play.click()
        self.show(5)
        QTest.keyPress(w, m.Qt.Key_A, m.Qt.ShiftModifier)
        self.show(10)
        QTest.keyRelease(w, m.Qt.Key_A, m.Qt.ShiftModifier)
        self.show(12)
        w.btn_play.click()
        self.assertEqual(w.slider._intervals(0), [(13, 19)])
        self.assertEqual(w.slider._intervals(1), [(5, 10), (13, 19)])
        w.btn_undo.click()
        for index in (0, 1):
            self.assertEqual(w.slider._intervals(index), [(0, 19)])

    def test_ten_slots_and_popup_key_capture(self):
        w = self.w
        w._set_behaviors([f"Behavior {i}" for i in range(10)])
        self.assertEqual([sl["behavior"] for sl in w.slots], list(range(10)))
        self.assertEqual(w.slots[9]["key"][0], m.Qt.Key_0)

        def configure(dialog):
            dialog.buttons[9].click()
            QTest.keyClick(dialog, m.Qt.Key_1)
            dialog.apply_slots()
            self.assertNotEqual(dialog.result(), m.QDialog.Accepted)
            dialog.buttons[9].click()
            QTest.keyClick(dialog, m.Qt.Key_G)
            dialog.apply_slots()
            return dialog.result()

        with patch.object(m.KeySlotsDialog, "exec_", configure):
            w.configure_slots()
        self.assertEqual(w.slots[9]["key"][0], m.Qt.Key_G)
        self.start()
        QTest.keyPress(w, m.Qt.Key_G)
        self.show(29)
        QTest.keyRelease(w, m.Qt.Key_G)
        self.assertEqual(w._behavior_total(9), (30, 1000))
        self.assertEqual(self.export()[3][-1], "30")

    def test_timeline_drag_trim_and_play_inclusive(self):
        w = self.w
        slider = w.slider
        slider.resize(800, 70)
        slider.configure(300, 30)

        def drag(start, end, offset, modifier):
            QTest.mousePress(slider, m.Qt.LeftButton, modifier, QPoint(slider._x(start)+offset, 43))
            QTest.mouseRelease(slider, m.Qt.LeftButton, modifier, QPoint(slider._x(end)+offset, 43))

        drag(150, 80, 0, m.Qt.ShiftModifier)
        self.assertEqual(slider.selection, (80, 150))
        drag(80, 91, -4, m.Qt.NoModifier)
        drag(150, 120, 4, m.Qt.NoModifier)
        self.assertEqual(slider.selection, (91, 120))
        dialog = m.EraseLabelsDialog(w)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.interval, (91, 121))
        w.btn_range.click()
        self.assertEqual(w._pending_seek[2], 91)
        w._pending_seek = None
        self.show(91, seek=True)
        self.show(119)
        self.assertTrue(w.is_playing)
        self.show(120)
        self.assertFalse(w.is_playing)
        w.btn_clear.click()
        self.assertIsNone(slider.selection)
        self.assertFalse(w.data_modified)

    def test_live_tracks_press_repeat_release_and_paused_tap(self):
        w = self.w
        w.slider.configure(w.total_frames, w.fps)
        w._refresh_slots()
        self.start()
        self.show(10)
        self.key(True)
        self.assertEqual(w.slider._intervals(0), [(10, 10)])
        self.show(14)
        self.assertEqual(w.slider._intervals(0), [(10, 14)])
        w.keyReleaseEvent(QKeyEvent(m.QEvent.KeyRelease, m.Qt.Key_A, m.Qt.NoModifier, "a", True))
        self.show(17)
        self.key(False)
        self.show(22)
        self.assertEqual(w.slider._intervals(0), [(10, 17)])
        w.btn_play.click()
        self.key(True)
        self.key(False)
        self.assertEqual(w.slider._intervals(0), [(10, 17), (22, 22)])
        self.assertEqual(self.export()[3][1], "9")

    def test_tracks_follow_frame_edits_erase_undo_and_import(self):
        w = self.w
        w.slider.configure(w.total_frames, w.fps)
        w._refresh_slots()
        track = w.slider
        for frame in (0, 1, 2, 3599):
            self.show(frame, seek=True)
            w.slot_ui[0]["switch"].click()
        self.assertEqual(track._intervals(0), [(0, 2), (3599, 3599)])
        w._erase_labels([0], 1, 2)
        self.assertEqual(track._intervals(0), [(0, 0), (2, 2), (3599, 3599)])
        w.btn_undo.click()
        self.assertEqual(track._intervals(0), [(0, 2), (3599, 3599)])
        self.export()
        w._set_behaviors(["New"])
        self.assertEqual(track._intervals(0), [])
        w._import_csv(str(self.path))
        self.assertEqual(track._intervals(0), [(0, 2), (3599, 3599)])
        self.assertEqual(track._intervals(1), [])

    def test_single_frame_track_seek_and_zoom(self):
        w = self.w
        s = w.slider
        s.configure(w.total_frames, w.fps)
        w._refresh_slots()
        s.resize(800, s.height())
        self.show(1001, seek=True)
        w.slot_ui[0]["switch"].click()
        self.show(5, seek=True)
        x = s._x(1001)
        self.assertNotEqual(s._frame(x), 1001)
        QTest.mouseClick(s, m.Qt.LeftButton, m.Qt.NoModifier, QPoint(x, s.TRACK_TOP+7))
        self.assertEqual(w._pending_seek[2], 1001)
        w._pending_seek = None
        self.show(1001, seek=True)
        s.set_selection((990, 1020))
        w.btn_zoom_range.click()
        self.assertEqual(s.visible_frames, (990, 1020))
        self.assertEqual([s._frame(s._x(i)) for i in range(990, 1021)], list(range(990, 1021)))
        self.app.sendEvent(s, QMouseEvent(m.QEvent.MouseMove, QPoint(s._x(1001), s.TRACK_TOP+7),
                                          m.Qt.NoButton, m.Qt.NoButton, m.Qt.NoModifier))
        self.assertIn("F1001-1001", s._hover_text(1001))
        w.btn_tracks.click()
        self.assertEqual(s.height(), 70)
        w.btn_tracks.click()
        self.assertGreater(s.height(), 70)
        self.show(1021, seek=True)
        self.assertEqual(s.visible_frames, (1006, 1036))
        w.btn_zoom_range.click()
        self.assertFalse(s.zoomed)
        self.assertEqual(s.selection, (990, 1020))

    def test_zoom_and_pan_dont_seek(self):
        w = self.w
        s = w.slider
        s.configure(w.total_frames, w.fps)
        w._refresh_slots()
        s.resize(800, s.height())
        self.show(50, seek=True)
        s.set_selection((900, 1200))
        w.btn_zoom_range.click()
        self.assertEqual(s.visible_frames, (900, 1200))
        w._sync_position()
        self.assertEqual(s.visible_frames, (900, 1200))
        w.btn_zoom_in.click()
        self.assertEqual(s.visible_frames, (975, 1125))
        w.btn_zoom_out.click()
        self.assertEqual(s.visible_frames, (900, 1200))
        def wheel(delta, mod=m.Qt.NoModifier):
            pos = QPoint(s._x(1050), 45)
            self.app.sendEvent(s, QWheelEvent(pos, pos, QPoint(), QPoint(0, delta),
                                               m.Qt.NoButton, mod, m.Qt.NoScrollPhase, False))
        wheel(120)
        self.assertEqual(s.visible_frames, (975, 1125))
        wheel(-120, m.Qt.ShiftModifier)
        self.assertEqual(s.visible_frames, (1005, 1155))
        wheel(-120)
        self.assertEqual(s.visible_frames, (960, 1260))
        w.btn_zoom_range.click()
        self.assertEqual(s.visible_frames, (0, 3599))
        self.assertEqual(s.selection, (900, 1200))
        self.assertEqual((w._current_position, s.value(), s.sliderPosition()), (50, 50, 50))
        self.assertIsNone(w._pending_seek)

    def test_right_drag_and_menu(self):
        w = self.w
        s = w.slider
        s.configure(w.total_frames, w.fps)
        w._refresh_slots()
        s.resize(800, s.height())
        s.set_selection((0, 200))
        s.zoom_range()
        s.set_selection(None)
        menus = []
        with patch.object(m.QMenu, 'exec_') as popup:
            QTest.mousePress(s, m.Qt.RightButton, m.Qt.NoModifier, QPoint(s._x(101), 42))
            QTest.mouseRelease(s, m.Qt.RightButton, m.Qt.NoModifier, QPoint(s._x(31), 42))
            popup.assert_called_once()
        self.assertEqual(s.selection, (31, 101))
        self.assertIsNone(w._pending_seek)
        self.assertEqual(s.value(), 0)
        def action(label, row=-1):
            menu = w._make_range_menu(35, row)
            menus.append(menu)
            return next(a for a in menu.actions() if a.text() == label)
        action("Add behavior").menu().actions()[0].trigger()
        self.assertEqual(s._intervals(0), [(31, 101)])
        self.assertFalse(action("Add behavior").menu().actions()[0].isEnabled())
        action("Add   B", 1).trigger()
        self.assertEqual(s._intervals(1), [(31, 101)])
        s.set_selection(None)
        self.assertEqual(s.edit_interval(35, 0), (31, 101))
        self.assertEqual(s.edit_interval(130, 0), (130, 130))
        action("Clear   A", 0).trigger()
        self.assertEqual(sum(w.frame_flags[0]), 0)
        w.btn_undo.click()
        s.set_selection((35, 100))
        with patch.object(m.QMessageBox, "question", return_value=m.QMessageBox.Cancel) as confirm:
            action("Clear all behaviors...").trigger()
            self.assertEqual(w.history.index(), 2)
            confirm.return_value = m.QMessageBox.Yes
            action("Clear all behaviors...").trigger()
        self.assertEqual(w.history.index(), 3)
        for i in range(2):
            self.assertEqual(s._intervals(i), [(31, 34), (101, 101)])
        QTest.keyClick(w, m.Qt.Key_Z, m.Qt.ControlModifier)
        self.assertEqual([sum(c) for c in w.frame_flags], [71, 71])
        QTest.keyClick(w, m.Qt.Key_Y, m.Qt.ControlModifier)
        self.assertEqual([sum(c) for c in w.frame_flags], [5, 5])

    def selection_record_action(self):
        menu = self.w._make_range_menu(0, -1)
        self.addCleanup(menu.deleteLater)
        return next((a for a in menu.actions() if a.text() == "Start recording"), None)

    def test_live_selection_exact_frames_and_normal_limit_after_stop(self):
        w = self.w
        w.slider.configure(w.total_frames, w.fps)
        w._refresh_slots()
        w.spin_limit.setValue(0)
        w.spin_limit_sec.setValue(1)
        self.assertIsNone(self.selection_record_action())
        w.slider.set_selection((45, 95))
        self.show(45, seek=True)
        self.selection_record_action().trigger()
        self.assertTrue(w.recording and w.check_record.isChecked())
        self.assertFalse(w.is_playing)
        self.assertIsNone(self.selection_record_action())
        self.assertEqual(w.slider.record_span, (45, 96))
        self.assertTrue(w.limit_controls.isHidden())
        self.key(True)
        w.btn_play.click()
        self.show(95)
        self.key(False)
        self.assertFalse(w.recording or w.is_playing or w.check_record.isChecked())
        self.assertEqual(w.slider._intervals(0), [(45, 95)])
        self.assertEqual(w.slot_ui[0]["title"].text(), "00:01.700")
        self.assertEqual(w.slider.selection, (45, 95))
        self.assertFalse(w.limit_controls.isHidden())
        self.assertEqual(w._limit_seconds(), 1)
        w.check_record.click()
        self.assertEqual(w.slider.record_span, (95, 125))
        self.export()

    def test_selection_overwrite_confirm_cancel_and_partial_playback(self):
        w = self.w
        w.slider.configure(w.total_frames, w.fps)
        w._refresh_slots()
        w.slider.set_selection((45, 95))
        w.frame_flags[0][:120] = bytes([1])*120
        w.record_mode.setCurrentIndex(1)
        prompts = []
        def respond(box):
            prompts.append(box.informativeText())
            choice = "Cancel" if len(prompts) == 1 else "Start recording"
            next(b for b in box.buttons() if b.text() == choice).click()
        with patch.object(m.QMessageBox, "exec_", respond):
            self.selection_record_action().trigger()
            self.assertFalse(w.recording or w.check_record.isChecked())
            self.assertIsNone(w._pending_seek)
            self.assertIsNone(w.slider.record_span)
            self.assertIn("45 - 95 inclusive", prompts[0])
            self.selection_record_action().trigger()
        self.assertEqual(w._pending_seek[2], 45)
        w._pending_seek = None
        self.show(45, seek=True)
        self.assertEqual(sum(w.frame_flags[0]), 120)
        w.btn_play.click()
        self.show(60)
        w.check_record.click()
        self.assertEqual(w.slider._intervals(0), [(0, 44), (61, 119)])
        w.btn_undo.click()
        self.assertEqual(sum(w.frame_flags[0]), 120)

    def test_selection_one_frame_zero_limit_and_seek_clamping(self):
        w = self.w
        w.slider.configure(w.total_frames, w.fps)
        w._refresh_slots()
        w.spin_limit.setValue(0)
        w.spin_limit_sec.setValue(0)
        w.slider.set_selection((3599, 3599))
        self.show(3599, seek=True)
        self.selection_record_action().trigger()
        self.assertTrue(w.recording)
        self.assertEqual(w.slider.record_span, (3599, 3600))
        self.assertNotIn("exceeds", w.slider.toolTip())
        self.key(True)
        self.key(False)
        self.assertEqual(w.slider._intervals(0), [(3599, 3599)])
        w.check_record.click()
        self.assertFalse(w.check_record.isEnabled())
        w.slider.set_selection((45, 95))
        self.selection_record_action().trigger()
        w.slider.set_selection(None)
        for target, expected in ((200, 95), (0, 45)):
            w.on_slider_value_changed(target)
            self.assertEqual(w._pending_seek[2], expected)
            w._pending_seek = None
            self.show(expected, seek=True)
            self.assertEqual(w.slider.record_span, (45, 96))
        w.check_record.click()

    def test_interval_selection_with_real_seek_and_csv(self):
        import numpy as np
        video = self.path.parent / "selection.avi"
        writer = m.cv2.VideoWriter(str(video), m.cv2.VideoWriter_fourcc(*"MJPG"), 30, (32, 32))
        self.assertTrue(writer.isOpened())
        for n in range(120):
            writer.write(np.full((32, 32, 3), n, dtype=np.uint8))
        writer.release()
        w = self.w
        w._open_video(str(video), m.video_info(str(video)))
        def wait_until(test):
            for _ in range(300):
                if test():
                    return
                QTest.qWait(10)
            self.fail("Timed out waiting for selected video range")
        try:
            wait_until(lambda: w._pending_seek is None)
            w._set_behaviors(["A", "B"])
            w.interval_mode.click()
            w.slider.set_selection((45, 95))
            self.selection_record_action().trigger()
            wait_until(lambda: w._pending_seek is None)
            self.assertEqual(w._current_position, 45)
            QTest.keyClick(w, m.Qt.Key_Left)
            self.assertIsNone(w._pending_seek)
            QTest.keyPress(w, m.Qt.Key_1)
            w.spin_speed.setValue(3)
            w.btn_play.click()
            wait_until(lambda: not w.is_playing)
            self.assertEqual(w._current_position, 95)
            self.assertTrue(w.recording and w.check_record.isChecked())
            QTest.keyClick(w, m.Qt.Key_Right)
            self.assertIsNone(w._pending_seek)
            QTest.keyRelease(w, m.Qt.Key_1)
            self.assertEqual(w.slider._intervals(0), [(45, 95)])
            self.export()
        finally:
            w.video_thread.stop()
            w.video_thread.wait()

    def test_hold_group_and_undo_limit(self):
        w = self.w
        w.frame_flags[0][14] = 1
        self.start()
        self.key(True)
        self.show(9)
        self.show(39)
        self.key(False)
        w.btn_play.click()
        self.assertEqual(w.history.count(), 1)
        w.btn_undo.click()
        self.assertEqual(w.slider._intervals(0), [(14, 14)])
        QTest.keyClick(w, m.Qt.Key_Z, m.Qt.ControlModifier | m.Qt.ShiftModifier)
        self.assertEqual(w.slider._intervals(0), [(0, 39)])
        w.check_erase.click()
        self.key(True)
        self.key(False)
        self.assertEqual(w.slider._intervals(0), [(0, 38)])
        w.btn_undo.click()
        self.assertEqual(w.slider._intervals(0), [(0, 39)])
        for n in range(23):
            w._edit_labels([1], n, n+1, 1)
        self.assertEqual(w.history.count(), 20)
        self.assertFalse(w.history.canRedo())
        for _ in range(20):
            w.btn_undo.click()
        self.assertEqual(sum(w.frame_flags[1]), 3)
        self.assertTrue(w.data_modified)
        self.assertFalse(w.btn_undo.isEnabled())
        w.check_record.click()
        w._set_behaviors(["New"])
        self.assertEqual(w.history.count(), 0)

    def test_record_window_starts_immediately_and_warns_only_past_end(self):
        w = self.w
        w.slider.configure(3600, 30)
        w._refresh_slots()
        w.slider.set_selection((100, 150))
        self.show(1800, seek=True)
        w.check_record.click()
        self.assertEqual(w.slider.record_span, (1800, 3600))
        self.assertEqual(w.record_limit_end_position, 3600)
        self.assertNotIn("exceeds", w.slider.toolTip())
        self.assertEqual(w.check_record.text(), "Stop recording")
        self.assertEqual(w.slider.selection, (100, 150))
        w.check_record.click()
        self.assertIn("Wheel to zoom", w.slider.toolTip())
        self.assertIsNone(w.slider.record_span)
        self.show(1801, seek=True)
        w.check_record.click()
        self.assertEqual(w.slider.record_span, (1801, 3601))
        self.assertIn("exceeds", w.slider.toolTip())
        self.assertIn("02:00.000", w.slider.toolTip())
        w.on_slider_value_changed(100)
        w._pending_seek = None
        self.show(100, seek=True)
        self.assertEqual(w.slider.record_span, (100, 1900))
        self.assertNotIn("exceeds", w.slider.toolTip())
        w.btn_play.click()
        w.check_record.click()
        self.assertFalse(w.recording)
        self.assertFalse(w.is_playing)
        self.assertIsNone(w.slider.record_span)

    def test_live_and_interval_step_bounds(self):
        w = self.w
        w.spin_limit.setValue(0)
        w.spin_limit_sec.setValue(1)
        for button in (w.live_mode, w.interval_mode):
            button.click()
            self.show(100, seek=True)
            w.check_record.click()
            QTest.keyClick(w, m.Qt.Key_Left)
            self.assertIsNone(w._pending_seek)
            for _ in range(35):
                QTest.keyClick(w, m.Qt.Key_Right)
            self.assertEqual(w._pending_seek[2], 129)
            w._pending_seek = None
            self.show(129, seek=True)
            QTest.keyClick(w, m.Qt.Key_Right)
            self.assertIsNone(w._pending_seek)
            self.assertTrue(w.recording and w.check_record.isChecked())
            self.assertEqual(w.slider.record_span, (100, 130))
            w.btn_previous.click()
            self.assertEqual(w._pending_seek[2], 128)
            w._pending_seek = None
            self.show(128, seek=True)
            w.btn_play.click()
            self.show(129)
            self.assertFalse(w.is_playing)
            self.assertEqual(w.recording, button is w.interval_mode)
            if w.recording:
                w.check_record.click()

    def test_interval_held_arrow_survives_label_release_with_video(self):
        import numpy as np
        video = self.path.parent / "step.avi"
        writer = m.cv2.VideoWriter(str(video), m.cv2.VideoWriter_fourcc(*"MJPG"), 30, (32, 32))
        self.assertTrue(writer.isOpened())
        for n in range(120):
            writer.write(np.full((32, 32, 3), n, dtype=np.uint8))
        writer.release()
        w = self.w
        w._open_video(str(video), m.video_info(str(video)))
        def wait_for(test):
            for _ in range(300):
                if test():
                    return
                QTest.qWait(10)
            self.fail("Video did not reach the requested frame")
        try:
            wait_for(lambda: w._pending_seek is None)
            w._set_behaviors(["Walking"])
            w.interval_mode.click()
            w.check_record.click()
            QTest.keyPress(w, m.Qt.Key_Right)
            wait_for(lambda: w._current_position >= 2)
            first = w._cursor_frame()
            QTest.keyPress(w, m.Qt.Key_1)
            wait_for(lambda: w._current_position >= first + 2)
            last = w._cursor_frame()
            QTest.keyRelease(w, m.Qt.Key_1)
            # No new arrow event from the OS after another key is released.
            wait_for(lambda: w._current_position >= last + 2)
            self.assertEqual(w.slider._intervals(0), [(first, last)])
            QTest.keyRelease(w, m.Qt.Key_Right)
            wait_for(lambda: w._pending_seek is None)
            stopped = w._current_position
            QTest.qWait(100)
            self.assertEqual(w._current_position, stopped)
            self.assertTrue(w.recording)
            QTest.keyPress(w, m.Qt.Key_1, m.Qt.ShiftModifier)
            QTest.keyPress(w, m.Qt.Key_Left)
            wait_for(lambda: w._current_position < last)
            end = w._cursor_frame()
            QTest.keyRelease(w, m.Qt.Key_1, m.Qt.ShiftModifier)
            wait_for(lambda: w._current_position < end)
            self.assertFalse(any(w.frame_flags[0][end:]))
            w.check_record.click()
            self.assertFalse(w._arrow_timer.isActive())
        finally:
            w._stop_arrow()
            w.video_thread.stop()
            w.video_thread.wait()

    def test_interval_release_without_intermediate_writes(self):
        w = self.w
        w.interval_mode.click()
        w.spin_limit.setValue(0)
        w.spin_limit_sec.setValue(1)
        self.show(90, seek=True)
        w.check_record.click()
        self.show(100, seek=True)
        self.key(True)
        self.assertFalse(w.live_mode.isEnabled())
        w.btn_play.click()
        self.show(119)
        self.assertTrue(w.recording and not w.is_playing)
        self.assertTrue(w.slots[0]["pressed"])
        self.assertEqual(w.slider.pending_intervals, {0: (100, 119, False)})
        self.assertFalse(any(w.frame_flags[0]))
        self.assertFalse(w.data_modified)
        for _ in range(24):
            QTest.keyClick(w, m.Qt.Key_Left)
        self.assertEqual(w._pending_seek[2], 95)
        self.key(False)
        self.assertEqual(w.slider._intervals(0), [(95, 100)])
        self.assertFalse(w.slider.pending_intervals)
        w._pending_seek = None
        self.show(95, seek=True)
        w.btn_undo.click()
        self.assertFalse(w.data_modified)
        w.btn_redo.click()
        w.live_mode.click()
        self.assertTrue(w.live_mode.isChecked())
        self.assertTrue(w.recording)
        self.assertEqual(w.slider.record_span, (90, 120))
        w.btn_play.click()
        self.show(119)
        self.assertFalse(w.recording)
        self.export()

    def test_interval_cancel_tap_erase_and_stop(self):
        w = self.w
        w.interval_mode.click()
        w.check_record.click()
        self.key(True)
        self.show(40, seek=True)
        QTest.keyClick(w, m.Qt.Key_Escape)
        self.key(False)
        self.assertFalse(w.data_modified)
        self.key(True)
        self.key(False)
        self.assertEqual(w.slider._intervals(0), [(40, 40)])
        w.check_erase.click()
        self.key(True)
        self.show(20, seek=True)
        self.key(False)
        self.assertFalse(any(w.frame_flags[0]))
        w.check_erase.click()
        self.key(True)
        self.show(10, seek=True)
        w.check_record.click()
        self.assertFalse(any(w.frame_flags[0]))
        self.assertFalse(w.slider.pending_intervals)

    def test_interval_overwrite_only_on_release_with_overlapping_keys(self):
        w = self.w
        w.interval_mode.click()
        w.frame_flags[0][0:100] = bytes([1])*100
        self.arm_overwrite()
        w.btn_play.click()
        self.show(19)
        self.key(True, 1)
        self.show(25)
        self.key(True)
        self.show(30)
        self.assertEqual(sum(w.frame_flags[0]), 100)
        self.assertFalse(any(w.frame_flags[1]))
        self.key(False, 1)
        self.show(35)
        self.key(False)
        w.btn_play.click()
        self.assertEqual(w.slider._intervals(0), [(0, 18), (25, 99)])
        self.assertEqual(w.slider._intervals(1), [(19, 30)])
        w.btn_undo.click()
        self.assertEqual(w.slider._intervals(0), [(0, 18), (31, 99)])
        w.btn_undo.click()
        self.assertFalse(w.data_modified)

    def test_resizable_panes_and_compact_keys(self):
        w = self.w
        w.resize(1440, 950)
        w.show()
        self.app.processEvents()
        w._set_behaviors([str(i) for i in range(10)])
        w.slots[0]["key"] = (m.Qt.Key_CapsLock, 0)
        w.slots[1]["key"] = (m.Qt.Key_Backspace, 0)
        w._refresh_slots()
        self.app.processEvents()
        self.assertEqual(w.slot_ui[0]["keylab"].text(), "Caps")
        self.assertEqual(w.slot_ui[1]["keylab"].text(), "Bksp")
        self.assertEqual(w.slot_ui[0]["keylab"].toolTip(), "CapsLock")
        side = w.panes.sizes()[1]
        row = w.slider.ROW_HEIGHT
        w.panes.moveSplitter(w.panes.sizes()[0]-80, 1)
        w.video_panes.moveSplitter(w.video_panes.sizes()[0]-60, 1)
        self.app.processEvents()
        self.assertGreater(w.panes.sizes()[1], side)
        self.assertGreater(w.slider.ROW_HEIGHT, row)
        self.assertEqual(w.slider._row(w.slider.TRACK_TOP+9*w.slider.ROW_HEIGHT+3), 9)
        w.hide()

    def test_sidebar_tabs_filter_long_list_and_preserve_selection(self):
        w = self.w
        folder = self.path.parent
        for i in range(120):
            (folder / f"session_{i:03d}.mp4").touch()
        (folder / "notes.txt").touch()
        w.resize(1200, 800)
        w.show()
        w._show_folder(str(folder))
        self.app.processEvents()
        tabs = w.navigation
        self.assertEqual([tabs.tabText(i) for i in range(tabs.count())],
                         ["Video files", "Behavior recording", "Bookmarks"])
        self.assertIs(tabs.currentWidget(), w.g_file)
        self.assertFalse(w.g_rec.isVisible())
        self.assertGreater(w.list_videos.height(), 0.7 * tabs.height())
        self.assertEqual(w.list_videos.count(), 120)
        self.assertGreater(w.list_videos.verticalScrollBar().maximum(), 0)
        w.video_search.setText("SESSION_11")
        self.assertEqual(w.video_count.text(), "10 / 120")
        self.assertEqual(w.list_videos.currentRow(), 110)
        w.list_videos.setCurrentRow(117)
        tabs.setCurrentWidget(w.recording_tab)
        self.assertTrue(w.g_beh.isVisible() and w.g_rec.isVisible() and w.g_data.isVisible())
        self.assertFalse(w.list_videos.isVisible())
        w.add_bookmark()
        tabs.setCurrentWidget(w.g_bm)
        self.app.processEvents()
        self.assertGreater(w.list_bookmarks.height(), 0.7 * tabs.height())
        self.assertEqual(w.list_bookmarks.count(), 1)
        tabs.setCurrentWidget(w.g_file)
        self.assertEqual(w.list_videos.currentRow(), 117)
        self.assertEqual(w.video_search.text(), "SESSION_11")
        w.video_search.setText("no such video")
        self.assertFalse(w.btn_load_video.isEnabled())
        self.assertIsNone(w.list_videos.currentItem())
        w.video_search.clear()
        self.assertTrue(w.btn_load_video.isEnabled())
        self.assertEqual(w.video_count.text(), "120 files")
        w.hide()

    def test_loaded_video_highlight_is_independent_of_selection(self):
        w = self.w
        folder = self.path.parent
        other = folder / "other"
        other.mkdir()
        for filename in ("A.mp4", "B.mp4"):
            (folder / filename).touch()
        (other / "B.mp4").touch()
        w.show()
        self.addCleanup(w.hide)
        w._show_folder(str(folder))
        videos = w.list_videos

        def highlighted():
            return [videos.item(i).text() for i in range(videos.count())
                    if videos.item(i).data(m.Qt.UserRole)]

        self.assertEqual(highlighted(), [])
        with patch.object(m, "VideoThread"), patch.object(m, "video_info", return_value=(30, 10, None)):
            videos.setCurrentRow(1)
            w.btn_load_video.click()
            w.navigation.setCurrentWidget(w.g_file)
            self.app.processEvents()
            QTest.mouseClick(videos.viewport(), m.Qt.LeftButton,
                             pos=videos.visualItemRect(videos.item(0)).center())
            w.video_search.setFocus()
            self.assertEqual(videos.currentItem().text(), "A.mp4")
            self.assertEqual(highlighted(), ["B.mp4"])
            with patch.object(w, "_guard_unsaved", return_value=False):
                w.btn_load_video.click()
            self.assertEqual(highlighted(), ["B.mp4"])
            with patch.object(m, "video_info", side_effect=ValueError), patch.object(m.QMessageBox, "warning"):
                w.btn_load_video.click()
            self.assertEqual(highlighted(), ["B.mp4"])
            w.video_search.setText("A.mp4")
            self.assertTrue(videos.item(1).isHidden())
            w.video_search.clear()
            self.assertEqual(highlighted(), ["B.mp4"])
            w._show_folder(str(other))
            self.assertEqual(highlighted(), [])
            w._show_folder(str(folder))
            self.assertEqual(highlighted(), ["B.mp4"])
            self.assertEqual(videos.currentRow(), 1)
            videos.setCurrentRow(0)
            w.btn_load_video.click()
            self.assertEqual(highlighted(), ["A.mp4"])

    def test_search_enter_loads_video_and_opens_recording_tab(self):
        import numpy as np
        folder = self.path.parent
        video = folder / "session_12.avi"
        writer = m.cv2.VideoWriter(str(video), m.cv2.VideoWriter_fourcc(*"MJPG"), 30, (32, 32))
        self.assertTrue(writer.isOpened())
        for i in range(15):
            writer.write(np.full((32, 32, 3), i, dtype=np.uint8))
        writer.release()
        (folder / "session_01.mp4").touch()
        w = m.MainWindow()
        self.addCleanup(w.deleteLater)
        w.show()
        try:
            w._show_folder(str(folder))
            w.video_search.setFocus()
            QTest.keyClicks(w.video_search, "12")
            QTest.keyClick(w.video_search, m.Qt.Key_Return)
            self.assertEqual(w.current_video_path, video.name)
            self.assertIs(w.navigation.currentWidget(), w.recording_tab)
            for _ in range(200):
                if w._pending_seek is None:
                    break
                QTest.qWait(10)
            self.assertIsNone(w._pending_seek)
            w._set_behaviors(["A", "B"])
            w.navigation.setCurrentWidget(w.g_bm)
            w.slider.set_selection((2, 8))
            w.start_recording(w.slider.selection)
            self.assertIs(w.navigation.currentWidget(), w.recording_tab)
            self.assertTrue(w.check_record.isVisible())
            w.check_record.click()
            w.navigation.setCurrentWidget(w.g_file)
            self.assertEqual(w.video_search.text(), "12")
            self.assertEqual(w.list_videos.currentItem().text(), video.name)
        finally:
            if w.video_thread:
                w.video_thread.stop()
                w.video_thread.wait()
            w.hide()

    def test_key_setup_follows_new_videos_but_labels_do_not(self):
        import numpy as np
        folder = self.path.parent
        settings_path = str(folder / "prefs.ini")
        paths = [folder / "A.avi", folder / "B.avi"]
        for video, count in zip(paths, [35, 13]):
            writer = m.cv2.VideoWriter(str(video), m.cv2.VideoWriter_fourcc(*"MJPG"), 30, (32, 32))
            self.assertTrue(writer.isOpened())
            for n in range(count):
                writer.write(np.full((32, 32, 3), n, dtype=np.uint8))
            writer.release()

        def window():
            w = m.MainWindow(m.QSettings(settings_path, m.QSettings.IniFormat))
            def cleanup():
                if w.video_thread:
                    w.video_thread.stop()
                    w.video_thread.wait()
                w.deleteLater()
            self.addCleanup(cleanup)
            return w

        def load(w, path):
            w._show_folder(str(folder), path.name)
            w.btn_load_video.click()
            self.assertEqual(w.current_video_path, path.name)
            for _ in range(200):
                if w._pending_seek is None:
                    return
                QTest.qWait(10)
            self.fail("Video failed to load")

        def configure(dialog):
            dialog.combos[0].setCurrentIndex(2)
            dialog.combos[1].setCurrentIndex(1)
            dialog.keys[:2] = [(m.Qt.Key_F, 33), (m.Qt.Key_D, 32)]
            dialog.apply_slots()
            return dialog.result()

        w = window()
        load(w, paths[0])
        w.edit_behaviors.setText("Walk, Groom")
        w.btn_set_behaviors.click()
        with patch.object(m.KeySlotsDialog, "exec_", configure):
            w.btn_slots.click()
        expected = w._key_setup()
        self.assertEqual(expected["keys"][:2], [[1, m.Qt.Key_F, 33], [0, m.Qt.Key_D, 32]])
        persistent = dict(names=expected["names"], keys=[row[:] for row in expected["keys"]])
        persistent["keys"][:2] = [[0, m.Qt.Key_F, 33], [1, m.Qt.Key_D, 32]]
        w.slot_ui[0]["switch"].click()
        self.assertEqual(sum(w.frame_flags[1]), 1)
        with patch.object(w, "_choose_csv_output", return_value=(str(self.path), False)):
            self.assertTrue(w.export_labels())
        original = self.path.read_bytes()
        for path, count in [(paths[1], 13), (paths[0], 35)]:
            load(w, path)
            self.assertEqual(w._key_setup(), expected)
            self.assertEqual(w.frame_flags, [bytearray(count), bytearray(count)])
            self.assertFalse(w.data_modified or w.history.count())
            self.assertIsNone(w.csv_path)
            w.navigation.setCurrentWidget(w.g_bm)
            w.navigation.setCurrentWidget(w.recording_tab)
            self.assertEqual(w._key_setup(), expected)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertTrue(w.close())
        resumed = window()
        self.assertTrue(resumed.restore_last_session())
        self.assertEqual(resumed._key_setup(), persistent)
        self.assertTrue(resumed.close())
        paths[0].unlink()
        fresh = window()
        self.assertFalse(fresh.restore_last_session())
        load(fresh, paths[1])
        self.assertEqual(fresh._key_setup(), persistent)

    def test_apply_stores_only_shortcuts_and_cancel_does_not_replace_them(self):
        w = self.w
        settings = m.QSettings(str(self.path.parent / "keys.ini"), m.QSettings.IniFormat)
        w.settings = settings
        def configure(d):
            d.keys[0] = (m.Qt.Key_F, 33)
            d.keys[9] = (m.Qt.Key_Z, 44)
            d.combos[0].setCurrentIndex(2)
            d.combos[1].setCurrentIndex(1)
            d.apply_slots()
            return d.result()
        with patch.object(m.KeySlotsDialog, "exec_", configure):
            w.configure_slots()
        self.assertEqual(settings.allKeys(), ["slot_shortcuts"])
        keys = json.loads(settings.value("slot_shortcuts"))
        self.assertEqual(keys[0], [m.Qt.Key_F, 33])
        self.assertEqual(keys[9], [m.Qt.Key_Z, 44])
        def cancel(d):
            d.reset_keys()
            self.assertEqual(d.combos[0].currentText(), "B")
            self.assertEqual(d.buttons[0].text(), "1")
            d.reject()
            return d.result()
        with patch.object(m.KeySlotsDialog, "exec_", cancel):
            w.configure_slots()
        self.assertEqual(w.slots[0]["key"], (m.Qt.Key_F, 33))
        fresh = m.MainWindow(settings)
        self.addCleanup(fresh.deleteLater)
        fresh._set_behaviors(["A", "B"] + [str(i) for i in range(8)])
        self.assertEqual(fresh.slots[0]["behavior"], 0)
        self.assertEqual(fresh.slots[0]["key"], (m.Qt.Key_F, 33))
        self.assertEqual(fresh.slots[9]["key"], (m.Qt.Key_Z, 44))

    def test_shortcuts_follow_slots_when_csv_order_or_names_change(self):
        w = self.w
        def configure(d):
            d.keys[0] = (m.Qt.Key_F, 33)
            d.apply_slots()
            return d.result()
        with patch.object(m.KeySlotsDialog, "exec_", configure):
            w.configure_slots()
        for names in (["B", "A", "C"], ["Running", "Walking"], ["A", "B"]):
            self.path.write_text("Frame," + ",".join(names) + "\n0,0,1\n1,1,0\n", encoding="utf-8")
            w._import_csv(str(self.path))
            self.assertEqual(w.behaviors, names)
            self.assertEqual(w.slots[0]["behavior"], 0)
            self.assertEqual(w.slots[0]["key"], (m.Qt.Key_F, 33))
            self.assertEqual(w.slots[1]["behavior"], 1)
            self.assertEqual(w.frame_flags[1][:2], b"\x01\x00")

    def test_legacy_keys_keep_slot_numbers_without_pinning_behaviors(self):
        settings = m.QSettings(str(self.path.parent / "old.ini"), m.QSettings.IniFormat)
        old = self.w._key_setup()
        old["keys"][0] = [1, m.Qt.Key_F, 33]
        old["keys"][1] = [0, m.Qt.Key_3, 4]
        old["saved"] = [0, 1]
        settings.setValue("default_key_slots", json.dumps(old))
        fresh = m.MainWindow(settings)
        self.addCleanup(fresh.deleteLater)
        self.assertEqual(fresh.behavior_names, [])
        fresh._set_behaviors(["A", "B", "C"])
        self.assertEqual(fresh.slots[0]["behavior"], 0)
        self.assertEqual(fresh.slots[0]["key"], (m.Qt.Key_F, 33))
        self.assertEqual(fresh.slots[1]["behavior"], 1)
        self.assertEqual(fresh.slots[1]["key"], (m.Qt.Key_3, 4))
        self.assertEqual(len(set(k for k, _ in fresh.shortcuts)), 10)
        fresh.slots[0]["key"] = (m.Qt.Key_D, 32)
        def accept(d):
            d.apply_slots()
            return d.result()
        with patch.object(m.KeySlotsDialog, "exec_", accept):
            fresh.configure_slots()
        reopened = m.MainWindow(settings)
        self.addCleanup(reopened.deleteLater)
        self.assertEqual(reopened.slots[0]["key"], (m.Qt.Key_D, 32))

    def test_invalid_shortcuts_and_duplicates_are_rejected(self):
        d = m.KeySlotsDialog(self.w)
        self.addCleanup(d.deleteLater)
        d.keys[9] = d.keys[0]
        d.apply_slots()
        self.assertNotEqual(d.result(), m.QDialog.Accepted)
        self.assertIn("1 and 10", d.message.text())
        settings = m.QSettings(str(self.path.parent / "bad.ini"), m.QSettings.IniFormat)
        for invalid in ["{bad", "[]", json.dumps(d.keys), json.dumps([[m.Qt.Key_Shift, 0]] + d.keys[1:])]:
            settings.setValue("slot_shortcuts", invalid)
            w = m.MainWindow(settings)
            self.addCleanup(w.deleteLater)
            self.assertEqual(w.slots[0]["key"], (m.Qt.Key_1, 0))

    def test_legacy_default_migration_ignores_old_temporary_keys(self):
        settings = m.QSettings(str(self.path.parent / "old.ini"), m.QSettings.IniFormat)
        old = self.w._key_setup()
        settings.setValue("default_key_slots", json.dumps(old))
        old["keys"][0] = [0, m.Qt.Key_Z, 44]
        settings.setValue("behavior_setup", json.dumps(old))
        fresh = m.MainWindow(settings)
        self.addCleanup(fresh.deleteLater)
        fresh._set_behaviors(fresh.behavior_names)
        self.assertEqual(fresh.slots[0]["key"], (m.Qt.Key_A, 0))
        self.assertEqual(fresh.slots[1]["key"], (m.Qt.Key_B, 0))

    def test_invalid_saved_setup_falls_back_to_factory_keys(self):
        settings = m.QSettings(str(self.path.parent / "broken.ini"), m.QSettings.IniFormat)
        settings.setValue("behavior_setup", "{bad")
        settings.setValue("default_key_slots", json.dumps({"names":["A"], "keys":[[2, 1, 0]]*10}))
        w = m.MainWindow(settings)
        self.addCleanup(w.deleteLater)
        self.assertIsNone(w.working_setup)
        self.assertEqual(w.slots[0]["key"], (m.Qt.Key_1, 0))

    def test_resume_saved_work_or_start_blank(self):
        import numpy as np
        folder = self.path.parent
        video = folder / "resume.avi"
        writer = m.cv2.VideoWriter(str(video), m.cv2.VideoWriter_fourcc(*"MJPG"), 30, (32, 32))
        self.assertTrue(writer.isOpened())
        for n in range(60):
            writer.write(np.full((32, 32, 3), n, dtype=np.uint8))
        writer.release()
        settings = m.QSettings(str(folder / "test.ini"), m.QSettings.IniFormat)
        w = self.w
        w.settings = settings
        w.video_thread.video_path = str(video)
        w.total_frames = 60
        w.slider.configure(60, 30)
        w._set_behaviors(["First", "Second"])
        w.slots[1]["key"] = (m.Qt.Key_CapsLock, 58)
        w.spin_limit.setValue(5)
        self.show(23, seek=True)
        w.add_bookmark()
        w.slider.set_selection((4, 46))
        w._edit_labels([1], 12, 30, 1)
        self.export()
        w._save_session()
        # Simulate a session written before seconds were supported.
        state = json.loads(settings.value("last_session"))
        state.pop("limit_sec")
        state["keys"][0] = [0, m.Qt.Key_Exclam, 2]
        raw = json.dumps(state)
        settings.setValue("last_session", raw)
        restored = m.MainWindow(settings)
        self.addCleanup(restored.deleteLater)
        try:
            self.assertTrue(restored.restore_last_session())
            self.assertTrue(restored.list_videos.currentItem().data(m.Qt.UserRole))
            self.assertIs(restored.navigation.currentWidget(), restored.recording_tab)
            for _ in range(300):
                if restored._pending_seek is None:
                    break
                QTest.qWait(10)
            self.assertIsNone(restored._pending_seek)
            self.assertEqual(restored._current_position, 23)
            self.assertEqual(restored.frame_flags, w.frame_flags)
            # Neither legacy session shortcuts nor shifted symbols override defaults.
            self.assertEqual(restored.slots[1]["key"], (m.Qt.Key_2, 0))
            self.assertEqual(restored.slots[0]["key"], (m.Qt.Key_1, 0))
            self.assertEqual(restored.slots[0]["behavior"], 0)
            self.assertEqual(restored.slider.selection, (4, 46))
            self.assertEqual(restored.spin_limit.value(), 5)
            self.assertEqual(restored.spin_limit_sec.value(), 0)
            self.assertEqual(restored.list_bookmarks.count(), 1)
            self.assertFalse(restored.recording or restored.is_playing or restored.data_modified)
        finally:
            if restored.video_thread:
                restored.video_thread.stop()
                restored.video_thread.wait()
        empty = m.MainWindow(settings)
        self.addCleanup(empty.deleteLater)
        def blank(value):
            settings.setValue("last_session", value)
            self.assertFalse(empty.restore_last_session())
            self.assertFalse(empty.video_loaded)
            self.assertIsNone(empty.video_thread)
            self.assertEqual(empty.frame_flags, [])
        blank("{invalid")
        blank(json.dumps(dict(json.loads(raw), keys=[])))
        source = self.path.read_bytes()
        self.path.write_bytes(source.replace(b"12,0,1", b"12,0,x"))
        blank(raw)
        self.path.write_bytes(source[:50])
        blank(raw)
        self.path.unlink()
        blank(raw)
        self.path.write_bytes(source)
        video.write_bytes(b"damaged file")
        blank(raw)
        video.unlink()
        blank(raw)

    def test_recovery_after_abrupt_exit(self):
        """A separate editor exits while a behavior key is still held."""
        import numpy as np
        import subprocess
        import sys
        folder = self.path.parent
        video = folder / "test.avi"
        writer = m.cv2.VideoWriter(str(video), m.cv2.VideoWriter_fourcc(*"MJPG"), 30, (32, 32))
        self.assertTrue(writer.isOpened())
        for n in range(60):
            writer.write(np.full((32, 32, 3), n, dtype=np.uint8))
        writer.release()
        original = b"Frame,A,B\n" + b"".join(f"{n},0,{int(n==11)}\n".encode() for n in range(60))
        self.path.write_bytes(original)
        code = """
import os, sys, time
import MBTI as m
from PyQt5.QtTest import QTest
folder = m.Path(sys.argv[1])
app = m.QApplication([])
w = m.MainWindow(recovery_dir=folder)
w._show_folder(str(folder), "test.avi")
w.load_selected_video()
for _ in range(300):
    if w._pending_seek is None:
        break
    QTest.qWait(10)
assert w._pending_seek is None
w._import_csv(str(folder / "out.csv"))
def temporary_assignment():
    dialog = app.activeModalWidget()
    dialog.capture(0)
    QTest.keyClick(dialog, m.Qt.Key_A)
    dialog.apply_slots()
m.QTimer.singleShot(0, temporary_assignment)
w.configure_slots()
assert w.slots[0]["key"][0] == m.Qt.Key_A
w.spin_limit.setValue(0)
w.spin_limit_sec.setValue(1)
w._display_frame(m.QImage(8, 8, m.QImage.Format_RGB32), 8, seeked=True)
w.check_record.click()
QTest.keyPress(w, m.Qt.Key_A)
w._current_position = 26
w._apply_held_keys()
assert w.slots[0]["pressed"] and w._autosave_timer.isActive()
assert w._autosave_timer.interval() == 60_000
# Accelerate this subprocess only after checking the production interval.
w._autosave_timer.setInterval(100)
for _ in range(400):
    QTest.qWait(10)
    if w._draft and w._writer is None and w._draft.path.is_file():
        os._exit(0)
os._exit(2)
"""
        subprocess.run([sys.executable, "-B", "-c", code, str(folder)], check=True, timeout=20,
                       cwd=Path(__file__).parent)
        self.assertEqual(self.path.read_bytes(), original)
        draft, = folder.glob("*.mbti")
        w = m.MainWindow(recovery_dir=folder)
        self.addCleanup(w.deleteLater)
        with patch.object(w, "_ask_recovery", return_value="later") as ask:
            self.assertFalse(w.restore_last_session())
            ask.assert_called_once()
        self.assertTrue(draft.exists())
        self.assertFalse(w.video_loaded)
        try:
            # The copy must be independent of the CSV, even if it is moved or changed.
            self.path.write_bytes(b"externally changed")
            with patch.object(w, "_ask_recovery", return_value="recover"):
                self.assertTrue(w.restore_last_session())
            for _ in range(300):
                if w._pending_seek is None:
                    break
                QTest.qWait(10)
            self.assertEqual(w._current_position, 26)
            self.assertEqual(w._limit_seconds(), 1)
            self.assertEqual(w.slots[0]["key"][0], m.Qt.Key_1)
            self.assertEqual(w.slider._intervals(0), [(8, 26)])
            self.assertEqual(w.slider._intervals(1), [(11, 11)])
            self.assertTrue(w.data_modified)
            self.assertFalse(w.recording or w.is_playing)
            self.assertFalse(any(s["pressed"] for s in w.slots))
            w._edit_labels([0], 0, 2, 1)
            w.btn_undo.click()
            self.assertTrue(w.data_modified)
            self.assertTrue(draft.exists())
            with patch.object(w, "_choose_csv_output", return_value=(None, False)):
                self.assertFalse(w.export_labels())
            self.assertTrue(draft.exists())
            output = folder / "restored.csv"
            with patch.object(w, "_choose_csv_output", return_value=(str(output), False)):
                self.assertTrue(w.export_labels())
            self.assertEqual(self.path.read_bytes(), b"externally changed")
            self.assertEqual(m.read_csv_labels(str(output), 60, None)[1], w.frame_flags)
            self.assertFalse(draft.exists())
        finally:
            w._clear_draft()
            if w.video_thread:
                w.video_thread.stop()
                w.video_thread.wait()

    def test_autosave_undo_discard_and_failed_write(self):
        folder = self.path.parent
        w = self.w
        w.recovery_dir = folder
        w.video_thread.video_path = str(self.path)
        self.path.write_bytes(b"sample")
        self.addCleanup(w._clear_draft)
        def save():
            w._autosave_timer.stop()
            w._autosave()
            for _ in range(200):
                if not w._writer:
                    return
                QTest.qWait(10)
            self.fail("Writer did not finish")
        w._edit_labels([0], 0, 3, 1)
        self.assertTrue(w._autosave_timer.isActive())
        self.assertEqual(w._autosave_timer.interval(), 60_000)
        self.assertFalse(w._autosave_timer.isSingleShot())
        QTest.qWait(30)
        remaining = w._autosave_timer.remainingTime()
        w._edit_labels([0], 0, 4, 1)
        w.btn_undo.click()
        self.assertLessEqual(w._autosave_timer.remainingTime(), remaining)
        save()
        draft = w._draft
        self.assertTrue(draft.path.is_file())
        w._autosave()
        self.assertIsNone(w._writer)
        self.assertEqual(list(m.recovery.Draft.available(folder)), [])
        initial = draft.path.read_bytes()
        w._edit_labels([1], 2, 5, 1)
        with patch.object(m.recovery.QSaveFile, "commit", return_value=False):
            save()
        self.assertEqual(draft.path.read_bytes(), initial)
        self.assertIn("failed", w.g_data.title())
        self.assertTrue(w._autosave_timer.isActive())
        self.assertEqual(w._autosave_timer.interval(), 60_000)
        save()
        self.assertEqual(draft.labels(w.behaviors, w.total_frames), w.frame_flags)
        w.btn_undo.click()
        w.btn_undo.click()
        self.assertFalse(draft.path.exists())
        w.btn_redo.click()
        save()
        draft = w._draft
        draft.lock.unlock()
        w._draft = None
        other = m.MainWindow(recovery_dir=folder)
        self.addCleanup(other.deleteLater)
        with patch.object(other, "_ask_recovery", return_value="discard"):
            self.assertFalse(other.restore_last_session())
        self.assertFalse(draft.path.exists())
        self.assertEqual(self.path.read_bytes(), b"sample")
