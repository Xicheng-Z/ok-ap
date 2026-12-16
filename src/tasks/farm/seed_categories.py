"""Stable planning labels only; no scan classifier or game IO."""

LABELS = {
    "corn": "玉米类",
    "tomato": "番茄类",
    "green": "绿色圆果类",
    "wheat": "小麦类",
    "orange": "橙色根菜类",
    "round_yellow": "浅黄圆根类",
}

# Preserve legacy labels and append only exact identities named by SeedShopTask.
EXACT_OFFICIAL_LABELS = {
    "potato": "新月薯种子",
    "carrot": "脆心红萝种子",
    "cabbage": "糖心包菜种子",
    "pepper": "狼椒种子",
    "melon": "水灵瓜种子",
    "pumpkin": "金沙南瓜种子",
    "pie": "派派种子",
}
OFFICIAL_TO_PLANNER = {
    "wheat": "wheat",
    "corn": "corn",
    "tomato": "tomato",
    "flax": "moon_hemp",
    "cotton": "cloud_cotton",
    **{key: key for key in EXACT_OFFICIAL_LABELS},
}

# Display names only. The planner and the recognizer keep their current IDs.
PRIORITY_NAMES = {
    "pie": "派派",
    "tomato": "西红柿",
    "pepper": "狼椒",
    "wheat": "小麦",
    "potato": "新月薯",
    "corn": "玉米",
    "cloud_cotton": "云棉",
    "moon_hemp": "月麻",
    "cabbage": "包菜",
    "melon": "水灵瓜",
    "pumpkin": "南瓜",
    "carrot": "胡萝卜",
}
DEFAULT_PRIORITY = tuple(PRIORITY_NAMES)


UNSTARRED = {"moon_hemp": "月麻", "cloud_cotton": "云棉"}
QUANTITY_LABELS = LABELS | UNSTARRED | EXACT_OFFICIAL_LABELS


def valid_seed_tier(kind, tier):
    return (
        isinstance(kind, str)
        and kind in QUANTITY_LABELS
        and type(tier) is int
        and (tier == 0 if kind in UNSTARRED else 1 <= tier <= 5)
    )
