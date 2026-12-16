"""Render only verified receipts; unknown input is not a success or retry."""

from dataclasses import dataclass

from .pending_replacement_flow import ClearResult
from .preset_fill import MAX_AUTO_STORES
from .preset_operation_occupancy import _ExtraClear
from .seed_presets import Stack

REPLACEMENT_HOLD = "精确调量尚未通过实机验证。为避免撤空后填不回，已保留现有待播，未修改库存。"


@dataclass(frozen=True)
class Result:
    clear: ClearResult
    status: str
    receipts: tuple = ()
    draft: object = None
    inventory: object = None
    detail: str = ""
    skipped: tuple = ()
    occupied: int | None = None
    extra_cleared: int = 0



def describe_result(result):
    def label(stack):
        grade = f"{stack.seed.stars} 星" if stack.seed.stars else "无星"
        return f"{stack.seed.name} · {grade} × {stack.count}"

    count = len(result.receipts)
    unit = "格" if result.occupied == count or (result.occupied is None and count <= 12) else "笔"
    returned = result.clear.returned
    withdrawal_unit = "次" if len({row.slot for row in returned}) < len(returned) else "格"
    lines = [f"已确认撤回 {len(returned)} {withdrawal_unit}，已对账存入 {count} {unit}。"]
    if result.extra_cleared:
        lines.append(f"其中额外清理 {result.extra_cleared} 次；按格空或有序前移确认，不重扫库存。")
    reserve = getattr(result.draft, "reserve", ())
    ambiguous = getattr(result.draft, "ambiguous", ())
    supplements = {m.source.seed for m in reserve}
    max_seeds = {c.seed for c in result.draft.preview.source_cards if c.use_max} if result.draft else set()
    max_unavailable = getattr(result.draft.preview, "unavailable_max", ()) if result.draft else ()
    max_unfilled = bool((max_seeds - {r.item.seed for r in result.receipts}) or max_unavailable)
    if result.occupied is not None:
        lines.append(f"最后核对待播 {result.occupied}/12 格，共成功存入 {count} 笔。")
    for row in returned:
        observed = "撤回已确认" if isinstance(row, _ExtraClear) and not row.empty_pair else "已空"
        lines.append(f"撤回 · 第 {row.slot} 格{observed}（操作前：{label(row.item)}）")
    for receipt in result.receipts:
        left = receipt.pending_count
        detail = f"（核对时待播剩 {left} 颗）" if left is not None else ""
        prefix = "补格" if receipt.item.seed in supplements else "存入"
        if receipt.item.seed in max_seeds:
            detail += "（MAX，按弹窗实际数量）"
        if result.draft and prefix == "存入":
            parts = [c for c in result.draft.preview.source_cards if c.seed == receipt.item.seed]
            if len(parts) == 1 and parts[0].fallback:
                detail += f"（原选 {parts[0].primary} + 补位 {parts[0].fallback}）"
        lines.append(f"{prefix} · 第 {receipt.target_slot} 格   {label(receipt.item)}" + detail)
    missing = 0
    if result.draft is not None:
        plan = result.draft.preview
        requested = sum(n for _, n in plan.shortages) + sum(s.count for s in plan.selected if s.seed not in max_seeds)
        missing = requested - sum(
            r.item.count for r in result.receipts if r.item.seed not in supplements and r.item.seed not in max_seeds
        )
        if requested or not (max_seeds or max_unavailable):
            lines.append(f"配额共 {requested} 颗，尚未对账 {missing} 颗，按库存及星级规则缺 {plan.remaining_deficit} 颗。")
        for name in max_unavailable:
            lines.append(f"未执行 · {name} MAX（库存无可用来源）")
        if plan.shortages:
            lines.append("补位前原选缺口  " + "、".join(f"{k} × {n}" for k, n in plan.shortages))

        def planned_label(move):
            text = label(Stack(move.source.seed, move.amount))
            return text + " MAX" if move.use_max else text

        for move in ambiguous:
            lines.append(f"未执行 · {planned_label(move)}（同品同星分叠，未提交）")
        normal = result.draft.moves + result.draft.omitted
        attempts = count + len(result.skipped)
        # Only report optional reserves actually reached or in doubt.
        moves = normal + reserve[: max(0, attempts - len(normal) + int(result.status == "store_outcome_unknown"))]
        for index, reason in result.skipped:
            move = moves[index]
            lines.append(f"跳过 · {planned_label(move)}（{reason}，未提交）")
        for i, move in enumerate(moves[len(result.receipts) + len(result.skipped) :]):
            state = "结果未确认" if not i and result.status == "store_outcome_unknown" else "未执行"
            lines.append(f"{state} · {planned_label(move)}")
    stops = {
        "replacement_quantity_unverified": REPLACEMENT_HOLD,
        "clear_and_stock_verified": "待播已清空，库存扫描完成。",
        "verified": "预设已完成，所有存入均已核对。",
        "verified_partial": "库存或空格不足，保留已确认的结果。",
        "quantity_control_limited": "未确认数字输入焦点，按钮无法核实目标数量。加减最多 3 次，MAX 必须与配额一致，本笔未提交。",
        "amount_unverified": "输入焦点或数量双帧核对未通过，未提交本笔。",
        "dialog_unverified": "数量弹窗与来源卡未同时确认，未提交本笔。",
        "source_ambiguous": "来源卡无法唯一确定，未存入。",
        "extra_not_attempted": "新增占位未点击。",
        "extra_withdraw_unverified": "新增占位清理未确认，已停止，请勿重复操作。",
        "pending_before_store_unverified": "已找到来源，但待播格复核未通过，未提交本笔。",
        "source_edge_unverified": "整叠来源所在的仓库边缘未核实，未提交本笔。",
        "source_unverified": "来源、窗口或待播状态已变化，未继续。",
        "precommit_unverified": "提交前的来源、空格或数量未通过检查。",
        "remove_not_dispatched": "未能确认当前格减号或鼠标位置，本格未点击。",
        "remove_outcome_unknown": "撤回结果未确认，请核对游戏，勿重复操作。",
        "store_outcome_unknown": "存入结果未确认，请核对游戏，勿重复操作。",
        "rescan_unverified": "待播区或整仓扫描未确认，未存入。",
    }
    if result.status == "rescan_unverified" and result.clear.detail:
        lines.insert(0, "扫描详情：" + result.clear.detail)
    reason = stops.get(result.status, f"已停止（{result.status}），未重试。")
    if result.status == "rescan_unverified" and "未开始整仓扫描" in result.clear.detail:
        reason = result.clear.detail + "。"
    if result.status == "remove_outcome_unknown" and result.clear.detail:
        reason = f"撤回结果未确认：{result.clear.detail}，未补点，请核对游戏。"
    if result.occupied == 12:
        reason = f"待播格已满，配额仍差 {missing} 颗。" if missing else "待播格已满，正常结束。"
    elif result.occupied is not None:
        end = "已达本轮存入上限" if count >= MAX_AUTO_STORES else "无更多可安全补入的种子"
        reason = f"待播 {result.occupied}/12 格，{end}。" + (f"配额仍差 {missing} 颗。" if missing else "预设已完成。")
    if max_unfilled and result.occupied is not None and not ambiguous:
        end = "已满" if result.occupied == 12 else f"{result.occupied}/12 格"
        reason = f"待播{end}，部分 MAX 未执行。"
        if missing:
            reason += f"数字配额仍差 {missing} 颗。"
    if ambiguous and result.status in ("verified_partial", "source_ambiguous"):
        extra = "，未额外补格" if any(not move.use_max for move in ambiguous) else ""
        reason = f"同品同星分叠，{len(ambiguous)} 项未执行{extra}。"
        if missing:
            reason += f"配额仍差 {missing} 颗。"
    if result.skipped:
        reason += f" 已跳过 {len(result.skipped)} 笔未提交项。"
    if result.detail:
        reason += " " + result.detail
    lines.insert(0, reason)
    return "\n".join(lines)
