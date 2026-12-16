"""Read only the already-visible pending seed grid with official templates."""

from .warehouse_page_reader import WarehousePageReader


class WarehousePendingReader(WarehousePageReader):
    pending_feature = None

    def classify_pending_icon(self, crop, *, wheat_colour, pepper_colour=False):
        """Use the same official assets; reserve corroborated exceptions for this grid."""
        best, runner = self._icon_scores(crop, 0)[:2]
        score, name = best
        lead = score - runner[0]
        if score >= 0.85 and lead >= 0.08:
            return name
        if name == "pepper" and pepper_colour is True and score >= 0.80 and lead >= 0.16:
            # The calibrated pending wolf-pepper signature must independently
            # win (.90, lead .15). Never infer the kind from red alone.
            return name
        if name == "wheat" and wheat_colour is True and score >= 0.82 and lead >= 0.22:
            return name
        if (name == "potato" and score >= 0.82 and lead >= 0.30) or (
            name == "wheat" and wheat_colour is True and score >= 0.77 and lead >= 0.25
        ):
            # Grid sprites can have a different pouch/background. Only these
            # two official assets can use the second, center-only match here.
            inner, second = self._icon_scores(crop, 9)[:2]
            threshold, margin = (0.92, 0.20) if name == "potato" else (0.81, 0.14)
            if inner[1] == name and inner[0] >= threshold and inner[0] - second[0] >= margin:
                return name
        if name == "corn" and score >= 0.82 and lead >= 0.30:
            # The pending-grid corn sprite differs slightly from the shop
            # reference. Require agreement from its independent interior crop.
            inner, second = self._icon_scores(crop, 9)[:2]
            if inner[1] == name and inner[0] >= 0.86 and inner[0] - second[0] >= 0.18:
                return name
        if name in ("flax", "cotton") and score >= 0.69 and lead >= 0.28:
            inner, second = self._icon_scores(crop, 9)[:2]
            if inner[1] == name and inner[0] >= 0.81 and inner[0] - second[0] >= 0.14:
                return name
        return None
