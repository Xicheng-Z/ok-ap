"""Conservative Chinese warehouse-screen gate for the 1920x1080 warehouse reader."""

import re
import unicodedata

# Calibrated in client coordinates; reuse ok-ap OCR's normalized ROI and frame API.
TITLE = tuple(v / s for v, s in zip((890, 273, 1036, 308), (1920, 1080, 1920, 1080), strict=False))
HINT = tuple(v / s for v, s in zip((633, 335, 1283, 366), (1920, 1080, 1920, 1080), strict=False))
HINT_TEXT = "奇波会按照种子仓库中的顺序依次种植"


def normalized(label):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", label or ""))


def is_warehouse(ocr, frame):
    if getattr(frame, "shape", None) != (1080, 1920, 3):
        return False
    try:
        titles = tuple(normalized(box.name) for box in ocr(*TITLE, frame=frame))
        if titles.count("种子仓库") != 1:
            return False
        hints = tuple(normalized(box.name) for box in ocr(*HINT, frame=frame))
        return sum(HINT_TEXT in text for text in hints) == 1
    except Exception:
        # OCR/transport failures are not page evidence.
        return False
