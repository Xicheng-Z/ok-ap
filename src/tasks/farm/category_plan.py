"""Category coverage first; star quality second. No game writes."""

import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass

from .seed_categories import DEFAULT_PRIORITY, EXACT_OFFICIAL_LABELS, LABELS
from .seed_presets import Seed, Stack

TASK = "FarmSeedPresets"

# These are explicit planner IDs, not extra visual classifications. Only a
# confirmed scanner/provider may use them; an unknown star count is not zero.
UNSTARRED = {"moon_hemp": "月麻", "cloud_cotton": "云棉"}
QUANTITY_LABELS = LABELS | UNSTARRED | EXACT_OFFICIAL_LABELS
MAX_CUSTOM_QUANTITY = 999999


def _valid_quantity(value):
    return type(value) is int and 1 <= value <= MAX_CUSTOM_QUANTITY


def valid_seed_tier(kind, tier):
    return (
        isinstance(kind, str)
        and kind in QUANTITY_LABELS
        and type(tier) is int
        and (tier == 0 if kind in UNSTARRED else 1 <= tier <= 5)
    )


@dataclass(frozen=True)
class CategoryPreset:
    name: str
    kinds: tuple[str, ...]
    amounts: tuple[tuple[str, int], ...] = ()
    row_order: tuple[str, ...] = ()
    # Only old sparse presets can carry forward a non-numeric "fallback"
    # value. In the 12-row editor, numeric 0 is an explicit exclusion.
    fallback_only: tuple[str, ...] = ()
    max_crops: tuple[str, ...] = ()

    def ordered_priority(self, priority):
        if self.max_crops:
            priority = tuple(name for name in priority if name not in self.max_crops)
        if not self.row_order:
            return priority
        allowed = set(self.kinds) | set(self.fallback_only)
        return tuple(
            QUANTITY_LABELS[k]
            for k in self.row_order
            if QUANTITY_LABELS[k] in priority and QUANTITY_LABELS[k] in allowed
        )

    def __post_init__(self):
        if not isinstance(self.row_order, tuple) or (
            self.row_order
            and (len(self.row_order) != len(DEFAULT_PRIORITY) or set(self.row_order) != set(DEFAULT_PRIORITY))
        ):
            raise ValueError("预设排序无效")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("请输入预设名称")
        if (
            not self.kinds
            or len(self.kinds) > 12
            or any(not isinstance(x, str) or not x.strip() or x != x.strip() for x in self.kinds)
            or len(set(self.kinds)) != len(self.kinds)
        ):
            raise ValueError("请选择 1 至 12 个不重复的品类")
        if not isinstance(self.fallback_only, tuple) or (
            self.fallback_only
            and (
                not self.row_order
                or len(set(self.fallback_only)) != len(self.fallback_only)
                or any(k in self.kinds or k not in QUANTITY_LABELS.values() for k in self.fallback_only)
            )
        ):
            raise ValueError("预设备用品类无效")
        if (
            not isinstance(self.max_crops, tuple)
            or any(name not in self.kinds or name not in QUANTITY_LABELS.values() for name in self.max_crops)
            or len(set(self.max_crops)) != len(self.max_crops)
        ):
            raise ValueError("MAX 品类无效")
        object.__setattr__(self, "max_crops", tuple(name for name in self.kinds if name in self.max_crops))
        if not isinstance(self.amounts, tuple):
            raise ValueError("自定义数量格式无效")
        counts = {}
        for row in self.amounts:
            if (
                not isinstance(row, tuple)
                or len(row) != 2
                or row[0] not in self.kinds
                or not _valid_quantity(row[1])
                or row[0] in counts
            ):
                raise ValueError("自定义数量必须是所选品类的有效正整数")
            counts[row[0]] = row[1]
        object.__setattr__(self, "amounts", tuple((name, counts[name]) for name in self.kinds if name in counts))

    def resolve_demand(self, max_counts=None):
        """Only use MAX quantities explicitly supplied by a verified caller or demo."""
        if max_counts is not None and not isinstance(max_counts, Mapping):
            raise ValueError("MAX 数量来源无效")
        counts = dict(self.amounts)
        numeric = tuple(name for name in self.kinds if name not in self.max_crops)
        unresolved = [name for name in numeric if name not in counts]
        supplied = {} if max_counts is None else max_counts
        if any(not _valid_quantity(supplied.get(name)) for name in unresolved):
            raise ValueError("MAX 数量尚未确认，不能生成数量计划")
        return {name: counts[name] if name in counts else supplied[name] for name in numeric}

    def to_record(self):
        data = {"name": self.name, "kinds": self.kinds}
        if self.row_order:
            data["row_order"] = self.row_order
        if self.fallback_only:
            data["fallback_only"] = self.fallback_only
        if self.amounts:
            data["amounts"] = dict(self.amounts)
        if self.max_crops:
            data["max_crops"] = self.max_crops
        return data


@dataclass(frozen=True)
class CategoryPreferences:
    presets: tuple[CategoryPreset | None, ...] = (None,) * 5

    def __post_init__(self):
        if len(self.presets) != 5 or any(p is not None and not isinstance(p, CategoryPreset) for p in self.presets):
            raise ValueError("预设必须有 5 个位置")

    def with_preset(self, slot, value):
        if type(slot) is not int or not 1 <= slot <= 5:
            raise ValueError("请选择 1 至 5 号预设")
        return CategoryPreferences((*self.presets[: slot - 1], value, *self.presets[slot:]))


class CategoryStore:
    field = "category_presets_v1"
    priority_field = "category_priority_v1"

    def __init__(self, read, update):
        self.read = read
        self.update = update

    def accounts(self):
        return {
            key: row["username"] for key, row in self.read()["account_registry"].items() if key and row.get("username")
        }

    def _load_snapshot(self, data, account):
        if not account or account not in data["account_registry"]:
            raise ValueError("请选择已登记的账号")
        raw = data["accounts"].get(account, {}).get(TASK, {}).get(self.field)
        if raw is None:
            return CategoryPreferences(), [None] * 5
        try:
            records = json.loads(raw)
            if not isinstance(records, list):
                raise ValueError("预设必须是列表")
            presets = []
            for record in records:
                if record is None:
                    presets.append(None)
                elif isinstance(record, dict) and isinstance(record.get("kinds"), list):
                    amounts = record.get("amounts", {})
                    max_crops = record.get("max_crops", [])
                    if not isinstance(max_crops, list):
                        raise ValueError("MAX 品类不是列表")
                    if not isinstance(amounts, dict):
                        raise ValueError("自定义数量不是对象")
                    presets.append(
                        CategoryPreset(
                            record["name"],
                            tuple(record["kinds"]),
                            tuple(amounts.items()),
                            tuple(record.get("row_order", ())),
                            tuple(record.get("fallback_only", ())),
                            tuple(max_crops),
                        )
                    )
                else:
                    raise ValueError("预设记录无效")
            return CategoryPreferences(tuple(presets)), records
        except (TypeError, KeyError, ValueError) as exc:
            raise ValueError("品类预设格式有误，未改动原数据") from exc

    def _load_from(self, data, account):
        return self._load_snapshot(data, account)[0]

    def load(self, account):
        return self._load_from(self.read(), account)

    def _write_records(self, data, account, records):
        payload = json.dumps(records, ensure_ascii=False)
        data["accounts"].setdefault(account, {}).setdefault(TASK, {})[self.field] = payload
        return data

    @staticmethod
    def _merge_record(previous, preset):
        if preset is None:
            return None  # The caller explicitly deleted this slot.
        record = dict(previous or {})
        record.pop("amounts", None)  # Switching to MAX removes our known field.
        record.pop("row_order", None)
        record.pop("fallback_only", None)
        record.pop("max_crops", None)
        record.update(preset.to_record())
        return record

    def save(self, account, prefs):
        def change(data):
            current, records = self._load_snapshot(data, account)
            updated = [
                record if new == old else self._merge_record(record, new)
                for record, new, old in zip(records, prefs.presets, current.presets, strict=True)
            ]
            return self._write_records(data, account, updated)

        self.update(change)

    def save_slot(self, account, slot, preset, *, expected):
        """Preserve other slots; only replace the version the editor was showing."""

        def change(data):
            current, records = self._load_snapshot(data, account)
            current.with_preset(slot, preset)  # Validate the slot and new value.
            if current.presets[slot - 1] != expected:
                raise ValueError("该预设已在别处修改，请刷新后重试。")
            records[slot - 1] = self._merge_record(records[slot - 1], preset)
            return self._write_records(data, account, records)

        self.update(change)

    @staticmethod
    def _validate_priority_ids(ids):
        if (
            not isinstance(ids, tuple)
            or any(not isinstance(key, str) or key not in QUANTITY_LABELS for key in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("补位顺序必须是已确认且不重复的品类")
        return ids

    def _read_priority(self, data, account):
        if not account or account not in data["account_registry"]:
            raise ValueError("请选择已登记的账号")
        fields = data["accounts"].get(account, {}).get(TASK, {})
        if self.priority_field not in fields:
            return DEFAULT_PRIORITY
        try:
            ids = json.loads(fields[self.priority_field])
            if not isinstance(ids, list):
                raise ValueError("补位顺序不是列表")
            return self._validate_priority_ids(tuple(ids))
        except (TypeError, ValueError) as exc:
            raise ValueError("补位配置格式有误，未修改原数据") from exc

    def load_priority(self, account):
        """Only an absent field takes the default. A saved empty list still opts out."""
        return self._read_priority(self.read(), account)

    def save_priority(self, account, ids, *, expected):
        ids = self._validate_priority_ids(ids)

        def change(data):
            current = self._read_priority(data, account)
            # Earlier editors used () as their initial version for a missing field.
            missing = self.priority_field not in data["accounts"].get(account, {}).get(TASK, {})
            if current != expected and not (missing and expected == ()):
                raise ValueError("补位顺序已在别处修改，请刷新后重试。")
            fields = data["accounts"].setdefault(account, {}).setdefault(TASK, {})
            fields[self.priority_field] = json.dumps(ids, ensure_ascii=False)
            return data

        self.update(change)

    def load_for_preview(self, account):
        data = self.read()
        prefs = self._load_from(data, account)
        return prefs, tuple(QUANTITY_LABELS[key] for key in self._read_priority(data, account))


@dataclass(frozen=True)
class SourceCard:
    position: int
    seed: Seed
    observed_count: int
    primary: int
    fallback: int
    split: bool = False
    use_max: bool = False


@dataclass(frozen=True)
class CategoryQuantityPreview:
    selected: tuple[Stack, ...]
    shortages: tuple[tuple[str, int], ...]
    fallback: tuple[Stack, ...]
    source_cards: tuple[SourceCard, ...]
    unavailable_max: tuple[str, ...] = ()

    @property
    def minimum_target_slots(self):
        """At least one slot per distinct seed grade; never certify stack capacity."""
        return len({item.seed for item in (*self.selected, *self.fallback)})

    def definitely_exceeds_slots(self, available_slots):
        if type(available_slots) is not int or available_slots < 0:
            raise ValueError("目标空格数未确认")
        return self.minimum_target_slots > available_slots

    @property
    def remaining_deficit(self):
        return sum(count for _, count in self.shortages) - sum(stack.count for stack in self.fallback)


MAX_TIERS_PER_KIND = 3


def preview_scanned_quantities(preset, demand, slots, priority=(), *, empty_verified=False):
    """Plan from a complete, caller-verified scan; never operate on game state.

    A card's ordinal is evidence for this scan only, not an interaction coordinate.
    Missing/unverified inventory is not an empty inventory and must not be passed here.
    """
    if (
        not isinstance(preset, CategoryPreset)
        or not isinstance(demand, Mapping)
        or set(demand) != set(preset.kinds) - set(preset.max_crops)
        or any(not _valid_quantity(count) for count in demand.values())
        or not isinstance(priority, tuple)
        or any(name not in QUANTITY_LABELS.values() for name in priority)
        or len(set(priority)) != len(priority)
    ):
        raise ValueError("预设数量或补位品类无效")
    if (
        not isinstance(slots, tuple)
        or len(slots) > 128
        or (not slots and empty_verified is not True)
        or (slots and empty_verified is not False)
    ):
        raise ValueError("库存扫描不完整")
    stock = {}
    for position, row in enumerate(slots, 1):
        if not isinstance(row, tuple) or len(row) != 2:
            raise ValueError("库存卡位未确认")
        key, count = row
        kind, _, tier = key.rpartition(":") if isinstance(key, str) else ("", "", "")
        if (
            kind not in QUANTITY_LABELS
            or tier not in ("0", "1", "2", "3", "4", "5")
            or not valid_seed_tier(kind, int(tier))
            or type(count) is not int
            or count < 1
        ):
            raise ValueError("库存卡片未确认")
        stock[position] = Seed(QUANTITY_LABELS[kind], int(tier)), count

    remaining = {position: count for position, (_, count) in stock.items()}
    allocations = {}, {}
    selected = {}
    fallback = {}
    shortages = []
    occupied_tiers = {}

    def take(positions, amount, phase, output):
        for position in positions:
            seed, _ = stock[position]
            tiers = occupied_tiers.setdefault(seed.name, set())
            if seed.stars not in tiers and len(tiers) >= MAX_TIERS_PER_KIND:
                continue
            count = min(amount, remaining[position])
            if count:
                tiers.add(seed.stars)
                remaining[position] -= count
                allocations[phase][position] = count
                output[seed] = output.get(seed, 0) + count
                amount -= count
            if not amount:
                break
        return amount

    def positions_for(name):
        return sorted(
            (position for position, (seed, _) in stock.items() if seed.name == name and remaining[position]),
            key=lambda position: (-remaining[position], -stock[position][0].stars, position),
        )

    unavailable_max = []
    for name in preset.kinds:
        if name in preset.max_crops:
            positions = positions_for(name)
            totals = Counter()
            for p in positions:
                totals[stock[p][0]] += remaining[p]
            if totals:
                winner = max(totals, key=lambda seed: (totals[seed], seed.stars))
                winners = [p for p in positions if stock[p][0] == winner]
                if len(winners) == 1:
                    take(winners, totals[winner], 0, selected)
                else:
                    # Preserve the observed piles for a visible skip only.
                    # Do not show their total as an executable selection.
                    for p in winners:
                        allocations[0][p] = remaining[p]
            else:
                unavailable_max.append(name)
            continue
        missing = take(positions_for(name), demand[name], 0, selected)
        if missing:
            shortages.append((name, missing))

    deficit = sum(count for _, count in shortages)
    for name in preset.ordered_priority(priority):
        if not deficit:
            break
        deficit = take(positions_for(name), deficit, 1, fallback)

    positions = dict.fromkeys((*allocations[0], *allocations[1]))
    # A second pile matters even if the quota uses only the larger one.
    piles = Counter(seed for seed, _ in stock.values())
    cards = tuple(
        SourceCard(
            position,
            *stock[position],
            allocations[0].get(position, 0),
            allocations[1].get(position, 0),
            split=piles[stock[position][0]] > 1,
            use_max=stock[position][0].name in preset.max_crops,
        )
        for position in positions
    )
    return CategoryQuantityPreview(
        tuple(Stack(*row) for row in selected.items()),
        tuple(shortages),
        tuple(Stack(*row) for row in fallback.items()),
        cards,
        tuple(unavailable_max),
    )
