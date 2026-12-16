"""Native preset settings tab acceptance; no game or installed-user state."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QListWidget, QPushButton

from src.gui import farm_seed_tab
from src.gui.farm_seed_panel import FarmSeedPanel, _RowGrip
from src.tasks.farm.category_plan import QUANTITY_LABELS, CategoryPreset, CategoryStore
from src.tasks.farm.local_seed_presets import LOCAL_SCOPE, local_category_store
from src.tasks.farm.seed_categories import DEFAULT_PRIORITY


class PresetTabTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        assert cls.app.platformName() == "offscreen"

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "farm_seed_presets.json"
        self.local = local_category_store(self.path)
        self.wheat = QUANTITY_LABELS["wheat"]
        self.corn = QUANTITY_LABELS["corn"]
        self.first = CategoryPreset("first", (self.wheat,), ((self.wheat, 100),), DEFAULT_PRIORITY)
        self.second = CategoryPreset("second", (self.wheat,), ((self.wheat, 55),), DEFAULT_PRIORITY)
        self.local.save_slot(LOCAL_SCOPE, 1, self.first, expected=None)
        self.local.save_slot(LOCAL_SCOPE, 2, self.second, expected=None)

    def tab(self, loader=None, updater=None):
        with (
            patch.object(farm_seed_tab, "USER_DATA", self.path.parent),
            patch.object(farm_seed_tab, "load_overrides", loader or (lambda: {"account_registry": {}, "accounts": {}})),
            patch.object(farm_seed_tab, "update_overrides", updater or Mock(side_effect=AssertionError("account writes"))),
        ):
            tab = farm_seed_tab.FarmSeedTab()
        tab.resize(740, 540)
        tab.show()
        self.app.processEvents()
        self.addCleanup(tab.close)
        return tab, tab.panel

    def edit_amount(self, panel, key, text, press_return=False):
        field = panel.amount_fields[key]
        field.setFocus()
        self.app.processEvents()
        edit = field.lineEdit()
        edit.selectAll()

        def send(code, string=""):
            for event in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                QApplication.sendEvent(edit, QKeyEvent(event, code, Qt.KeyboardModifier.NoModifier, string))

        send(Qt.Key.Key_Backspace)
        for ch in text:
            send(ord(ch), ch)
        if press_return:
            send(Qt.Key.Key_Return, "\r")
        self.app.processEvents()
        return field

    def test_real_tab_five_slots_at_first_launch_and_persist_new_fifth_preset(self):
        _, panel = self.tab()
        self.assertEqual(panel.account.currentData(), LOCAL_SCOPE)
        self.assertEqual(panel.slot.count(), 5)
        self.assertEqual(panel.amount_fields["wheat"].value(), 100)
        panel.slot.setCurrentIndex(4)
        with patch.object(QInputDialog, "getText", return_value=("fifth", True)):
            panel.rename.click()
        self.assertIsNone(self.local.load(LOCAL_SCOPE).presets[4])
        panel.save_button.click()
        saved = self.local.load(LOCAL_SCOPE).presets[4]
        self.assertEqual(saved.name, "fifth")
        # A fresh real tab uses the same local profile and recovers prior slots.
        _, reopened = self.tab()
        reopened.slot.setCurrentIndex(4)
        self.assertIn("fifth", reopened.slot.currentText())
        reopened.slot.setCurrentIndex(1)
        self.assertEqual(reopened.amount_fields["wheat"].value(), 55)

    def test_drag_main_crop_handle_then_save_and_reopen_preserves_order(self):
        _, panel = self.tab()
        rows = panel.rows

        def order(editor):
            return tuple(editor.item(i).data(Qt.ItemDataRole.UserRole) for i in range(editor.count()))

        before = order(rows)
        rows.scrollToTop()
        self.app.processEvents()
        first = rows.itemWidget(rows.item(0)).findChild(_RowGrip)
        target = rows.visualItemRect(rows.item(2)).center()
        self.assertTrue(rows.viewport().rect().contains(target))
        release_at = first.mapFrom(rows.viewport(), target)
        QTest.mousePress(first, Qt.MouseButton.LeftButton, pos=first.rect().center())
        QTest.mouseMove(first, release_at, delay=40)
        QTest.mouseRelease(first, Qt.MouseButton.LeftButton, pos=release_at)
        self.app.processEvents()
        expected = (*before[1:3], before[0], *before[3:])
        self.assertEqual(order(rows), expected)
        self.assertNotEqual(self.local.load(LOCAL_SCOPE).presets[0].row_order, expected)
        QTest.mouseClick(panel.save_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.local.load(LOCAL_SCOPE).presets[0].row_order, expected)
        _, reopened = self.tab()
        self.assertEqual(order(reopened.rows), expected)

    def test_click_rename_saved_slot_changes_only_its_name(self):
        _, panel = self.tab()
        with patch.object(QInputDialog, "getText", return_value=("winter", True)):
            panel.rename.click()
        contents = self.local.load(LOCAL_SCOPE).presets
        self.assertEqual(contents[0], replace(self.first, name="winter"))
        self.assertEqual(contents[1], self.second)

    def test_invalid_empty_edit_and_unsaved_zero_never_switch_or_autosave(self):
        _, panel = self.tab()
        before = self.path.read_bytes()
        self.edit_amount(panel, "wheat", "", press_return=True)
        panel.slot.setCurrentIndex(1)
        panel.save_button.click()
        self.assertEqual(panel.slot.currentIndex(), 0)
        self.assertEqual(self.path.read_bytes(), before)
        self.edit_amount(panel, "corn", "20", press_return=True)
        self.edit_amount(panel, "wheat", "0", press_return=True)
        self.assertEqual(self.path.read_bytes(), before)
        panel.slot.setCurrentIndex(1)
        self.assertEqual(panel.slot.currentIndex(), 0)
        panel.save_button.click()
        saved = self.local.load(LOCAL_SCOPE).presets[0]
        self.assertEqual(saved.kinds, (self.corn,))
        self.assertEqual(dict(saved.amounts), {self.corn: 20})

    def test_max_preserves_numeric_target_and_returns_to_zero_after_reopening(self):
        _, panel = self.tab()
        self.assertEqual(panel.amount_fields["corn"].value(), 0)
        panel.max_fields["wheat"].click()
        panel.max_fields["corn"].click()
        panel.save_button.click()
        saved = self.local.load(LOCAL_SCOPE).presets[0]
        self.assertEqual(set(saved.max_crops), {self.wheat, self.corn})
        self.assertEqual(dict(saved.amounts), {self.wheat: 100})
        _, reopened = self.tab()
        reopened.max_fields["wheat"].click()
        reopened.max_fields["corn"].click()
        self.assertEqual(reopened.amount_fields["wheat"].value(), 100)
        self.assertEqual(reopened.amount_fields["corn"].value(), 0)
        reopened.save_button.click()
        self.assertEqual(self.local.load(LOCAL_SCOPE).presets[0].kinds, (self.wheat,))

    def test_legacy_missing_target_is_distinct_from_explicit_zero(self):
        legacy = replace(self.first, row_order=())
        self.local.save_slot(LOCAL_SCOPE, 1, legacy, expected=self.first)
        _, panel = self.tab()
        self.assertEqual(panel.amount_fields["corn"].value(), -1)
        self.assertEqual(panel.amount_fields["corn"].specialValueText(), "补位")
        self.edit_amount(panel, "corn", "0", press_return=True)
        panel.save_button.click()
        self.assertNotIn(self.corn, self.local.load(LOCAL_SCOPE).presets[0].fallback_only)
        _, reopened = self.tab()
        self.assertEqual(reopened.amount_fields["corn"].value(), 0)

    def test_old_editor_cannot_overwrite_a_newer_saved_version(self):
        _, panel = self.tab()
        panel.amount_fields["wheat"].setValue(68)
        changed = replace(self.first, name="newer")
        self.local.save_slot(LOCAL_SCOPE, 1, changed, expected=self.first)
        panel.save_button.click()
        self.assertEqual(self.local.load(LOCAL_SCOPE).presets[0], changed)
        self.assertEqual(panel.amount_fields["wheat"].value(), 68)
        self.assertTrue(panel._has_unsaved_preset())

    def test_account_errors_do_not_fall_back_to_local_or_destroy_draft(self):
        before = self.path.read_bytes()
        loader = Mock(side_effect=ValueError("synthetic broken account"))
        _, invalid = self.tab(loader)
        self.assertFalse(invalid.save_button.isEnabled())
        self.assertIn("未切换到本机预设", invalid.result.text())
        self.assertNotIn("synthetic broken account", invalid.result.text())
        self.assertEqual(self.path.read_bytes(), before)

        data = {"account_registry": {"one": {"username": "Fixture 1"}, "two": {"username": "Fixture 2"}}, "accounts": {}}

        def update(change):
            data.update(change(deepcopy(data)))

        store = CategoryStore(lambda: deepcopy(data), update)
        store.save_slot("one", 1, self.first, expected=None)
        panel = FarmSeedPanel(store)
        self.addCleanup(panel.close)
        panel.account.setCurrentIndex(panel.account.findData("one"))
        panel.amount_fields["wheat"].setValue(42)
        del data["account_registry"]["one"]
        panel.reload_accounts()
        self.assertTrue(panel._editor_orphaned)
        self.assertFalse(panel.save_button.isEnabled())
        self.assertEqual(panel.amount_fields["wheat"].value(), 42)
        self.assertEqual(store.load("two").presets, (None,) * 5)
        self.assertEqual(self.path.read_bytes(), before)

    def test_existing_priority_dialog_can_persist_explicit_opt_out(self):
        _, panel = self.tab()

        def apply(dialog):
            order = dialog.findChild(QListWidget, "priorityRows")
            for i in range(order.count()):
                order.item(i).setCheckState(Qt.CheckState.Unchecked)
            apply_button = next(b for b in dialog.findChildren(QPushButton) if b.text() == "保存补位顺序")
            self.assertTrue(apply_button.isEnabled())
            apply_button.click()
            return QDialog.DialogCode.Accepted

        with patch.object(QDialog, "exec", apply):
            panel.edit_priority()
        self.assertEqual(self.local.load_priority(LOCAL_SCOPE), ())

    def test_only_active_settings_actions_exist_at_narrow_width(self):
        tab, panel = self.tab()
        tab.resize(460, 500)
        self.app.processEvents()
        buttons = {b.text() for b in panel.findChildren(QPushButton)}
        self.assertEqual(buttons, {"重命名", "高级", "保存预设"})
        self.assertFalse(hasattr(panel, "start_button"))
        self.assertFalse(hasattr(panel, "scan_button"))
