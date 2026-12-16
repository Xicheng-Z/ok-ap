"""Standalone Qt test, using the official account store on synthetic local files."""

import importlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QListWidget, QMessageBox, QPushButton, QVBoxLayout, QWidget


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    def module(name, **namespace):
        entry = ModuleType(name)
        entry.__dict__.update(namespace)
        sys.modules[name] = entry
        return entry

    class CustomTab(QWidget):
        def __init__(self):
            super().__init__()
            self.layout_ = QVBoxLayout(self)

        def add_widget(self, widget, stretch=0):
            self.layout_.addWidget(widget, stretch)

    for name in ("ok", "ok.ui", "ok.ui.qt", "ok.ui.qt.widget", "ok.util"):
        module(name, __path__=[])
    module("ok.ui.qt.widget.CustomTab", CustomTab=CustomTab)
    file_tools = module(
        "ok.util.file", ensure_dir_for_file=lambda path: Path(path).parent.mkdir(parents=True, exist_ok=True)
    )
    app = QApplication.instance() or QApplication([])

    class AccountScope(unittest.TestCase):
        def setUp(self):
            temporary = TemporaryDirectory()
            self.addCleanup(temporary.cleanup)
            self.root = Path(temporary.name)
            self.account_file = self.root / "account-overrides.json"
            self.local_file = self.root / "farm_seed_presets.json"
            file_tools.get_relative_path = lambda *parts: str(self.root.joinpath(*parts))
            module("src.core.user_data", USER_DATA=self.root, ACCOUNT_OVERRIDES_FILE=self.account_file)
            sys.modules.pop("src.tasks.account.account_scope_store", None)
            sys.modules.pop("src.gui.farm_seed_tab", None)
            self.store = importlib.import_module("src.tasks.account.account_scope_store")
            self.Tab = importlib.import_module("src.gui.farm_seed_tab").FarmSeedTab

        def panel(self):
            self.tab = self.Tab()
            self.addCleanup(self.tab.close)
            self.tab.show()
            app.processEvents()
            return self.tab.panel

        def refresh(self):
            self.tab.hide()
            app.processEvents()
            self.tab.show()
            app.processEvents()

        def select_account(self):
            ids = list(self.store.load_overrides()["account_registry"])
            self.assertEqual(len(ids), 1)
            return ids[0]

        def stable_files(self):
            return tuple(f.read_bytes() if f.is_file() else None for f in (self.local_file, self.account_file))

        def click_save(self, panel):
            QTest.mouseClick(panel.save_button, Qt.MouseButton.LeftButton)
            app.processEvents()

        def test_clean_tab_switches_both_directions_without_writing_either_store(self):
            panel = self.panel()
            panel.amount_fields["corn"].setValue(17)
            self.click_save(panel)
            local = self.local_file.read_bytes()
            self.store.sync_account_list_text("ExampleAccount")
            current = self.select_account()
            before = self.stable_files()
            self.refresh()
            self.assertEqual(panel.account.currentData(), current)
            self.assertEqual(panel.slot.count(), 5)
            self.assertEqual(panel.amount_fields["corn"].value(), 100)
            self.assertEqual(self.stable_files(), before)
            self.store.sync_account_list_text("")
            before = self.stable_files()
            self.refresh()
            self.assertEqual(panel.account.currentData(), "local-seed-presets")
            self.assertEqual(panel.amount_fields["corn"].value(), 17)
            self.assertEqual(self.local_file.read_bytes(), local)
            self.assertEqual(self.stable_files(), before)

        def test_clean_tab_does_not_drop_official_account_history_when_the_list_is_cleared(self):
            self.store.sync_account_list_text("RetainedExample")
            current = self.select_account()
            panel = self.panel()
            panel.amount_fields["corn"].setValue(42)
            self.click_save(panel)
            self.store.sync_account_list_text("")
            before = self.stable_files()
            self.assertEqual(self.select_account(), current)
            self.refresh()
            self.assertEqual(panel.account.currentData(), current)
            self.assertEqual(panel.amount_fields["corn"].value(), 42)
            self.assertEqual(self.stable_files(), before)

        def test_dirty_local_stays_local_for_explicit_save_after_old_scope_returns(self):
            panel = self.panel()
            panel.amount_fields["corn"].setValue(21)
            self.store.sync_account_list_text("FixtureOne")
            before = self.stable_files()
            self.refresh()
            self.assertEqual(panel.account.currentData(), "local-seed-presets")
            self.assertEqual(panel.amount_fields["corn"].value(), 21)
            self.assertFalse(panel.save_button.isEnabled())
            self.assertIn("草稿仍保留", panel.result.text())
            panel.save_preset()
            self.assertEqual(self.stable_files(), before)
            self.store.sync_account_list_text("")
            self.refresh()
            self.assertTrue(panel.save_button.isEnabled())
            self.assertEqual(panel.amount_fields["corn"].value(), 21)
            self.click_save(panel)
            self.assertTrue(self.local_file.is_file())

        def test_unfinished_amount_remains_a_draft_until_explicitly_discarded(self):
            panel = self.panel()
            editor = panel.amount_fields["corn"].lineEdit()
            editor.setFocus()
            editor.selectAll()
            QTest.keyClick(editor, Qt.Key.Key_Backspace)
            QTest.keyClick(editor, Qt.Key.Key_Return)
            self.assertEqual(editor.text(), "")
            self.store.sync_account_list_text("FixtureTwo")
            before = self.stable_files()
            self.refresh()
            self.assertEqual(panel.amount_fields["corn"].unfinished, "")
            self.assertFalse(panel.save_button.isEnabled())
            panel.advanced.menu().aboutToShow.emit()
            self.assertTrue(panel.discard_action.isVisible())
            panel.discard_action.trigger()
            self.assertEqual(panel.account.currentData(), self.select_account())
            self.assertIsNone(panel.amount_fields["corn"].unfinished)
            self.assertEqual(self.stable_files(), before)

        def test_removed_account_with_unsaved_draft_cannot_be_saved_as_local(self):
            self.store.sync_account_list_text("WillBeRemoved")
            current = self.select_account()
            panel = self.panel()
            panel.amount_fields["corn"].setValue(18)
            self.store.sync_account_list_text("")
            before = self.stable_files()
            self.refresh()
            self.assertEqual(panel.account.currentData(), current)
            self.assertEqual(panel.amount_fields["corn"].value(), 18)
            self.assertFalse(panel.save_button.isEnabled())
            panel.save_preset()
            self.assertEqual(self.stable_files(), before)
            panel.discard_action.trigger()
            self.assertEqual(panel.account.currentData(), "local-seed-presets")
            self.assertFalse(self.local_file.exists())

        def test_quarantined_file_is_not_a_verified_empty_registry_and_can_recover(self):
            self.account_file.write_text("{synthetic malformed JSON", encoding="utf-8")
            panel = self.panel()
            self.assertFalse(self.account_file.is_file())
            self.assertTrue(self.account_file.with_suffix(".json.corrupt").is_file())
            self.assertFalse(panel.save_button.isEnabled())
            self.assertNotEqual(panel.account.currentData(), "local-seed-presets")
            self.refresh()
            self.assertFalse(panel.save_button.isEnabled())
            panel.save_preset()
            self.assertFalse(self.local_file.is_file())
            self.store.sync_account_list_text("RestoredFixture")
            self.refresh()
            self.assertEqual(panel.account.currentData(), self.select_account())
            self.assertTrue(panel.save_button.isEnabled())

        def test_another_page_quarantined_config_before_first_preset_tab(self):
            self.account_file.write_text("{synthetic malformed JSON", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                self.store.load_overrides()
            backup = self.account_file.with_suffix(".json.corrupt")
            self.assertTrue(backup.is_file())
            backup.rename(backup.with_name(backup.name + "-old-fixture-suffix"))
            panel = self.panel()
            self.assertNotEqual(panel.account.currentData(), "local-seed-presets")
            self.assertFalse(panel.save_button.isEnabled())
            panel.save_preset()
            self.assertFalse(self.local_file.is_file())
            self.store.sync_account_list_text("RepairedExample")
            self.refresh()
            self.assertEqual(panel.account.currentData(), self.select_account())
            self.assertTrue(panel.save_button.isEnabled())

        def test_currently_visible_save_rechecks_scope_before_touching_either_file(self):
            panel = self.panel()
            panel.amount_fields["corn"].setValue(16)
            self.store.sync_account_list_text("CreatedInDifferentPage")
            before = self.stable_files()
            self.click_save(panel)
            self.assertFalse(panel.save_button.isEnabled())
            self.assertEqual(panel.amount_fields["corn"].value(), 16)
            self.assertEqual(self.stable_files(), before)

        def test_old_dialog_result_cannot_rename_or_remove_in_already_changed_scope(self):
            panel = self.panel()
            panel.amount_fields["corn"].setValue(70)
            self.click_save(panel)
            before = self.local_file.read_bytes()

            def rename(*args, **kwargs):
                self.store.sync_account_list_text("DialogChange")
                return "Not applied elsewhere", True

            with patch.object(QInputDialog, "getText", side_effect=rename):
                panel._ask_name()
            self.assertEqual(self.local_file.read_bytes(), before)
            current = self.select_account()
            self.assertEqual(panel.account.currentData(), current)
            registered_before = self.account_file.read_bytes()
            self.assertIsNone(panel.prefs.presets[0])
            self.assertEqual(self.account_file.read_bytes(), registered_before)

            def confirm(*args, **kwargs):
                self.store.sync_account_list_text("")
                return QMessageBox.StandardButton.Yes

            with patch.object(QMessageBox, "question", side_effect=confirm):
                panel.delete_preset()
            self.assertEqual(self.local_file.read_bytes(), before)
            self.assertEqual(panel.account.currentData(), "local-seed-presets")

        def test_priority_dialog_confirming_after_scope_change_cannot_write(self):
            panel = self.panel()
            loaded = []

            def simulated_modal(dialog):
                items = dialog.findChild(QListWidget, "priorityRows")
                items.item(0).setCheckState(Qt.CheckState.Unchecked)
                save = next(b for b in dialog.findChildren(QPushButton) if b.text() == "保存补位顺序")
                self.assertTrue(save.isEnabled())
                self.store.sync_account_list_text("SwitchedDuringDialog")
                loaded.append(self.stable_files())
                save.click()
                return dialog.result()

            with (
                patch.object(QDialog, "exec", simulated_modal),
                patch.object(QMessageBox, "warning", side_effect=AssertionError("scope change is inline")),
            ):
                panel.edit_priority()
            self.assertEqual(self.stable_files(), loaded[0])
            self.assertFalse(self.local_file.is_file())
            self.assertEqual(panel.account.currentData(), self.select_account())

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(AccountScope)
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())


if __name__ == "__main__":
    main()
