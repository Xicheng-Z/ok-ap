"""Manage persisted seed presets; this tab does not start a game operation."""

from ok.ui.qt.widget.CustomTab import CustomTab

from src.core.user_data import USER_DATA
from src.gui.farm_seed_panel import FarmSeedPanel
from src.tasks.account.account_scope_store import load_overrides, update_overrides
from src.tasks.farm.category_plan import CategoryStore
from src.tasks.farm.local_seed_presets import local_category_store


class FarmSeedTab(CustomTab):
    name = "种子预设"

    def __init__(self):
        super().__init__()
        store = CategoryStore(load_overrides, update_overrides)
        error = ""
        try:
            use_local = not store.accounts()
        except (ValueError, RuntimeError, OSError) as exc:
            use_local = False
            error = str(exc) or "账号配置无法读取，未更改预设。"
        if use_local:
            store = local_category_store(USER_DATA / "farm_seed_presets.json")

        self.panel = FarmSeedPanel(store, translate=self.tr, account_error=error)
        self.add_widget(self.panel, 1)

    def showEvent(self, event):
        super().showEvent(event)
        self.panel.reload_accounts()
