# -*- coding: utf-8 -*-
"""Offline tests for oil.py. Run: python3 -m unittest -q scripts/test_oil.py"""
import datetime as dt, os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oil  # noqa: E402

CSV = """observation_date,DCOILBRENTEU
2026-10-29,94.10
2026-10-30,95.00
2026-11-02,94.00
2026-11-03,.
2026-11-30,90.00
2026-12-01,88.00
2026-12-02,86.00
"""


class Oil(unittest.TestCase):
    def test_parse_skips_holidays(self):
        rows = oil.parse_fred(CSV)
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[-1], (dt.date(2026, 12, 2), 86.0))

    def test_build(self):
        out = oil.build(oil.parse_fred(CSV))
        self.assertEqual(out["date"], "2026-12-02")
        self.assertEqual(out["brent"], 86.0)
        self.assertEqual(out["change"], -2.0)
        self.assertEqual(out["month_avg"], 87.0)
        self.assertEqual(out["prev_month_avg"], 92.0)
        self.assertEqual(out["trend"], "down")
        self.assertEqual(out["days"], 2)
        self.assertEqual(out["source"], "EIA")
        for k in ("date", "brent", "change", "month_avg", "prev_month_avg", "pct", "trend", "strength", "days", "history"):
            self.assertIn(k, out)   # the app's parser needs every one of these

    def test_cross_check(self):
        a = [(dt.date(2026, 12, 1), 88.0)]
        self.assertIsNone(oil.cross_check(a, [(dt.date(2026, 12, 1), 88.3)]))
        self.assertIsNotNone(oil.cross_check(a, [(dt.date(2026, 12, 1), 95.0)]))

    def test_insane_values_dropped(self):
        self.assertEqual(oil.sane([(dt.date(2026, 1, 1), -5.0), (dt.date(2026, 1, 2), 80.0)]), [(dt.date(2026, 1, 2), 80.0)])


if __name__ == "__main__":
    unittest.main()
