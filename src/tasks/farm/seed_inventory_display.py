"""Display-only aggregates for the selected configuration. Never a scan source."""

import json
from dataclasses import dataclass
from datetime import datetime

from .category_plan import TASK, valid_seed_tier
from .local_seed_presets import LOCAL_SCOPE, LocalCategoryStore
from .seed_categories import DEFAULT_PRIORITY, PRIORITY_NAMES

FIELD = "last_complete_totals_v1"


def _is_local_cache(store, account):
    return isinstance(store, LocalCategoryStore) and account == LOCAL_SCOPE


@dataclass(frozen=True)
class InventoryDisplay:
    at: str
    counts: dict[str, dict[int, int]]

    @classmethod
    def from_scan(cls, provider):
        # This provider only publishes after the two endpoints, slot coverage,
        # individual card readings and terminal reread have all passed.
        return cls.from_rows(provider.display_rows())

    @classmethod
    def from_stock(cls, stock):
        from .pending_replacement import stack_key

        return cls.from_rows((stack_key(item).split(":")[0], item.seed.stars, item.count) for item in stock)

    @classmethod
    def from_rows(cls, rows):
        counts = {}
        for key, tier, n in rows:
            if key not in PRIORITY_NAMES or not valid_seed_tier(key, tier) or type(n) is not int or n <= 0:
                raise ValueError("库存品类或数量未确认")
            levels = counts.setdefault(key, {})
            levels[tier] = levels.get(tier, 0) + n
        return cls(datetime.now().isoformat(timespec="seconds"), counts)

    def label(self, key, *, details=False):
        if key not in PRIORITY_NAMES:
            return "—"
        levels = self.counts.get(key, {})
        total = f"{sum(levels.values()):,} 颗"
        if details and levels:
            stars = "   ".join((f"{t}★" if t else "无星") + f" × {levels[t]:,}" for t in sorted(levels, reverse=True))
            return total + "    " + stars
        return total

    def report(self):
        return "\n".join(
            [
                f"全仓库存 · {self.at.replace('T', ' ')} · 当前窗口，未核对角色",
                *(f"{PRIORITY_NAMES[k]}    {self.label(k, details=True)}" for k in DEFAULT_PRIORITY),
            ]
        )

    def save(self, store, account):
        # Screens belong to a running game role, not the selected config.
        if not _is_local_cache(store, account):
            return False

        def change(data):
            if not account or account not in data["account_registry"]:
                raise ValueError("配置账号已改变")
            fields = data["accounts"].setdefault(account, {}).setdefault(TASK, {})
            fields[FIELD] = json.dumps([self.at, self.counts], separators=(",", ":"))
            return data

        store.update(change)
        return True

    @classmethod
    def load(cls, store, account):
        # Older builds could have saved a different game role under this account.
        if not _is_local_cache(store, account):
            return None
        data = store.read()
        if not account or account not in data["account_registry"]:
            return None
        raw = data["accounts"].get(account, {}).get(TASK, {}).get(FIELD)
        if raw is None:
            return None
        try:
            at, counts = json.loads(raw)
            if datetime.fromisoformat(at).isoformat(timespec="seconds") != at:
                return None
            if not isinstance(counts, dict):
                return None
            for key, levels in counts.items():
                if (
                    key not in PRIORITY_NAMES
                    or not isinstance(levels, dict)
                    or not levels
                    or any(
                        t not in "012345"
                        or len(t) != 1
                        or not valid_seed_tier(key, int(t))
                        or type(n) is not int
                        or n <= 0
                        for t, n in levels.items()
                    )
                ):
                    return None
            return cls(at, {key: {int(t): n for t, n in levels.items()} for key, levels in counts.items()})
        except (ValueError, TypeError):
            return None
