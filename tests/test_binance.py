import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from btc_alerts import fetch_binance_daily


def kline(timestamp: pd.Timestamp, close: float) -> list:
    return [
        int(timestamp.timestamp() * 1000),
        str(close - 1),
        str(close + 1),
        str(close - 2),
        str(close),
        "12.5",
    ]


def response(rows: list) -> MagicMock:
    result = MagicMock()
    result.json.return_value = rows
    return result


class BinanceTests(unittest.TestCase):
    def test_daily_klines_are_converted_to_utc_ohlcv(self):
        index = pd.date_range("2024-01-01", periods=2, freq="D", tz="UTC")
        rows = [kline(timestamp, 100.0 + offset) for offset, timestamp in enumerate(index)]
        with patch("btc_alerts.requests.get", return_value=response(rows)) as get:
            daily = fetch_binance_daily("BTCUSDT", index[0])
        self.assertTrue(daily.index.equals(index))
        self.assertEqual(daily.close.tolist(), [100.0, 101.0])
        params = get.call_args.kwargs["params"]
        self.assertEqual(params["symbol"], "BTCUSDT")
        self.assertEqual(params["interval"], "1d")
        self.assertEqual(params["limit"], 1000)
        self.assertEqual(params["startTime"], int(index[0].timestamp() * 1000))

    def test_requests_additional_pages_after_1000_rows(self):
        index = pd.date_range("2020-01-01", periods=1001, freq="D", tz="UTC")
        rows = [kline(timestamp, 100.0 + offset) for offset, timestamp in enumerate(index)]
        with patch("btc_alerts.requests.get", side_effect=[response(rows[:1000]), response(rows[1000:])]) as get:
            daily = fetch_binance_daily("BTCUSDT", index[0])
        self.assertEqual(len(daily), 1001)
        self.assertEqual(get.call_count, 2)
        second_start = get.call_args_list[1].kwargs["params"]["startTime"]
        self.assertEqual(second_start, int(index[1000].timestamp() * 1000))

    def test_excludes_unclosed_day_and_respects_historical_cutoff(self):
        today = pd.Timestamp.now(tz="UTC").normalize()
        index = pd.date_range(end=today, periods=3, freq="D")
        rows = [kline(timestamp, 100.0 + offset) for offset, timestamp in enumerate(index)]
        with patch("btc_alerts.requests.get", return_value=response(rows)) as get:
            daily = fetch_binance_daily("BTCUSDT", index[0])
            self.assertTrue(daily.index.equals(index[:2]))
            self.assertEqual(get.call_args.kwargs["params"]["endTime"], rows[2][0] - 1)
            history = fetch_binance_daily("BTCUSDT", index[0], end_exclusive=index[1])
            self.assertTrue(history.index.equals(index[:1]))
            self.assertEqual(get.call_args.kwargs["params"]["endTime"], rows[1][0] - 1)

    def test_malformed_kline_is_retried(self):
        start = pd.Timestamp("2024-01-01", tz="UTC")
        batches = [response([[0]]), response([kline(start, 100.0)])]
        with patch("btc_alerts.requests.get", side_effect=batches), patch("btc_alerts.time.sleep"):
            daily = fetch_binance_daily("BTCUSDT", start)
        self.assertEqual(daily.close.tolist(), [100.0])

    def test_empty_response_is_an_error(self):
        with patch("btc_alerts.requests.get", return_value=response([])):
            with self.assertRaisesRegex(RuntimeError, "没有返回行情数据"):
                fetch_binance_daily("BTCUSDT", pd.Timestamp("2024-01-01", tz="UTC"))


if __name__ == "__main__":
    unittest.main()
