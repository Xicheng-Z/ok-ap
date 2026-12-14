import unittest

from src.tasks.farm.category_plan import CategoryPreset, preview_scanned_quantities


class QuantityPolicy(unittest.TestCase):
    def test_mix_uses_larger_stack_first_when_no_grade_can_fill(self):
        preset = CategoryPreset("玉米", ("玉米类",))
        plan = preview_scanned_quantities(
            preset,
            {"玉米类": 100},
            (("corn:4", 1), ("corn:3", 99)),
        )
        self.assertEqual(
            [(row.position, row.primary) for row in plan.source_cards],
            [(2, 99), (1, 1)],
        )

    def test_substitute_prefers_one_grade_that_can_fill_the_shortage(self):
        preset = CategoryPreset("月麻", ("月麻",))
        plan = preview_scanned_quantities(
            preset,
            {"月麻": 100},
            (("corn:4", 1), ("corn:3", 100)),
            ("玉米类",),
        )
        self.assertEqual([(row.seed.stars, row.count) for row in plan.fallback], [(3, 100)])
        self.assertEqual(plan.minimum_target_slots, 1)

    def test_larger_stack_beats_higher_grade_even_when_both_can_fill(self):
        preset = CategoryPreset("玉米", ("玉米类",))
        plan = preview_scanned_quantities(
            preset,
            {"玉米类": 100},
            (("corn:3", 120), ("corn:4", 80), ("corn:4", 20)),
        )
        self.assertEqual([(row.position, row.primary) for row in plan.source_cards], [(1, 100)])

    def test_equal_mixed_stacks_keep_higher_grade_first(self):
        preset = CategoryPreset("玉米", ("玉米类",))
        plan = preview_scanned_quantities(
            preset,
            {"玉米类": 100},
            (("corn:2", 60), ("corn:3", 60)),
        )
        self.assertEqual([(row.position, row.primary) for row in plan.source_cards], [(2, 60), (1, 40)])


class TierSlotCapTests(unittest.TestCase):
    def test_three_tiers_shared_by_primary_and_fallback(self):
        from src.tasks.farm.category_plan import QUANTITY_LABELS, CategoryPreset, preview_scanned_quantities

        tomato, corn = QUANTITY_LABELS["tomato"], QUANTITY_LABELS["corn"]
        p = CategoryPreset("test", (tomato, corn), ((tomato, 60), (corn, 60)))
        rows = (("tomato:1", 25), ("tomato:4", 9), ("tomato:2", 9), ("tomato:5", 4), ("tomato:3", 4), ("corn:1", 100))
        plan = preview_scanned_quantities(p, p.resolve_demand(), rows, (tomato, corn))
        self.assertEqual([row.seed.stars for row in plan.selected if row.seed.name == tomato], [1, 4, 2])
        self.assertEqual(sum(row.count for row in plan.fallback if row.seed.name == tomato), 0)
        self.assertEqual(sum(row.count for row in plan.fallback if row.seed.name == corn), 17)

    def test_fallback_can_add_tiers_up_to_three_not_more(self):
        from src.tasks.farm.category_plan import QUANTITY_LABELS, CategoryPreset, preview_scanned_quantities

        tomato, corn = QUANTITY_LABELS["tomato"], QUANTITY_LABELS["corn"]
        p = CategoryPreset("test", (tomato, corn), ((tomato, 5), (corn, 60)))
        rows = (("tomato:1", 25), ("tomato:4", 9), ("tomato:2", 9), ("tomato:5", 4), ("tomato:3", 4))
        plan = preview_scanned_quantities(p, p.resolve_demand(), rows, (tomato,))
        self.assertEqual({row.seed.stars for row in plan.selected + plan.fallback}, {1, 2, 4})
        self.assertEqual(plan.remaining_deficit, 22)
