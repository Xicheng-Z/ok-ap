"""Existing stack identity validation, independent of actions."""

from .category_plan import QUANTITY_LABELS, valid_seed_tier
from .seed_presets import Stack

LABEL_TO_KIND = {name: kind for kind, name in QUANTITY_LABELS.items()}


def stack_key(stack):
    if (
        not isinstance(stack, Stack)
        or type(stack.count) is not int
        or stack.count < 1
        or type(stack.seed.stars) is not int
    ):
        raise ValueError("Unconfirmed seed stack")
    kind = LABEL_TO_KIND.get(stack.seed.name)
    if kind is None or not valid_seed_tier(kind, stack.seed.stars):
        raise ValueError("Unconfirmed seed identity")
    return f"{kind}:{stack.seed.stars}"
