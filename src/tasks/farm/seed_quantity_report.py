"""Text format for verified read-only seed allocations. No capture or game calls."""

from .category_plan import CategoryQuantityPreview


def render_quantity_report(plan: CategoryQuantityPreview, tr=lambda text: text, *, available_slots=None):
    """Keep original per-kind deficits separate from the remaining total."""

    def seed_label(seed):
        if seed.stars == 0:
            return tr(seed.name)
        return tr("{name} {stars}星").format(name=tr(seed.name), stars=seed.stars)

    def amounts(rows):
        return "、".join(f"{name} × {count}" for name, count in rows) or tr("无")

    lines = [
        tr("数量预览（只读，不移动库存）"),
        tr("原选：{items}").format(items=amounts((seed_label(x.seed), x.count) for x in plan.selected)),
        tr("补位前各品类缺口：{items}").format(items=amounts((tr(kind), count) for kind, count in plan.shortages)),
        tr("备选：{items}").format(items=amounts((seed_label(x.seed), x.count) for x in plan.fallback)),
        tr("补位后总缺口：{count}").format(count=plan.remaining_deficit),
        tr("目标格至少需要：{count}").format(count=plan.minimum_target_slots),
    ]
    if available_slots is not None and plan.definitely_exceeds_slots(available_slots):
        lines.append(tr("至少所需格数已超过确认的空格数：{count}").format(count=available_slots))
    else:
        lines.append(tr("这是下限，不能据此保证放得下。"))
    if plan.source_cards:
        lines.append(tr("来源卡编号只对应本次采集。"))
    for card in plan.source_cards:
        used = []
        if card.primary:
            used.append(tr("原选 {count}").format(count=card.primary))
        if card.fallback:
            used.append(tr("备选 {count}").format(count=card.fallback))
        lines.append(
            tr("#{index} {seed}（观测 {quantity}）：{used}").format(
                index=card.position, seed=seed_label(card.seed), quantity=card.observed_count, used="；".join(used)
            )
        )
    return "\n".join(lines)
