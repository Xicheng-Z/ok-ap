"""Offline editor state for an account's saved fallback priority."""

from .category_plan import QUANTITY_LABELS


class PriorityDraft:
    def __init__(self, account, saved):
        self.account = account
        self.saved = tuple(saved)
        self.order = self.saved

    @property
    def available(self):
        return tuple(key for key in QUANTITY_LABELS if key not in self.order)

    def add(self, key):
        if key not in self.available:
            raise ValueError("只能添加尚未排序的已知品类。")
        self.order += (key,)
        return len(self.order) - 1

    def remove(self, row):
        if not 0 <= row < len(self.order):
            return row
        self.order = self.order[:row] + self.order[row + 1 :]
        return min(row, len(self.order) - 1)

    def move(self, row, step):
        target = row + step
        if step not in (-1, 1) or not (0 <= row < len(self.order) and 0 <= target < len(self.order)):
            return row
        items = list(self.order)
        items[row], items[target] = items[target], items[row]
        self.order = tuple(items)
        return target

    def commit(self, store, current_account):
        if current_account != self.account:
            raise ValueError("账号已切换，请重新打开补位设置。")
        if self.order != self.saved:
            store.save_priority(self.account, self.order, expected=self.saved)
