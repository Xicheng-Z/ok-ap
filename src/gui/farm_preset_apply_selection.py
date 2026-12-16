"""Bind one explicit preset click to unchanged, saved B input; no game I/O."""

from dataclasses import dataclass, field
from pathlib import Path

from src.tasks.farm.category_plan import QUANTITY_LABELS
from src.tasks.farm.seed_categories import DEFAULT_PRIORITY


class PresetSelectionRejected(ValueError):
    pass


@dataclass(frozen=True, repr=False)
class _SavedSelection:
    store: object = field(compare=False)
    account: str
    slot: int
    preset: object
    priority: tuple


class PresetApplyAction:
    def __init__(self, panel, choose_store, driver, journal_dir):
        if journal_dir is None or not Path(journal_dir).is_absolute():
            raise ValueError("请明确指定隔离测试的授权记录目录。")
        self.panel = panel
        self._choose_store = choose_store
        self._driver = driver
        self.journal_dir = Path(journal_dir)

    def selected(self):
        panel = self.panel
        if panel._editor_orphaned or panel._has_uncommitted_quantity() or panel._has_unsaved_preset():
            raise PresetSelectionRejected("先保存所选预设，未开始。")
        panel._check_account_scope()
        store, account, slot = panel.store, panel.account.currentData(), panel.slot.currentIndex()
        if not 0 <= slot < 5 or panel.prefs is None or panel.prefs.presets[slot] is None:
            raise PresetSelectionRejected("先保存所选预设，未开始。")
        prefs, priority = store.load_for_preview(account)
        preset = prefs.presets[slot]
        if preset != panel.prefs.presets[slot]:
            raise PresetSelectionRejected("预设已改变，请刷新后重试，未开始。")
        if set(preset.kinds).difference(dict(preset.amounts), preset.max_crops):
            raise PresetSelectionRejected("此预设有旧版 MAX，请先输入数字或重新勾选 MAX 并保存。未撤回。")
        if not set(preset.kinds) <= {QUANTITY_LABELS[key] for key in DEFAULT_PRIORITY}:
            raise PresetSelectionRejected("请先将旧版泛类改为已确认的品类。未撤回。")
        return _SavedSelection(store, account, slot, preset, priority)

    def still_current(self, selection):
        # No QWidget access on the executor thread; account names are never role evidence.
        try:
            if self._choose_store() is not selection.store:
                return False
            prefs, priority = selection.store.load_for_preview(selection.account)
            return prefs.presets[selection.slot] == selection.preset and priority == selection.priority
        except (ValueError, RuntimeError, OSError, KeyError, TypeError):
            return False

    def prepare(self, task, initial, selection):
        return self._driver.prepare(
            task, initial, selection.preset, selection.priority,
            selection_still_current=lambda: self.still_current(selection),
        )

    def run(self, task, grant, *, active):
        # Like the original apply button, create the separate journal only
        # inside this authorized job, before any durable claim or game input.
        if not active():
            return "窗口或授权已变化，未开始取放。"
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        return self._driver.run(task, grant, active=active, journal_dir=self.journal_dir)

    def describe(self, result):
        return self._driver.describe(result)
