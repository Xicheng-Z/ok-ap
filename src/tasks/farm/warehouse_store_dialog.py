"""Read a seed store dialog from boxed OCR. Never sends input."""

import re
from dataclasses import dataclass
from math import isfinite
from unicodedata import normalize

from .category_plan import QUANTITY_LABELS, valid_seed_tier

WAREHOUSE_QUALITY_PREFIXES = ("普通", "优质", "卓越", "完美", "臻品")


def warehouse_title(seed, catalogue):
    kind = next((k for k, name in QUANTITY_LABELS.items() if name == seed.name), None)
    if not valid_seed_tier(kind, seed.stars):
        return None
    title = catalogue(seed)
    if not title or not seed.stars:
        return title
    return WAREHOUSE_QUALITY_PREFIXES[seed.stars - 1] + title


def single_line(engine, image):
    out = engine.ocr(image, det=False, cls=False)
    entries = out[0] if out else None
    return entries[0] if entries and len(entries) == 1 else None


@dataclass(frozen=True)
class StoreDialogLayout:
    title: str
    quantity: int
    max_point: tuple[int, int]
    quantity_point: tuple[int, int]
    store_point: tuple[int, int]
    min_point: tuple[int, int] | None = None
    quantity_box: tuple[int, int, int, int] | None = None


def control_boxes(x, y):
    # Align the control row to the actual Store label, not to an
    # asymmetric bright fringe that may extend the measured panel sideways.
    minimum_box = (x - 168, y - 81, x - 128, y - 41)
    maximum_box = (x + 130, y - 81, x + 170, y - 41)
    number_box = (x - 48, y - 81, x + 48, y - 39)
    return minimum_box, maximum_box, number_box


def center(box):
    return ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)


@dataclass
class ControlEvidence:
    """No recognized text, identifiers or pixels are kept in stage diagnostics."""

    reason: str = "未定位存入标签"
    selected: bool = False
    ambiguous: bool = False
    # None = strict legacy reader; "measure" only requires the actual
    # action's label at input time; "readback" reads no button text.
    button_mode: str | None = None
    buttons: tuple = (False, False)
    missing: bool = False


def selected_digits(field, ocr_line):
    """None for an ordinary field, empty for an unverified selection, else fresh digits."""
    import cv2
    import numpy as np

    if field.shape != (42, 96, 3):
        return None
    b, g, r = field.astype(np.int16).transpose(2, 0, 1)
    blue = (b >= 160) & (b - r >= 16) & (b >= g) & (g > r)
    regions = [
        tuple(map(int, row)) for row in cv2.connectedComponentsWithStats(blue.astype(np.uint8))[2][1:] if row[4] >= 48
    ]
    if not regions:
        return None
    if len(regions) != 1:
        return ""
    x, y, w, h, area = regions[0]
    if (
        not 7 <= w <= 22
        or not 19 <= h <= 38
        or area < 0.5 * w * h
        or abs(x + w / 2 - 48) > 8
        or abs(y + h / 2 - 21) > 8
    ):
        return ""

    # Estimate the field background above and below the text in each column.
    # Keep the entire row, including any extra digits outside the selection.
    gray = cv2.cvtColor(field, cv2.COLOR_BGR2GRAY).astype(np.int16)
    top = np.median(gray[y : y + 2], axis=0)
    bottom = np.median(gray[y + h - 2 : y + h], axis=0)
    if np.max(np.abs(top - bottom)) > 32:
        return ""
    contrast = np.abs(gray[y : y + h] - (top + bottom) / 2)
    peak = float(contrast.max())
    if peak < 38:
        return ""
    contrast *= 145 / peak
    for cutoff in (40, 55):
        marks = cv2.connectedComponentsWithStats((contrast >= cutoff).astype(np.uint8))[2][1:]
        if len(marks) != 1:
            return ""
        u, v, dw, dh, pixels = marks[0]
        if (
            not x <= u < u + dw <= x + w
            or not 4 <= dw <= 14
            or not 12 <= dh <= 19
            or v < 1
            or v + dh >= h
            or pixels < 24
            or pixels >= 0.9 * dw * dh
        ):
            return ""
    plain = cv2.cvtColor(np.asarray(255 - np.clip(contrast * 1.6, 0, 255), dtype=np.uint8), cv2.COLOR_GRAY2BGR)
    # Center the ink vertically by padding only. Keep every column and stroke.
    above = max(0, int(field.shape[0] // 2 - v - dh // 2))
    below = max(0, field.shape[0] - h - above)
    plain = cv2.copyMakeBorder(plain, above, below, 0, 0, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    reads = []
    for factor in (2, 3):
        result = ocr_line(cv2.resize(plain, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC))
        if not result or not 0.97 <= result[1] <= 1 or not re.fullmatch("[1-9]", result[0]):
            return ""
        reads.append(result[0])
    return reads[0] if reads[0] == reads[1] else ""


def read_control_dialog(
    frame,
    *,
    left,
    right,
    titles,
    ocr_boxes,
    ocr_line,
    read_only=False,
    evidence=None,
    pre_type_one=False,
    confirmed_click=False,
    wide_panel=False,
):
    if evidence is None:
        evidence = ControlEvidence()
    top = 360
    anchors = tuple(ocr_boxes(frame[top:900, left:right]))
    # Only the automatic reader may collapse exact repeats within this frame.
    # Keep raw corners (not rounded centres) and never combine separate labels.
    stores = [(box, score) for box, (text, score) in anchors if text == "存入"]
    repeated = wide_panel and not read_only and len(stores) > 1
    if repeated:
        geometry = tuple(map(tuple, stores[0][0]))
        labels = {}
        for box, (text, score) in anchors:
            key = tuple(map(tuple, box))
            if (text == "存入" and (key != geometry or not isfinite(score) or score < 0.78)) or labels.setdefault(
                key, text
            ) != text:
                evidence.ambiguous = True
                evidence.reason = "重复存入标签的位置或文字冲突"
                return None
        # The ordinary validity, geometry and independent OCR checks below
        # still apply. Never deduplicate count/title rows as button anchors.
        anchors = ((geometry, ("存入", stores[0][1])), *tuple(item for item in anchors if item[1][0] != "存入"))
    found = []
    for corners, (label, confidence) in anchors:
        if label != "存入" or not isfinite(confidence) or confidence < 0.78 or len(corners) != 4:
            continue
        if (
            not all(0 <= a < right - left and 0 <= b < 900 - top for a, b in corners)
            or len({a for a, _ in corners}) < 2
            or len({b for _, b in corners}) < 2
        ):
            continue
        x = round(sum(p[0] for p in corners) / 4) + left
        y = round(sum(p[1] for p in corners) / 4) + top
        evidence.reason = "已定位存入标签，弹窗边界未确认"
        panel = measure_store_panel(frame, (x, y), read_only=read_only)
        if panel is None and wide_panel and not read_only:
            # Reuse the wider outline measurement only; do not switch
            # title, amount or control checks into diagnostic mode.
            panel = measure_store_panel(frame, (x, y), read_only=True)
        if panel is None and wide_panel and sum(label == "存入" for _, (label, _) in anchors) == 1:
            panel = _panel_from_edges(frame, (x, y))
        if panel is None:
            continue
        left_px, t, r, b = panel

        def rect(x1, y1, x2, y2, *, left_px=left_px, t=t, r=r, b=b):
            return (
                round(left_px + (r - left_px) * x1),
                round(t + (b - t) * y1),
                round(left_px + (r - left_px) * x2),
                round(t + (b - t) * y2),
            )

        def read(box):
            x1, y1, x2, y2 = box
            result = ocr_line(frame[y1:y2, x1:x2])
            if result is None:
                return ""
            text, confidence = result
            return "".join(normalize("NFKC", text).split()) if isfinite(confidence) and confidence >= 0.85 else ""

        evidence.reason = "弹窗已定位，控件区域越界"
        title = read(rect(0.075, 0.083, 0.88, 0.145))
        minimum_box, maximum_box, number_box = control_boxes(x, y)
        if not all(left_px < a < c < r and t < d < e < b for a, d, c, e in (minimum_box, maximum_box, number_box)):
            continue
        if title not in titles or not title:
            evidence.missing = not title
            evidence.reason = "弹窗已定位，仓库标题或品阶未确认"
            continue
        if evidence.button_mode != "readback":
            evidence.buttons = (read(minimum_box).upper() == "MIN", read(maximum_box).upper() == "MAX")
            if evidence.button_mode is None and not all(evidence.buttons):
                evidence.reason = "标题和 MIN 已确认，MAX 未确认" if evidence.buttons[0] else "标题已确认，MIN 未确认"
                continue
        number = read(number_box)
        a, d, c, e = number_box
        # Selection is evidence only between the diagnostic field click and
        # typing, when the original value was verified as exactly one.
        if read_only and pre_type_one and confirmed_click:
            # This is the probe's own one-off post-click stage. The amount
            # was independently read before hitting the verified field. Keep
            # it as the expected value when selected text cannot be decoded,
            # not as a fresh OCR result. A different decimal remains visible
            # to the caller and blocks sending. No game state is committed.
            if not number.isdecimal():
                number = "1"
            selected = None
        else:
            selected = selected_digits(frame[d:e, a:c], ocr_line) if read_only and pre_type_one else None
        if selected is not None:
            evidence.selected = True
            # A missed optional color recovery must not veto an exact ordinary
            # reading. An actual conflicting reading still blocks input.
            if (
                (selected and selected != "1")
                or (number.isdecimal() and number != "1")
                or (not selected and number != "1")
            ):
                evidence.reason = "标题和控件已确认，蓝色选区数字未通过交叉核对"
                return None
            number = "1"
        if re.fullmatch(r"[1-9][0-9]{0,5}", number) is None:
            evidence.missing = not number.isdecimal()
            evidence.reason = "标题和控件已确认，数字栏读数不明确"
            continue
        if repeated:
            for box, (text, score) in anchors:
                if (
                    len(box) == 4
                    and isfinite(score)
                    and score >= 0.78
                    and text.isdecimal()
                    and a <= left + sum(px for px, _ in box) / 4 < c
                    and d <= top + sum(py for _, py in box) / 4 < e
                    and text != number
                ):
                    evidence.ambiguous = True
                    evidence.reason = "重复存入标签的数量读数冲突"
                    return None
        store = (0, 0) if read_only else (x, y)
        layout = StoreDialogLayout(
            title, int(number), center(maximum_box), center(number_box), store, center(minimum_box), number_box
        )
        found.append((layout, panel))
    if len(found) > 1:
        evidence.ambiguous = True
        evidence.reason = "弹窗候选不唯一"
    return found[0] if len(found) == 1 else None


def enabled_step(frame, layout, direction):
    """Locate a bright + or − inside its own dark round button on the MIN/MAX row."""
    import cv2
    import numpy as np

    x, y = layout.quantity_point
    # Search between the measured labels and digits. Never return a crop center.
    left, right = (layout.min_point[0] + 14, x - 48) if direction < 0 else (x + 48, layout.max_point[0] - 14)
    grey = cv2.cvtColor(frame[y - 24 : y + 24, left:right], cv2.COLOR_BGR2GRAY)
    buttons = cv2.connectedComponentsWithStats((grey < 210).astype(np.uint8))[2][1:]
    matches = []
    for a, b, w, h, area in buttons:
        if not (
            33 <= w <= 39
            and 33 <= h <= 39
            and 0.65 * w * h <= area <= 0.86 * w * h
            and abs(b + h / 2 - 24) <= 4
            and a > 0
            and a + w < right - left
        ):
            continue
        u, v = int(a + w // 2), int(b + h // 2)
        # Disabled symbols in the historical frames are grey. Require the
        # enabled strokes, including a vertical stroke only on the plus.
        ink = grey[v - 11 : v + 12, u - 11 : u + 12] > 210
        rows, cols = ink.sum(axis=1), ink.sum(axis=0)
        if not (2 <= (rows >= 13).sum() <= 4 and rows[11] >= 13):
            continue
        if direction > 0:
            if not (2 <= (cols >= 13).sum() <= 4 and cols[11] >= 13 and 60 <= ink.sum() <= 105):
                continue
        elif cols.max() > 4 or not 32 <= ink.sum() <= 64:
            continue
        matches.append((left + u, y - 24 + v))
    return matches[0] if len(matches) == 1 else None


def locate_store_dialog(rows, *, size, expected_title, source_count):
    """Read PPOCR rows from one frame, using MIN/MAX as movable anchors.

    Require the exact title of the selected card, one plain number on the
    control row, and Store centered below it. Missing OCR never means MAX
    worked. Coordinates are in the same frame as the input OCR boxes.
    """
    width, height = size
    if (
        min(width, height) <= 0
        or not isinstance(expected_title, str)
        or not expected_title.endswith("种子")
        or type(source_count) is not int
        or source_count < 1
    ):
        return None
    clean = []
    bounds = {}
    for box, content_confidence in rows:
        content, confidence = content_confidence
        if not isfinite(confidence) or confidence < 0.78 or len(box) != 4 or not isinstance(content, str):
            continue
        lx, rx = min(x for x, _ in box), max(x for x, _ in box)
        ty, by = min(y for _, y in box), max(y for _, y in box)
        if not (0 <= lx < rx <= width and 0 <= ty < by <= height):
            continue
        label = "".join(normalize("NFKC", content).split())
        clean.append((label, (lx + rx) / 2, (ty + by) / 2))
        bounds[clean[-1]] = (round(lx), round(ty), round(rx), round(by))
    candidates = []
    for _, lx, ly in (row for row in clean if row[0].upper() == "MIN"):
        for _, rx, ry in (row for row in clean if row[0].upper() == "MAX"):
            span = rx - lx
            if not 0.09 * width <= span <= 0.23 * width or abs(ry - ly) > 0.06 * span:
                continue
            mid, y = (lx + rx) / 2, (ly + ry) / 2
            amount = [
                t
                for t in clean
                if re.fullmatch(r"[1-9][0-9]{0,5}", t[0])
                and abs(t[1] - mid) <= 0.20 * span
                and abs(t[2] - y) <= 0.07 * span
            ]
            store = [
                t
                for t in clean
                if t[0] == "存入" and abs(t[1] - mid) <= 0.21 * span and 0.10 * span <= t[2] - y <= 0.29 * span
            ]
            titles = [
                t
                for t in clean
                if t[0].endswith("种子") and lx <= t[1] <= rx and 0.72 * span <= y - t[2] <= 1.14 * span
            ]
            if len(amount) != 1 or len(store) != 1 or len(titles) != 1 or titles[0][0] != expected_title:
                continue
            value = int(amount[0][0])
            if value > source_count:
                continue
            candidates.append(
                StoreDialogLayout(
                    expected_title,
                    value,
                    (round(rx), round(ry)),
                    (round(amount[0][1]), round(amount[0][2])),
                    (round(store[0][1]), round(store[0][2])),
                    (round(lx), round(ly)),
                    bounds[amount[0]],
                )
            )
    return candidates[0] if len(candidates) == 1 else None


def _store_surface(pixels):
    import cv2
    import numpy as np

    b, g, r = cv2.split(pixels)
    surface = (b >= 232) & (g >= 237) & (r >= 242) & (pixels.max(axis=2) - pixels.min(axis=2) <= 20)
    return surface.astype(np.uint8)


def _panel_from_edges(frame, store_point):
    """Measure the four physical edges when a bright neighbour joins the panel.

    This supplies only an occlusion rectangle. The caller still requires a
    unique Store label and rereads title, MIN, MAX, amount and source.
    """
    import cv2
    import numpy as np

    sx, sy = store_point
    if (
        not isinstance(frame, np.ndarray)
        or frame.shape != (1080, 1920, 3)
        or frame.dtype != np.uint8
        or not 225 <= sx < 1695
        or not 430 <= sy < 1001
    ):
        return None
    # Require the Store label to centre on one fully visible dark button.
    button = cv2.cvtColor(frame[sy - 39 : sy + 40, sx - 160 : sx + 160], cv2.COLOR_BGR2GRAY)
    boxes = cv2.connectedComponentsWithStats((button < 125).astype(np.uint8))[2][1:]
    if (
        sum(
            247 <= w <= 267
            and 44 <= h <= 54
            and 0.78 * w * h <= area <= 0.99 * w * h
            and abs(x + w / 2 - 160) <= 5
            and abs(y + h / 2 - 39) <= 5
            for x, y, w, h, area in boxes
        )
        != 1
    ):
        return None

    x0, y0 = sx - 225, sy - 430
    raw = _store_surface(frame[y0 : sy + 79, x0 : sx + 226])
    # A true border has a coherent step over the long run of its side.
    # A single touching seed icon or minus button does not define a side.
    across, down = raw[55:380, :].mean(axis=0), raw[:, 60:-60].mean(axis=1)

    def edge(profile, near, sign):
        positions = []
        for i in range(near - 10, near + 11):
            if sign * (profile[i] - profile[i - 1]) < 0.55:
                continue
            p, q = profile[i - 5 : i].mean(), profile[i : i + 5].mean()
            outside, inside = (p, q) if sign == 1 else (q, p)
            if outside <= 0.25 and inside >= 0.70:
                positions.append(i)
        return positions[0] if len(positions) == 1 else None

    left_px, r = edge(across, 35, 1), edge(across, 415, -1)
    t, b = edge(down, 35, 1), edge(down, 472, -1)
    if (
        None in (left_px, t, r, b)
        or not 370 <= r - left_px <= 390
        or not 426 <= b - t <= 446
        or abs((left_px + r) / 2 - 225) > 5
        or not 37 <= b - 430 <= 47
    ):
        return None
    # Retain the same connected-area gate *inside* the measured edges.
    closed = cv2.morphologyEx(raw[t:b, left_px:r], cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    components = cv2.connectedComponentsWithStats(closed)[2][1:]
    if not any(w == r - left_px and h == b - t and area >= 0.70 * w * h for _, _, w, h, area in components):
        return None
    return x0 + left_px - 8, y0 + t - 8, x0 + r + 8, y0 + b + 8


def measure_store_panel(frame, store_point, *, read_only=False):
    """Bound the entire visible dialog in the existing normalized 1080p space.

    Use only a Store anchor read from this frame. Return no panel if its
    opaque surface is clipped, not uniquely matched, or of unknown geometry.
    """
    import cv2
    import numpy as np

    if (
        not isinstance(frame, np.ndarray)
        or frame.shape != (1080, 1920, 3)
        or frame.dtype != np.uint8
        or not isinstance(store_point, tuple)
        or len(store_point) != 2
        or any(type(v) is not int for v in store_point)
    ):
        return None
    sx, sy = store_point
    if not (0 <= sx < 1920 and 0 <= sy < 1080):
        return None
    # Some real screenshots include a connected light fringe. The passive
    # diagnostic can look wider; callers validating a write keep the old bounds.
    pad, max_width = (245, 415) if read_only else (225, 405)
    x0, y0, x1, y1 = max(0, sx - pad), max(0, sy - 430), min(1920, sx + pad + 1), min(1080, sy + 79)
    pixels = frame[y0:y1, x0:x1]
    mask = cv2.morphologyEx(_store_surface(pixels), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    matches = []
    for lx, ty, width, height, area in stats[1:]:
        if (
            not 355 <= width <= max_width
            or not 410 <= height <= 460
            or area < 0.70 * width * height
            or not (lx > 8 and ty > 8 and lx + width + 8 < pixels.shape[1] and ty + height + 8 < pixels.shape[0])
        ):
            continue
        left, top = x0 + int(lx), y0 + int(ty)
        right, bottom = left + int(width), top + int(height)
        if abs((left + right) / 2 - sx) <= 18 and 25 <= bottom - sy <= 60:
            matches.append((left - 8, top - 8, right + 8, bottom + 8))
    return matches[0] if len(matches) == 1 else None


def locate_store_dialog_in_frame(frame, *, source_box, expected_title, source_count, ocr_boxes):
    """Read the popup above the verified source card using the existing boxed OCR."""
    if getattr(frame, "shape", None) != (1080, 1920, 3):
        return None
    x0, _, x1, _ = source_box
    center = (x0 + x1) // 2
    left, top = max(0, center - 285), 360
    right, bottom = min(1920, center + 285), 900
    items = ocr_boxes(frame[top:bottom, left:right])
    rows = [([(x + left, y + top) for x, y in corners], value) for corners, value in items]
    return locate_store_dialog(rows, size=(1920, 1080), expected_title=expected_title, source_count=source_count)


def read_verified_dialog(
    frame, *, source_box, expected_title, source_count, ocr_boxes, ocr_line=None, evidence=None, wide_panel=False
):
    """Return exact control locations only when the complete popup bounds are known."""
    import numpy as np

    evidence = evidence if evidence is not None else ControlEvidence()
    evidence.reason = "弹窗帧或来源位置无效"
    if (
        not isinstance(frame, np.ndarray)
        or frame.shape != (1080, 1920, 3)
        or frame.dtype != np.uint8
        or frame.flags.writeable
        or not isinstance(source_box, tuple)
        or len(source_box) != 4
        or any(type(v) is not int for v in source_box)
    ):
        return None
    x1, y1, x2, y2 = source_box
    if not (259 <= x1 < x2 <= 1612 and 921 <= y1 < y2 <= 1029 and 45 <= x2 - x1 <= 135):
        return None
    if not expected_title or type(source_count) is not int or source_count < 1:
        return None
    if ocr_line is not None:
        center = (x1 + x2) // 2
        evidence.reason = "未定位存入标签"
        result = read_control_dialog(
            frame,
            left=max(0, center - 285),
            right=min(1920, center + 285),
            titles={expected_title},
            ocr_boxes=ocr_boxes,
            ocr_line=ocr_line,
            evidence=evidence,
            wide_panel=wide_panel,
        )
        if result is None:
            return None
        if result[0].quantity > source_count:
            evidence.reason = "弹窗数量超过已确认库存"
            return None
        layout, panel = result
    else:
        layout = locate_store_dialog_in_frame(
            frame, source_box=source_box, expected_title=expected_title, source_count=source_count, ocr_boxes=ocr_boxes
        )
        if layout is None:
            return None
        panel = measure_store_panel(frame, layout.store_point)
        if panel is None:
            return None
    left_px, t, r, b = panel
    if not panel_matches_source(panel, source_box):
        evidence.reason = "弹窗与已点击的来源卡位置不符"
        return None
    if not all(
        point is not None and left_px < point[0] < r and t < point[1] < b
        for point in (layout.min_point, layout.max_point, layout.quantity_point, layout.store_point)
    ):
        evidence.reason = "数量控件不在已测量的弹窗内"
        return None
    return layout, panel


def panel_matches_source(panel, source_box):
    """Use the same measured panel-to-card association as the passive check."""
    left, _, right, bottom = panel
    return bottom < source_box[1] and abs(left + right - source_box[0] - source_box[2]) <= 56
