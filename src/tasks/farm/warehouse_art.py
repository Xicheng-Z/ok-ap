"""Existing warehouse artwork confirmations for incomplete shop-template matches.
Only the calibrated backpack strip is used. Never map an unidentified grade to zero.
"""

import cv2
import numpy as np

# Aggregated color-bin ratios of seed icons only. No screenshots or account values.
# fmt: off
REFERENCES = (
    (False, "wolf_pepper", (
        0.0668943, 0.9071536, 0.019573, 0.0017918, 0.0, 0.0, 0.0, 0.0009384, 0.0018629,
        0.0017859, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
    (False, "corn", (
        0, 0, 0, 0, 0.848537, 0.024335, 0.007398, 0.019107, 0.049476,
        0.03956, 0.011111, 0.000297, 0, 0.000177, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (False, "corn", (
        0, 0, 0, 0, 0.848537, 0.024335, 0.007398, 0.019107, 0.049476,
        0.03956, 0.011111, 0.000297, 0, 0.000177, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (False, "tomato", (
        0.415322, 0.036224, 0.005459, 0.00181, 0.001635, 0.000315, 0.002452, 0.004831, 0.030207,
        0.007621, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0.000142, 0.00071, 0.493274,
    )),
    (False, "tomato", (
        0.415322, 0.036224, 0.005459, 0.00181, 0.001635, 0.000315, 0.002452, 0.004831, 0.030207,
        0.007621, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0.000142, 0.00071, 0.493274,
    )),
    (False, "green", (
        0, 0.001623, 0.023229, 0.05937, 0.154429, 0.680296, 0.081053, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (False, "green", (
        0, 0.001623, 0.023229, 0.05937, 0.154429, 0.680296, 0.081053, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (False, "tomato", (
        0.416718, 0.033871, 0.005698, 0.002409, 0.002719, 0.002284, 0.002596, 0.008384, 0.029873,
        0.005318, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0.000282, 0, 0.000109, 0.000118, 0.489623,
    )),
    (False, "tomato", (
        0.416721, 0.034019, 0.005541, 0.002409, 0.002719, 0.002284, 0.002596, 0.008384, 0.029873,
        0.005318, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0.000282, 0, 0.000109, 0.000118, 0.489627,
    )),
    (False, "wheat", (
        0, 0.000774, 0.007945, 0.369473, 0.278429, 0.26139, 0.081989, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (False, "wheat", (
        0, 0.000774, 0.007945, 0.369478, 0.278796, 0.261017, 0.08199, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (False, "wheat", (
        0, 0.000774, 0.008234, 0.369189, 0.278796, 0.261017, 0.08199, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (False, "wheat", (
        0, 0.000774, 0.007945, 0.369466, 0.278432, 0.261393, 0.08199, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (True, "wheat", (
        0, 0.000388, 0.008761, 0.349447, 0.281852, 0.274071, 0.085482, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (True, "corn", (
        0, 0, 0, 0.00015, 0.848035, 0.028966, 0.006211, 0.012243, 0.052608,
        0.041366, 0.009892, 0.000273, 0.000256, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (True, "corn", (
        0, 0, 0.000124, 0.00015, 0.848982, 0.02943, 0.004947, 0.012541, 0.053973,
        0.040138, 0.009501, 0, 0, 0, 0.000213, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (True, "orange", (
        0, 0.2117, 0.447262, 0.187517, 0.030743, 0.002864, 0.002093, 0.103624, 0.013941,
        0.000256, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (True, "orange", (
        0, 0.208041, 0.451348, 0.186615, 0.030878, 0.001365, 0.004116, 0.103317, 0.013919,
        0.000401, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (True, "orange", (
        0, 0.207626, 0.452499, 0.183016, 0.032638, 0.001526, 0.002898, 0.103684, 0.015977,
        0.000137, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (True, "orange", (
        0, 0.214353, 0.438863, 0.191823, 0.032362, 0.000849, 0.00342, 0.101059, 0.017271,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
    (True, "round_yellow", (
        0, 0, 0.004464, 0.49326, 0.494563, 0.007713, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0,
    )),
)
# fmt: on


def identify(signature, backpack, references=REFERENCES):
    if signature is None or len(signature) != 36:
        return None
    scores = {}
    for bag, name, ref in references:
        if bag == backpack:
            score = sum(min(a, b) for a, b in zip(signature, ref, strict=True))
            scores[name] = max(scores.get(name, 0.0), score)
    ranked = sorted(scores, key=lambda name: -scores[name])
    if len(ranked) < 2 or scores[ranked[0]] < 0.90 or scores[ranked[0]] - scores[ranked[1]] < 0.15:
        return None
    return ranked[0]


def supports_warehouse_layout(frame):
    """Recognize only the two layouts verified against live warehouse frames."""
    h, w = frame.shape[:2]
    return bool(h and any(abs(w / h - ratio) <= 0.015 for ratio in (16 / 10, 16 / 9)))


def warehouse_box(frame, x0, y0, x1, y1):
    """Map 2560x1600 reference coordinates into the width-scaled, centered UI."""
    if not supports_warehouse_layout(frame):
        raise ValueError("unsupported frame layout")
    h, w = frame.shape[:2]
    scale = w / 2560
    shift_y = (h - 1600 * scale) / 2
    return (round(x0 * scale), round(y0 * scale + shift_y), round(x1 * scale), round(y1 * scale + shift_y))


def physical_crop(frame, x0, y0, x1, y1):
    left, top, right, bottom = warehouse_box(frame, x0, y0, x1, y1)
    return frame[top:bottom, left:right]


def icon_signature(frame, x, y, *, backpack):
    shift = 0 if backpack else 2
    crop = physical_crop(frame, x + shift, y - 64, x + 65 + shift, y - 12)
    if not crop.size:
        return None
    h, s, v = cv2.split(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV))
    mask = (s >= 90) & (v >= 95)
    if np.mean(mask) < 0.12:
        return None
    bins, _ = np.histogram(h[mask], bins=np.arange(0, 181, 5), weights=(s[mask].astype(float) / 255) ** 2)
    return tuple(bins / bins.sum())


# fmt: off
ADDITIONS = (
    (True, "green", (
        0.0, 0.0, 0.0008369, 0.0002789, 0.0008781, 0.0014331, 0.0028727, 0.1285402, 0.5790767,
        0.2804219, 0.0049651, 0.0006965, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
    (True, "green", (
        0.0, 0.0, 0.0009254, 0.0004857, 0.0004166, 0.00198, 0.0009506, 0.130967, 0.5838281,
        0.2772963, 0.0023973, 0.0007531, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
    (True, "candidate_pumpkin", (
        0.0, 0.0011408, 0.5188923, 0.3730791, 0.0352397, 0.003966, 0.0024768, 0.0075925, 0.0547871,
        0.0028257, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
    (True, "candidate_pumpkin", (
        0.0, 0.0013332, 0.5130884, 0.3838468, 0.0315778, 0.0040496, 0.0020925, 0.0054757, 0.0546831,
        0.0038528, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
    (True, "candidate_green_fruit", (
        0.0, 0.0016351, 0.0284889, 0.0547163, 0.1261939, 0.6841727, 0.1047931, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
    (True, "candidate_green_fruit", (
        0.0, 0.0025351, 0.0307355, 0.0554958, 0.1316585, 0.6878589, 0.0917161, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
    (True, "candidate_red_pod", (
        0.0620799, 0.9129764, 0.0179245, 0.0018805, 0.0002249, 0.0, 0.0, 0.0006307, 0.0024863,
        0.0017969, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
    (True, "candidate_red_pod", (
        0.0668943, 0.9071536, 0.019573, 0.0017918, 0.0, 0.0, 0.0, 0.0009384, 0.0018629,
        0.0017859, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
    (True, "candidate_red_pod", (
        0.0550753, 0.9213291, 0.0184352, 0.0015548, 0.0002251, 0.0, 0.0, 0.0005886, 0.001514,
        0.0012778, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
    (True, "candidate_red_pod", (
        0.0527283, 0.9227505, 0.0169214, 0.002313, 0.0002322, 0.0, 0.0, 0.0006259, 0.0026647,
        0.001764, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
    (True, "tomato", (
        0.437915, 0.0352704, 0.0047579, 0.0036725, 0.0001712, 0.0022515, 0.0025474, 0.0074692, 0.0346121,
        0.0039146, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0009294, 0.4664889,
    )),
    (True, "tomato", (
        0.4403877, 0.0310355, 0.0065954, 0.0033844, 0.0010492, 0.0003231, 0.0045157, 0.0060191, 0.0341804,
        0.0038302, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0010786, 0.4676007,
    )),
    (True, "candidate_watermelon", (
        0.0, 0.0, 0.0003796, 0.0, 0.0, 0.0, 0.0017459, 0.1504755, 0.6872216,
        0.1051529, 0.0449977, 0.0069564, 0.0020992, 0.0005569, 0.0004141, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
    (True, "candidate_watermelon", (
        0.0, 0.0, 0.0004637, 0.0, 0.0, 0.0, 0.0022992, 0.1462967, 0.6929031,
        0.1028535, 0.0471143, 0.0056868, 0.0008451, 0.0015376, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    )),
)
# fmt: on

# A colour family is not conclusive without an independent warehouse read.
# Preserve uncertainty when neither the icon nor the grade can be verified.
_VERIFIED_KINDS = {
    "candidate_red_pod": "wolf_pepper",
    "candidate_watermelon": "watermelon",
    "candidate_pumpkin": "golden_pumpkin",
    "candidate_green_fruit": "paipai",
}


def unranked_icon(frame, x, y, icon_scores):
    left, top, right, bottom = warehouse_box(frame, x + 2, y - 64, x + 73, y - 13)
    sample = frame[top:bottom, left:right]
    if sample.shape[0] < 35 or sample.shape[1] < 48 or sample.std() < 12:
        return None
    # Keep the three-pixel recoil margin on the same card, not on the whole strip.
    margin = 3
    if left < margin or right + margin > frame.shape[1]:
        return None
    search = frame[top:bottom, left - margin : right + margin]
    sample = cv2.resize(search, (53 + 2 * margin, 39), interpolation=cv2.INTER_LINEAR)
    # Compare every shop icon before restricting the winner to the two ungraded crops.
    scores = icon_scores(sample, trim=9)
    if len(scores) < 2:
        return None
    (score, icon), (runner, _) = scores[:2]
    if icon in ("flax", "cotton") and score >= 0.85 and score - runner >= 0.22:
        return icon
    return None


def corroborate(frame, center, tier, official, interior, icon_scores):
    x = round(center / 0.75)
    if tier is None:
        icon = unranked_icon(frame, x, 1407, icon_scores)
        if icon and official in (None, icon):
            return icon, 0
        return official, None
    if official is not None:
        return official, tier
    key = identify(icon_signature(frame, x, 1407, backpack=True), True, REFERENCES + ADDITIONS)
    key = _VERIFIED_KINDS.get(key, key)
    if key == "round_yellow":
        # A legacy colour family alone cannot establish an official shop ID.
        return ("potato" if interior() == "potato" else None), tier
    return {
        "golden_pumpkin": "pumpkin",
        "wolf_pepper": "pepper",
        "watermelon": "melon",
        "paipai": "pie",
        "tomato": "tomato",
        "wheat": "wheat",
        "corn": "corn",
    }.get(key), tier
