import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from btc_alerts import make_signal
from stats_90d import CONFIG, SIDES, evaluate, strategy_names, summarize, validate_daily


class DailyStatsTests(unittest.TestCase):
    def setUp(self):
        self.index = pd.date_range("2024-01-01", periods=92, tz="UTC")
        self.daily = pd.DataFrame({"open": 100., "close": 100., "high": 105., "low": 95.}, index=self.index)
        self.daily.loc[self.index[[0, 91]], ["close", "high", "low"]] = [150., 200., 30.]
        self.daily.loc[self.index[[4, 17]], "high"] = 130.
        self.daily.loc[self.index[2], "low"] = 75.
        self.daily.loc[self.index[90], "close"] = 103.
        self.buy = make_signal(self.index[0], "日线", "葛兰碧法则", "BUY_1", "买入", 150., "", ma=20)
        self.sell = make_signal(self.index[0], "日线", "均线交叉", "DEATH_CROSS", "卖出", 150., "", fast_ma=50, slow_ma=200)

    def test_windows_and_direction(self):
        buy = evaluate(self.daily, self.buy)
        sell = evaluate(self.daily, self.sell)
        self.assertEqual((buy["entry"], buy["last"], buy["days"], sell["days"]), (100., 103., 4, 2))
        self.assertAlmostEqual(buy["directional"], 0.03)
        self.assertAlmostEqual(sell["directional"], -0.03)
        self.assertAlmostEqual(buy["best"], 0.30)
        self.assertAlmostEqual(sell["risk"], 0.30)
        self.assertAlmostEqual(sell["best"], 0.25)
        self.assertAlmostEqual(buy["risk"], 0.25)
        self.assertTrue(buy["win"])
        self.assertFalse(sell["win"])

    def test_immature_and_flat(self):
        pending = evaluate(self.daily.iloc[:90], self.buy)
        full = evaluate(self.daily.iloc[:91], self.buy)
        self.assertNotIn("win", pending)
        self.assertEqual(summarize([pending, full], "买入", "示例")["rate"], 1)
        self.assertIsNone(summarize([pending], "买入", "示例")["rate"])
        self.assertIsNone(summarize([], "卖出", "示例")["best_ever"])
        self.daily.loc[self.index[90], "close"] = 100.
        self.assertFalse(evaluate(self.daily, self.buy)["win"])
        self.assertFalse(evaluate(self.daily, self.sell)["win"])

    def test_last_day_extreme_and_gap(self):
        self.daily.loc[self.index[90], ["low", "close"]] = [60., 65.]
        sell = evaluate(self.daily, self.sell)
        self.assertTrue(sell["win"])
        self.assertEqual(sell["days"], 90)
        with self.assertRaises(ValueError):
            validate_daily(self.daily.drop(self.index[8]), self.index[0], self.index[-1])

    def test_strategy_grid(self):
        self.assertEqual(CONFIG.ma_periods, (20, 50, 200))
        self.assertEqual(CONFIG.cross_pairs, ((20, 50), (20, 200), (50, 200)))
        self.assertEqual(len({name for side in SIDES for name in strategy_names(side)}), 30)


if __name__ == "__main__":
    unittest.main()
