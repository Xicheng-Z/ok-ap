"""New pure planning invariants for authorized offline E source comparison."""
from unittest import TestCase

from src.tasks.farm.category_plan import CategoryPreset, QUANTITY_LABELS
from src.tasks.farm.preset_fill import compile_fill, vacancy_candidates
from src.tasks.farm.seed_categories import DEFAULT_PRIORITY
from src.tasks.farm.seed_presets import Seed, Stack
from src.tasks.farm.warehouse_store_readback import OneStackObservation, StoreReceipt

P = QUANTITY_LABELS
PRIORITY = tuple(P[k] for k in DEFAULT_PRIORITY)
SCOPE = (60, 122)


def member(key, stars, number):
    return Stack(Seed(P[key], stars), number)


def preset(amounts, *, max_kinds=()):
    # Same persisted model as the modern 12-row Qt editor: numeric 0 is
    # deliberately absent from kinds/amounts, not converted to fallback-only.
    primary = tuple(P[k] for k, amount in amounts if amount or k in max_kinds)
    numeric = tuple((P[k], amount) for k, amount in amounts if amount and k not in max_kinds)
    return CategoryPreset("fixture", primary, numeric, row_order=DEFAULT_PRIORITY,
                          max_crops=tuple(P[k] for k in max_kinds))


def observation(stock, pending=None):
    return OneStackObservation(SCOPE, 90_000_000, tuple(stock), (None,) * 12 if pending is None else pending)


class PlannerInvariants(TestCase):
    def test_saved_zero_never_receives_quota_or_reserve(self):
        p = preset((("pepper", 100), ("wheat", 0)))
        stocks = (member("wheat", 1, 500),)
        self.assertNotIn(P["wheat"], p.kinds)
        self.assertNotIn(P["wheat"], p.ordered_priority(PRIORITY))
        d = compile_fill(observation(stocks), p, PRIORITY)
        self.assertEqual(d.moves, ())
        self.assertEqual(d.preview.remaining_deficit, 100)
        self.assertEqual(tuple(vacancy_candidates(stocks, d, p, PRIORITY, receipts=())), ())

    def test_three_grades_across_quota_and_optional_fill(self):
        p = preset((("corn", 100),))
        stocks = tuple(member("corn", tier, 20-tier) for tier in range(1, 6))
        d = compile_fill(observation(stocks), p, PRIORITY)
        selected = [m.source.seed.stars for m in d.moves]
        self.assertEqual(selected, [1, 2, 3])
        receipts = tuple(StoreReceipt(i, Stack(m.source.seed, m.amount), 100+i)
                         for i, m in enumerate(d.moves, 1))
        self.assertEqual(tuple(vacancy_candidates(stocks, d, p, PRIORITY, receipts=receipts)), ())

    def test_admit_primary_slots_before_grouping_fallback(self):
        p = preset((("tomato", 60), ("wheat", 100)))
        stocks = (member("tomato", 1, 60), member("wheat", 2, 60), member("tomato", 3, 50))
        d = compile_fill(observation(stocks), p, PRIORITY)
        self.assertEqual([(m.slot, m.source.seed.name, m.source.seed.stars) for m in d.moves],
                         [(1, P["tomato"], 1), (2, P["tomato"], 3), (3, P["wheat"], 2)])
        left_two = (member("carrot", 1, 2),) * 10 + (None, None)
        limited = compile_fill(observation(stocks, left_two), p, PRIORITY)
        self.assertEqual([(m.slot, m.source.seed.name, m.source.seed.stars) for m in limited.moves],
                         [(11, P["tomato"], 1), (12, P["wheat"], 2)])
        self.assertEqual(tuple(m.source.seed.stars for m in limited.omitted), (3,))

    def test_max_selects_unique_highest_grade_on_tie_no_reserve(self):
        p = preset((("tomato", 100),), max_kinds=("tomato",))
        stocks = (member("tomato", 2, 120), member("tomato", 4, 120))
        d = compile_fill(observation(stocks), p, PRIORITY)
        [(source, amount, is_max)] = [(m.source, m.amount, m.use_max) for m in d.moves]
        self.assertEqual((source, amount, is_max), (stocks[1], 120, True))
        self.assertEqual(tuple(vacancy_candidates(stocks, d, p, PRIORITY, receipts=())), ())

    def test_max_does_not_downgrade_ambiguous_winning_grade(self):
        p = preset((("tomato", 100), ("wheat", 100)), max_kinds=("tomato",))
        stocks = (member("tomato", 4, 60), member("tomato", 4, 60), member("tomato", 2, 115),
                  member("wheat", 2, 150))
        d = compile_fill(observation(stocks), p, PRIORITY)
        self.assertEqual(tuple(m.source.seed.name for m in d.moves), (P["wheat"],))
        self.assertEqual(tuple((m.source.seed.stars,m.use_max) for m in d.ambiguous), ((4,True),(4,True)))

    def test_optional_vacancy_order_after_primary_and_skips_split(self):
        p = preset((("corn", 100), ("wheat", 100)))
        stocks = (member("wheat", 1, 150), member("wheat", 2, 25),
                  member("wheat", 3, 40), member("wheat", 3, 30),
                  member("corn", 1, 120), member("corn", 4, 21))
        d = compile_fill(observation(stocks), p, PRIORITY)
        self.assertEqual(tuple(m.source.seed.name for m in d.moves), (P["corn"],P["wheat"]))
        tried = tuple(StoreReceipt(i, Stack(m.source.seed,m.amount), 100+i)
                      for i,m in enumerate(d.moves,1))
        self.assertEqual([(m.source.seed.name,m.source.seed.stars,m.amount)
                          for m in vacancy_candidates(stocks,d,p,PRIORITY,receipts=tried)],
                         [(P["wheat"],2,25),(P["corn"],4,21)])
