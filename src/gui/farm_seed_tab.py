"""Saved presets and isolated opt-in coordination on the existing action bar."""

from pathlib import Path

from ok.ui.qt.widget.CustomTab import CustomTab

from src.core.user_data import USER_DATA
from src.gui.farm_seed_panel import FarmSeedPanel
from src.gui.farm_withdraw_action import FarmWithdrawAction
from src.tasks.account.account_scope_store import get_store_path, load_overrides, update_overrides
from src.tasks.farm.category_plan import CategoryStore
from src.tasks.farm.local_seed_presets import local_category_store


class FarmSeedTab(CustomTab):
    name = "种子预设"

    def __init__(self, *, apply_driver=None, apply_journal_dir=None):
        super().__init__()
        self._registered = CategoryStore(load_overrides, update_overrides)
        self._account_read_failed = False
        local = local_category_store(USER_DATA / "farm_seed_presets.json")

        def update_local(change):
            def guarded(data):
                if self._preset_store() is not self._local:
                    raise ValueError("本机预设归属已变化，未保存或迁移。")
                return change(data)
            local.update(guarded)

        self._local = CategoryStore(local.read, update_local)
        self.panel = FarmSeedPanel(self._registered, translate=self.tr, choose_store=self._preset_store)
        self.add_widget(self.panel, 1)
        apply_action = None
        if apply_driver is not None:
            from src.gui.farm_preset_apply_selection import PresetApplyAction

            apply_action = PresetApplyAction(self.panel, self._read_preset_store, apply_driver, apply_journal_dir)
        elif apply_journal_dir is not None:
            raise ValueError("隔离入口需明确提供本次执行适配。")
        self.withdrawal = FarmWithdrawAction(lambda: self.executor, self, apply_action=apply_action)
        if apply_action is not None:
            self.panel.account.currentIndexChanged.connect(self.withdrawal.cancel_apply_on_selection_change)
            self.panel.slot.currentIndexChanged.connect(self.withdrawal.cancel_apply_on_selection_change)
        self.add_widget(self.withdrawal)

    def _read_preset_store(self):
        registered = bool(self._registered.accounts())
        # The official loader may quarantine a corrupt file before raising;
        # a subsequent absent file is not evidence that no accounts exist.
        if not registered:
            path = Path(get_store_path())
            if not path.is_file() and (
                self._account_read_failed or any(path.parent.glob(f"{path.name}.corrupt*"))
            ):
                raise ValueError("账号配置尚未恢复")
        return self._registered if registered else self._local

    def _preset_store(self):
        try:
            store = self._read_preset_store()
        except (KeyError, TypeError, ValueError, RuntimeError, OSError) as exc:
            self._account_read_failed = True
            raise ValueError("账号配置无法确认；未切换到本机预设，也未写入。") from exc
        self._account_read_failed = False
        return store

    def showEvent(self, event):
        super().showEvent(event)
        self.panel.reload_accounts()
