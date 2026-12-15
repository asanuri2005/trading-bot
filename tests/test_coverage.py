"""The offline IEX coverage diagnostic uses the same cutoff rule as the signal."""
import unittest



class CoverageTests(unittest.TestCase):
    def test_normal_and_early_cutoffs_separate_missing_and_stale(self):
        from quote_coverage import measure
        rows = [
            dict(date="2026-08-10", open="09:30", close="16:00",
                 trades={s: dict(t="2026-08-10T15:25:00-04:00", p=20) for s in "ABC"}),
            dict(date="2026-08-11", open="09:30", close="13:00",
                 trades={"A": dict(t="2026-08-11T12:40:00-04:00", p=20),
                         "B": dict(t="2026-08-11T12:24:00-04:00", p=20), "C": None})]
        result = measure(rows, list("ABC"))
        self.assertEqual(result["sessions"], 2)
        self.assertEqual(result["quote_fallback_fraction"], .5)
        self.assertEqual(result["unusable_by_symbol"], {"B": 1, "C": 1})
        self.assertEqual(result["missing"], 1)
        self.assertEqual(result["stale"], 1)
        with self.assertRaises(ValueError):
            measure(rows + [rows[0]], list("ABC"))
        with self.assertRaises(ValueError):
            measure(rows, list("ABCD"))
        rows[1]["trades"]["B"]["t"] = "2026-08-11T12:40:01-04:00"
        with self.assertRaises(ValueError):
            measure(rows, list("ABC"))
