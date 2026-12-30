import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from btc_alerts import Config, add_indicators, daily_to_weekly, detect_crosses, detect_granville


def base_frame(rows=12):
    index = pd.date_range("2024-01-01", periods=rows, freq="D", tz="UTC")
    return pd.DataFrame(
        {
            "open": np.full(rows, 100.0),
            "high": np.full(rows, 102.0),
            "low": np.full(rows, 98.0),
            "close": np.full(rows, 100.0),
            "volume": np.full(rows, 1.0),
        },
        index=index,
    )


def prepared_frame(config):
    frame = base_frame()
    frame = add_indicators(frame, config)
    frame["atr"] = 2.0
    return frame


class SignalTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(ma_periods=(3,), cross_pairs=(), trend_lookback=2, atr_period=2)

    def codes(self, frame):
        return {signal.signal for signal in detect_granville(frame, "日线", self.config)}

    def test_golden_and_death_cross(self):
        config = Config(ma_periods=(20, 50), cross_pairs=((20, 50),))
        frame = base_frame(4)
        frame["ma_20"] = [9.0, 11.0, 13.0, 8.0]
        frame["ma_50"] = [10.0, 10.0, 12.0, 10.0]
        signals = detect_crosses(frame, "日线", config)
        self.assertEqual([signal.signal for signal in signals], ["GOLDEN_CROSS", "DEATH_CROSS"])

    def test_default_config_uses_ma50_and_ma200_only(self):
        config = Config()
        self.assertEqual(config.ma_periods, (50, 200))
        self.assertEqual(config.cross_pairs, ((50, 200),))

    def test_granville_buy_1(self):
        frame = prepared_frame(self.config)
        frame.loc[frame.index[-4]:, "ma_3"] = [99.0, 99.0, 99.0, 101.0]
        frame.loc[frame.index[-4]:, "trend_3"] = [-0.01, 0.0, 0.0, 0.02]
        frame.iloc[-2, frame.columns.get_loc("close")] = 99.0
        frame.iloc[-1, frame.columns.get_loc("close")] = 102.0
        self.assertIn("BUY_1", self.codes(frame))

    def test_granville_buy_2(self):
        frame = prepared_frame(self.config)
        frame["ma_3"] = 100.0
        frame["trend_3"] = 0.01
        frame.iloc[-3, frame.columns.get_loc("close")] = 101.0
        frame.iloc[-2, frame.columns.get_loc("close")] = 99.0
        frame.iloc[-1, frame.columns.get_loc("close")] = 101.0
        self.assertIn("BUY_2", self.codes(frame))

    def test_granville_buy_3(self):
        frame = prepared_frame(self.config)
        frame["ma_3"] = 100.0
        frame["trend_3"] = 0.01
        frame.iloc[-2, frame.columns.get_loc("close")] = 103.0
        frame.iloc[-2, frame.columns.get_loc("low")] = 100.5
        frame.iloc[-1, frame.columns.get_loc("close")] = 104.0
        self.assertIn("BUY_3", self.codes(frame))

    def test_granville_buy_4_only_on_threshold_entry(self):
        frame = prepared_frame(self.config)
        frame["ma_3"] = 100.0
        frame.iloc[-2, frame.columns.get_loc("close")] = 97.0
        frame.iloc[-1, frame.columns.get_loc("close")] = 95.0
        frame["distance_3"] = frame["close"] - frame["ma_3"]
        signals = detect_granville(frame, "日线", self.config)
        buy_4 = [signal for signal in signals if signal.signal == "BUY_4"]
        self.assertEqual(len(buy_4), 1)
        self.assertEqual(buy_4[0].date, frame.index[-1].strftime("%Y-%m-%d"))

    def test_granville_sell_1(self):
        frame = prepared_frame(self.config)
        frame.loc[frame.index[-4]:, "ma_3"] = [101.0, 101.0, 101.0, 99.0]
        frame.loc[frame.index[-4]:, "trend_3"] = [0.01, 0.0, 0.0, -0.02]
        frame.iloc[-2, frame.columns.get_loc("close")] = 101.0
        frame.iloc[-1, frame.columns.get_loc("close")] = 98.0
        self.assertIn("SELL_1", self.codes(frame))

    def test_granville_sell_2(self):
        frame = prepared_frame(self.config)
        frame["ma_3"] = 100.0
        frame["trend_3"] = -0.01
        frame.iloc[-3, frame.columns.get_loc("close")] = 99.0
        frame.iloc[-2, frame.columns.get_loc("close")] = 101.0
        frame.iloc[-1, frame.columns.get_loc("close")] = 99.0
        self.assertIn("SELL_2", self.codes(frame))

    def test_granville_sell_3(self):
        frame = prepared_frame(self.config)
        frame["ma_3"] = 100.0
        frame["trend_3"] = -0.01
        frame.iloc[-2, frame.columns.get_loc("close")] = 97.0
        frame.iloc[-2, frame.columns.get_loc("high")] = 99.5
        frame.iloc[-1, frame.columns.get_loc("close")] = 96.0
        self.assertIn("SELL_3", self.codes(frame))

    def test_granville_sell_4(self):
        frame = prepared_frame(self.config)
        frame["ma_3"] = 100.0
        frame.iloc[-2, frame.columns.get_loc("close")] = 103.0
        frame.iloc[-1, frame.columns.get_loc("close")] = 105.0
        frame["distance_3"] = frame["close"] - frame["ma_3"]
        self.assertIn("SELL_4", self.codes(frame))

    def test_partial_week_is_excluded(self):
        daily = base_frame(10)
        weekly = daily_to_weekly(daily)
        self.assertTrue(all(weekly.index <= daily.index.max()))
        self.assertLess(len(weekly), 3)


if __name__ == "__main__":
    unittest.main()
