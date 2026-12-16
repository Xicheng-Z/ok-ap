import json
from copy import deepcopy
from dataclasses import replace
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

from src.tasks.farm.category_plan import (
    TASK, QUANTITY_LABELS, CategoryPreset, CategoryStore, preview_scanned_quantities,
)
from src.tasks.farm.local_seed_presets import LOCAL_SCOPE, local_category_store
from src.tasks.farm.seed_categories import DEFAULT_PRIORITY
from src.tasks.farm.seed_priority_draft import PriorityDraft


class PresetCoreTest(unittest.TestCase):
    def setUp(self):
        self.data = {
            "account_registry": {"first": {"username": "Fixture 1"}, "second": {"username": "Fixture 2"}},
            "accounts": {},
        }

        def update(change):
            self.data = change(deepcopy(self.data))

        self.store = CategoryStore(lambda: deepcopy(self.data), update)
        self.tomato, self.corn = (QUANTITY_LABELS[k] for k in ("tomato", "corn"))
        self.preset = CategoryPreset("Fixture", (self.tomato,), ((self.tomato, 100),), DEFAULT_PRIORITY)

    def test_five_slots_rename_and_optimistic_save(self):
        self.assertEqual(self.store.load("first").presets, (None,) * 5)
        self.store.save_slot("first", 5, self.preset, expected=None)
        old = self.store.load("first").presets[4]
        renamed = replace(old, name="Renamed")
        self.store.save_slot("first", 5, renamed, expected=old)
        with self.assertRaises(ValueError):
            self.store.save_slot("first", 5, None, expected=old)
        self.assertEqual(self.store.load("first").presets, (None,) * 4 + (renamed,))
        self.assertEqual(self.store.load("second").presets, (None,) * 5)
        with self.assertRaises(ValueError):
            self.store.save_slot("first", 6, renamed, expected=None)

    def test_legacy_record_extra_fields_and_corrupt_data_are_preserved(self):
        self.store.save_slot("first", 1, self.preset, expected=None)
        fields = self.data["accounts"]["first"][TASK]
        records = json.loads(fields[self.store.field])
        records[0]["future_field"] = {"sentinel": True}
        fields[self.store.field] = json.dumps(records)
        self.store.save_slot("first", 1, replace(self.preset, name="New"), expected=self.preset)
        fields = self.data["accounts"]["first"][TASK]
        self.assertEqual(json.loads(fields[self.store.field])[0]["future_field"], {"sentinel": True})
        fields[self.store.field] = "{broken"
        with self.assertRaises(ValueError):
            self.store.save_slot("first", 2, self.preset, expected=None)
        self.assertEqual(self.data["accounts"]["first"][TASK][self.store.field], "{broken")

    def test_defaults_and_explicit_priority_opt_out(self):
        self.assertEqual(self.store.load_priority("first"), DEFAULT_PRIORITY)
        draft = PriorityDraft("first", DEFAULT_PRIORITY)
        draft.order = ()
        with self.assertRaises(ValueError):
            draft.commit(self.store, "second")
        draft.commit(self.store, "first")
        self.assertEqual(self.store.load_for_preview("first")[1], ())
        self.assertEqual(self.store.load_priority("second"), DEFAULT_PRIORITY)
        with self.assertRaises(ValueError):
            self.store.save_priority("first", DEFAULT_PRIORITY, expected=DEFAULT_PRIORITY)

    def test_zero_is_omitted_and_max_uses_largest_confirmed_grade(self):
        pref = CategoryPreset("Max", (self.tomato,), ((self.tomato, 100),), DEFAULT_PRIORITY, (), (self.tomato,))
        self.assertEqual(pref.resolve_demand(), {})
        stock = (("tomato:2", 45), ("tomato:4", 50), ("corn:5", 200))
        plan = preview_scanned_quantities(pref, {}, stock, (self.corn,))
        self.assertEqual([(s.seed.stars, s.count) for s in plan.selected], [(4, 50)])
        self.assertTrue(plan.source_cards[0].use_max)
        self.assertFalse(plan.fallback)

    def test_local_store_roundtrip_does_not_repair_corrupt_file(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.json"
            store = local_category_store(path)
            store.save_slot(LOCAL_SCOPE, 1, self.preset, expected=None)
            self.assertEqual(local_category_store(path).load(LOCAL_SCOPE).presets[0], self.preset)
            path.write_text("{broken", encoding="utf-8")
            with self.assertRaises(ValueError):
                store.save_slot(LOCAL_SCOPE, 1, None, expected=self.preset)
            self.assertEqual(path.read_text(encoding="utf-8"), "{broken")


if __name__ == "__main__":
    unittest.main()
