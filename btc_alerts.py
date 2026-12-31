#!/usr/bin/env python3
"""BTC 日线/周线均线交叉与葛兰碧法则提醒工具。"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from typing import Iterable

import pandas as pd
import requests


DEFAULT_SYMBOL = "BTCUSDT"
BINANCE_KLINES_URL = "https://data-api.binance.vision/api/v3/klines"


@dataclass(frozen=True)
class Config:
    ma_periods: tuple[int, ...] = (50, 200)
    cross_pairs: tuple[tuple[int, int], ...] = ((50, 200),)
    trend_lookback: int = 3
    flat_tolerance: float = 0.001
    recovery_bars: int = 5
    near_tolerance: float = 0.01
    atr_period: int = 14
    extreme_atr: float = 2.0


@dataclass(frozen=True)
class Signal:
    date: str
    timeframe: str
    category: str
    signal: str
    direction: str
    ma: int | None
    fast_ma: int | None
    slow_ma: int | None
    close: float
    ma_value: float | None
    detail: str

    @property
    def key(self) -> str:
        return "|".join(
            str(value)
            for value in (
                self.date,
                self.timeframe,
                self.signal,
                self.ma,
                self.fast_ma,
                self.slow_ma,
            )
        )


def fetch_binance_daily(
    symbol: str, start: pd.Timestamp, timeout: int = 30, *, end_exclusive: pd.Timestamp | None = None
) -> pd.DataFrame:
    start = pd.Timestamp(start)
    start = start.tz_localize("UTC") if start.tzinfo is None else start.tz_convert("UTC")
    end = pd.Timestamp.now(tz="UTC").normalize()
    if end_exclusive is not None:
        end = min(end, pd.to_datetime(end_exclusive, utc=True).normalize())
    cursor_ms = int(start.normalize().timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)
    headers = {"User-Agent": "Mozilla/5.0 (compatible; BTC-MA-Alerts/1.0)"}
    rows = []
    while cursor_ms < end_ms:
        params = {
            "symbol": symbol,
            "interval": "1d",
            "startTime": cursor_ms,
            "endTime": end_ms - 1,
            "limit": 1000,
        }
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = requests.get(BINANCE_KLINES_URL, params=params, headers=headers, timeout=timeout)
                response.raise_for_status()
                batch = response.json()
                if not isinstance(batch, list):
                    raise RuntimeError(f"币安返回异常：{batch}")
                if any(not isinstance(row, list) or len(row) < 6 or not isinstance(row[0], int) for row in batch):
                    raise RuntimeError("币安返回的 K 线格式异常")
                break
            except (requests.RequestException, TypeError, ValueError, RuntimeError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(2**attempt)
        else:
            raise RuntimeError(f"获取币安行情失败：{last_error}")
        if not batch:
            break
        rows.extend(batch)
        next_cursor_ms = int(batch[-1][0]) + 86_400_000
        if next_cursor_ms <= cursor_ms:
            raise RuntimeError("币安返回了无效的 K 线时间戳")
        cursor_ms = next_cursor_ms
        if len(batch) < 1000:
            break
    if not rows:
        raise RuntimeError("币安没有返回行情数据")
    frame = pd.DataFrame(
        {
            "date": pd.to_datetime([row[0] for row in rows], unit="ms", utc=True),
            "open": [row[1] for row in rows],
            "high": [row[2] for row in rows],
            "low": [row[3] for row in rows],
            "close": [row[4] for row in rows],
            "volume": [row[5] for row in rows],
        }
    )
    daily = clean_ohlcv(frame)
    return daily[daily.index < end]


def require_latest_daily(daily: pd.DataFrame, today: pd.Timestamp) -> None:
    expected = today - timedelta(days=1)
    if daily.empty or daily.index[-1] != expected:
        actual = "无数据" if daily.empty else daily.index[-1].date().isoformat()
        raise RuntimeError(f"币安行情未更新到最新已收盘日线：expected={expected.date()} actual={actual}")


def clean_ohlcv(frame: pd.DataFrame) -> pd.DataFrame:
    required = ["date", "open", "high", "low", "close", "volume"]
    missing = set(required) - set(frame.columns)
    if missing:
        raise ValueError(f"CSV 缺少字段：{', '.join(sorted(missing))}")
    clean = frame[required].copy()
    clean["date"] = pd.to_datetime(clean["date"], utc=True)
    for column in required[1:]:
        clean[column] = pd.to_numeric(clean[column], errors="coerce")
    clean = clean.dropna(subset=["open", "high", "low", "close"])
    clean = clean.drop_duplicates(subset="date", keep="last").sort_values("date")
    clean = clean.set_index("date")
    now = pd.Timestamp.now(tz="UTC").normalize()
    return clean[clean.index < now]


def daily_to_weekly(daily: pd.DataFrame) -> pd.DataFrame:
    weekly = daily.resample("W-SUN", label="right", closed="right").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    weekly = weekly.dropna(subset=["open", "high", "low", "close"])
    if daily.empty:
        return weekly
    return weekly[weekly.index <= daily.index.max()]


def add_indicators(frame: pd.DataFrame, config: Config) -> pd.DataFrame:
    result = frame.copy()
    close = result["close"]
    previous_close = close.shift(1)
    true_range = pd.concat(
        [
            result["high"] - result["low"],
            (result["high"] - previous_close).abs(),
            (result["low"] - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    result["atr"] = true_range.ewm(
        alpha=1 / config.atr_period,
        adjust=False,
        min_periods=config.atr_period,
    ).mean()
    for period in config.ma_periods:
        ma = close.rolling(period, min_periods=period).mean()
        result[f"ma_{period}"] = ma
        result[f"trend_{period}"] = (ma - ma.shift(config.trend_lookback)) / ma.shift(
            config.trend_lookback
        ).abs()
        result[f"distance_{period}"] = close - ma
    return result


def make_signal(
    timestamp: pd.Timestamp,
    timeframe: str,
    category: str,
    code: str,
    direction: str,
    close: float,
    detail: str,
    ma: int | None = None,
    fast_ma: int | None = None,
    slow_ma: int | None = None,
    ma_value: float | None = None,
) -> Signal:
    return Signal(
        date=timestamp.strftime("%Y-%m-%d"),
        timeframe=timeframe,
        category=category,
        signal=code,
        direction=direction,
        ma=ma,
        fast_ma=fast_ma,
        slow_ma=slow_ma,
        close=round(float(close), 8),
        ma_value=None if ma_value is None or pd.isna(ma_value) else round(float(ma_value), 8),
        detail=detail,
    )


def detect_crosses(frame: pd.DataFrame, timeframe: str, config: Config) -> list[Signal]:
    signals: list[Signal] = []
    close = frame["close"]
    for fast, slow in config.cross_pairs:
        fast_ma = frame[f"ma_{fast}"]
        slow_ma = frame[f"ma_{slow}"]
        golden = (fast_ma > slow_ma) & (fast_ma.shift(1) <= slow_ma.shift(1))
        death = (fast_ma < slow_ma) & (fast_ma.shift(1) >= slow_ma.shift(1))
        for condition, code, name, direction in (
            (golden, "GOLDEN_CROSS", "金叉", "买入"),
            (death, "DEATH_CROSS", "死叉", "卖出"),
        ):
            for timestamp in frame.index[condition.fillna(False)]:
                signals.append(
                    make_signal(
                        timestamp,
                        timeframe,
                        "均线交叉",
                        code,
                        direction,
                        close.loc[timestamp],
                        f"MA{fast} 上穿 MA{slow}"
                        if code == "GOLDEN_CROSS"
                        else f"MA{fast} 下穿 MA{slow}",
                        fast_ma=fast,
                        slow_ma=slow,
                        ma_value=fast_ma.loc[timestamp],
                    )
                )
    return signals


def detect_granville(frame: pd.DataFrame, timeframe: str, config: Config) -> list[Signal]:
    signals: list[Signal] = []
    close = frame["close"]
    high = frame["high"]
    low = frame["low"]
    names = {
        "BUY_1": "买入点1：均线转升，价格向上突破",
        "BUY_2": "买入点2：上升均线假跌破后收复",
        "BUY_3": "买入点3：回踩上升均线获支撑",
        "BUY_4": "买入点4：价格向下严重偏离均线",
        "SELL_1": "卖出点1：均线转跌，价格向下突破",
        "SELL_2": "卖出点2：下降均线假突破后失守",
        "SELL_3": "卖出点3：反抽下降均线遇压力",
        "SELL_4": "卖出点4：价格向上严重偏离均线",
    }
    for period in config.ma_periods:
        ma = frame[f"ma_{period}"]
        trend = frame[f"trend_{period}"]
        distance = frame[f"distance_{period}"]
        atr = frame["atr"]
        ma_up = trend > config.flat_tolerance
        ma_down = trend < -config.flat_tolerance
        cross_up = (close > ma) & (close.shift(1) <= ma.shift(1))
        cross_down = (close < ma) & (close.shift(1) >= ma.shift(1))
        recent_down_cross = cross_down.shift(1).rolling(config.recovery_bars).max().fillna(0).astype(bool)
        recent_up_cross = cross_up.shift(1).rolling(config.recovery_bars).max().fillna(0).astype(bool)
        previous_ma = ma.shift(1)
        previous_close = close.shift(1)
        near_support = (
            (low.shift(1) >= previous_ma)
            & (low.shift(1) <= previous_ma * (1 + config.near_tolerance))
            & (previous_close > previous_ma)
        )
        near_resistance = (
            (high.shift(1) <= previous_ma)
            & (high.shift(1) >= previous_ma * (1 - config.near_tolerance))
            & (previous_close < previous_ma)
        )
        lower_extreme = -config.extreme_atr * atr
        upper_extreme = config.extreme_atr * atr
        conditions = {
            "BUY_1": cross_up & ma_up & (trend.shift(1) <= config.flat_tolerance),
            "BUY_2": cross_up & ma_up & recent_down_cross,
            "BUY_3": ma_up & (close > ma) & (close > previous_close) & near_support,
            "BUY_4": (distance <= lower_extreme) & (distance.shift(1) > lower_extreme.shift(1)),
            "SELL_1": cross_down & ma_down & (trend.shift(1) >= -config.flat_tolerance),
            "SELL_2": cross_down & ma_down & recent_up_cross,
            "SELL_3": ma_down & (close < ma) & (close < previous_close) & near_resistance,
            "SELL_4": (distance >= upper_extreme) & (distance.shift(1) < upper_extreme.shift(1)),
        }
        for code, condition in conditions.items():
            direction = "买入" if code.startswith("BUY") else "卖出"
            for timestamp in frame.index[condition.fillna(False)]:
                signals.append(
                    make_signal(
                        timestamp,
                        timeframe,
                        "葛兰碧法则",
                        code,
                        direction,
                        close.loc[timestamp],
                        f"MA{period}；{names[code]}",
                        ma=period,
                        ma_value=ma.loc[timestamp],
                    )
                )
    return signals


def detect_signals(frame: pd.DataFrame, timeframe: str, config: Config) -> list[Signal]:
    return detect_crosses(frame, timeframe, config) + detect_granville(frame, timeframe, config)


def signal_rows(signals: Iterable[Signal]) -> list[dict]:
    return [asdict(signal) for signal in signals]


def save_outputs(
    output_dir: Path,
    symbol: str,
    daily: pd.DataFrame,
    weekly: pd.DataFrame,
    signals: list[Signal],
    latest: list[Signal],
    config: Config,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    prefix = symbol.lower().replace("-", "_").replace("/", "_")
    daily.to_csv(output_dir / f"{prefix}_daily.csv", index_label="date", encoding="utf-8-sig")
    weekly.to_csv(output_dir / f"{prefix}_weekly.csv", index_label="date", encoding="utf-8-sig")
    fields = list(asdict(signals[0]).keys()) if signals else list(Signal.__dataclass_fields__)
    pd.DataFrame(signal_rows(signals), columns=fields).to_csv(
        output_dir / "signal_history.csv", index=False, encoding="utf-8-sig"
    )
    pd.DataFrame(signal_rows(latest), columns=fields).to_csv(
        output_dir / "latest_alerts.csv", index=False, encoding="utf-8-sig"
    )
    latest_by_timeframe = {}
    for timeframe, frame in (("日线", daily), ("周线", weekly)):
        if frame.empty:
            continue
        timestamp = frame.index.max()
        row = frame.loc[timestamp]
        latest_by_timeframe[timeframe] = {
            "date": timestamp.strftime("%Y-%m-%d"),
            "close": round(float(row["close"]), 8),
            **{
                f"ma{period}": round(float(row[f"ma_{period}"]), 8)
                for period in config.ma_periods
            },
        }
    summary = {
        "symbol": symbol,
        "generated_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
        "historical_signal_count": len(signals),
        "latest_signal_count": len(latest),
        "latest_bars": latest_by_timeframe,
    }
    (output_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def load_notified(state_file: Path) -> set[str]:
    if not state_file.exists():
        return set()
    try:
        payload = json.loads(state_file.read_text(encoding="utf-8"))
        return set(payload.get("notified", []))
    except (OSError, ValueError, TypeError):
        return set()


def save_notified(state_file: Path, notified: set[str]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    keys = sorted(notified)[-5000:]
    state_file.write_text(
        json.dumps({"notified": keys}, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def print_alerts(new_alerts: list[Signal], all_latest: list[Signal]) -> None:
    if not all_latest:
        print("最新已收盘日线和周线均无新提醒。")
        return
    for signal in new_alerts:
        print(f"[{signal.timeframe} {signal.date}] {signal.direction} | {signal.detail} | 收盘 {signal.close}")
    if not new_alerts:
        print(f"最新 K 线有 {len(all_latest)} 个信号，但此前均已提醒，本次不重复通知。")


def run_once(args: argparse.Namespace, config: Config) -> list[Signal]:
    now = pd.Timestamp.now(tz="UTC").normalize()
    analysis_start = now - pd.DateOffset(years=args.years)
    warmup_days = (max(config.ma_periods) + config.recovery_bars + 10) * 7
    if args.input_csv:
        source = pd.read_csv(args.input_csv)
        raw_daily = clean_ohlcv(source)
    else:
        raw_daily = fetch_binance_daily(args.symbol, analysis_start - timedelta(days=warmup_days), end_exclusive=now)
        require_latest_daily(raw_daily, now)
    if raw_daily.empty:
        raise RuntimeError("没有可用的已收盘日线数据")
    raw_weekly = daily_to_weekly(raw_daily)
    enriched_daily = add_indicators(raw_daily, config)
    enriched_weekly = add_indicators(raw_weekly, config)
    daily = enriched_daily[enriched_daily.index >= analysis_start].copy()
    weekly = enriched_weekly[enriched_weekly.index >= analysis_start].copy()
    all_signals = detect_signals(daily, "日线", config) + detect_signals(weekly, "周线", config)
    all_signals.sort(key=lambda item: (item.date, item.timeframe, item.signal, item.ma or 0))
    latest_dates = {
        timeframe: frame.index.max().strftime("%Y-%m-%d")
        for timeframe, frame in (("日线", daily), ("周线", weekly))
        if not frame.empty
    }
    latest = [
        signal
        for signal in all_signals
        if latest_dates.get(signal.timeframe) == signal.date
    ]
    latest.sort(key=lambda item: (item.timeframe, item.signal, item.ma or 0))
    output_dir = Path(args.output_dir)
    save_outputs(output_dir, args.symbol, daily, weekly, all_signals, latest, config)
    state_file = Path(args.state_file)
    notified = load_notified(state_file)
    new_alerts = [signal for signal in latest if signal.key not in notified]
    print_alerts(new_alerts, latest)
    notified.update(signal.key for signal in latest)
    save_notified(state_file, notified)
    print(
        f"完成：{daily.index.min():%Y-%m-%d} 至 {daily.index.max():%Y-%m-%d}，"
        f"共 {len(all_signals)} 个历史信号；结果位于 {output_dir.resolve()}"
    )
    return new_alerts


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BTC 日线/周线 MA50、MA200 提醒工具")
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL, help="币安现货交易对，默认 BTCUSDT")
    parser.add_argument("--years", type=int, default=5, help="输出历史年数，默认 5")
    parser.add_argument("--input-csv", help="可选：使用本地 OHLCV CSV，跳过网络请求")
    parser.add_argument("--output-dir", default="results", help="结果目录，默认 results")
    parser.add_argument("--state-file", default="results/alert_state.json", help="提醒去重状态文件")
    parser.add_argument("--watch-minutes", type=int, default=0, help="循环检测间隔分钟；0 表示只运行一次")
    parser.add_argument("--near-tolerance", type=float, default=0.01, help="葛兰碧3点接近均线比例，默认 0.01")
    parser.add_argument("--extreme-atr", type=float, default=2.0, help="葛兰碧4点偏离 ATR 倍数，默认 2")
    parser.add_argument("--recovery-bars", type=int, default=5, help="葛兰碧2点允许收复的K线数，默认 5")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.years <= 0 or args.recovery_bars <= 0 or args.extreme_atr <= 0:
        parser.error("years、recovery-bars 和 extreme-atr 必须大于 0")
    if not 0 <= args.near_tolerance < 1:
        parser.error("near-tolerance 必须在 0（含）与 1（不含）之间")
    if args.watch_minutes < 0:
        parser.error("watch-minutes 不能小于 0")
    config = Config(
        recovery_bars=args.recovery_bars,
        near_tolerance=args.near_tolerance,
        extreme_atr=args.extreme_atr,
    )
    try:
        while True:
            run_once(args, config)
            if args.watch_minutes == 0:
                break
            print(f"等待 {args.watch_minutes} 分钟后再次检测；按 Ctrl+C 停止。")
            time.sleep(args.watch_minutes * 60)
    except KeyboardInterrupt:
        print("\n已停止。")
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
