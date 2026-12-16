"""Link confirmed inventory and pending grid to a transaction baseline.

Not a click entry point. Foreground capture and user-triggered application
remain owned by the native adapter.
"""

from math import isfinite

from .category_plan import QUANTITY_LABELS, valid_seed_tier
from .seed_coverage import IncompleteBackpack
from .seed_presets import Seed, Stack
from .warehouse_pending import confirm_pending_grid
from .warehouse_store_readback import OneStackObservation


def sealed_baseline(*, scope, ordered_inventory, inventory_stamp, read_first, read_last, now):
    """Require two newer native frames in the already-confirmed scan scope.

    read_first/read_last are (scope, native_stamp, pending observations) issued
    by the trusted capture owner. They carry no synthetic default inventory.
    """
    if (
        not isinstance(ordered_inventory, tuple)
        or not ordered_inventory
        or not isinstance(scope, tuple)
        or len(scope) != 2
        or any(type(v) is not int or v <= 0 for v in scope)
    ):
        raise IncompleteBackpack("库存来源或当前仓库未确认")
    if (
        type(now) not in (int, float)
        or type(inventory_stamp) not in (int, float)
        or not isfinite(now)
        or not isfinite(inventory_stamp)
        or not 0 <= now - inventory_stamp < 30
    ):
        raise IncompleteBackpack("库存预览已过期")

    def unpack(frame):
        if not isinstance(frame, tuple) or len(frame) != 3:
            raise IncompleteBackpack("缺少实机待播格读数")
        binding, stamp, cells = frame
        if (
            binding != scope
            or type(stamp) not in (int, float)
            or not isfinite(stamp)
            or not inventory_stamp < stamp <= now
            or now - stamp > 4
        ):
            raise IncompleteBackpack("待播格帧与仓库窗口不一致")
        return round(stamp * 10_000_000), cells

    first, a = unpack(read_first)
    last, b = unpack(read_last)
    if first >= last:
        raise IncompleteBackpack("待播格必须来自两张不同的新帧")
    stock = []
    for row in ordered_inventory:
        if not isinstance(row, tuple) or len(row) != 3:
            raise IncompleteBackpack("库存扫描含未确认的种子")
        kind, tier, count = row
        if (
            not isinstance(kind, str)
            or kind not in QUANTITY_LABELS
            or not valid_seed_tier(kind, tier)
            or type(count) is not int
            or not 1 <= count <= 999999
        ):
            raise IncompleteBackpack("库存扫描含未确认的种子")
        stock.append(Stack(Seed(QUANTITY_LABELS[kind], tier), count))
    return OneStackObservation(scope, last, tuple(stock), confirm_pending_grid(a, b))
