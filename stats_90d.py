"""BTCUSDT 日线：逐次统计 30 类信号之后 90 个自然日的表现。"""

from __future__ import annotations

import argparse
import json
from datetime import date, timedelta
from itertools import combinations
from pathlib import Path
from statistics import fmean

import pandas as pd

from btc_alerts import Config, DEFAULT_SYMBOL, Signal, add_indicators, clean_ohlcv, detect_signals, fetch_binance_daily


PERIODS = (20, 50, 200)
CONFIG = Config(ma_periods=PERIODS, cross_pairs=tuple(combinations(PERIODS, 2)))
DAYS = 90
WARMUP = 365
SIDES = ("买入", "卖出")


def strategy_names(side: str) -> list[str]:
    cross = "金叉" if side == "买入" else "死叉"
    names = [f"MA{period} {side}点{number}" for period in PERIODS for number in range(1, 5)]
    return names + [f"MA{fast}/MA{slow} {cross}" for fast, slow in CONFIG.cross_pairs]


def strategy_name(signal: Signal) -> str:
    if signal.ma is not None:
        return f"MA{signal.ma} {signal.direction}点{signal.signal[-1]}"
    cross = "金叉" if signal.signal == "GOLDEN_CROSS" else "死叉"
    return f"MA{signal.fast_ma}/MA{signal.slow_ma} {cross}"


def validate_daily(daily: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> None:
    expected = pd.date_range(start, end, freq="D")
    if not daily.index.equals(expected):
        missing = expected.difference(daily.index)
        problem = f"缺少 {missing[0].date()} 等 {len(missing)} 天" if len(missing) else "日期重复或时间戳异常"
        raise ValueError(f"行情须含连续 UTC 自然日及预热数据：{problem}")
    prices = daily[["open", "high", "low", "close"]]
    valid = ((prices > 0) & (prices < float("inf"))).all(axis=1)
    valid &= prices.high >= prices[["open", "close"]].max(axis=1)
    valid &= prices.low <= prices[["open", "close"]].min(axis=1)
    if not valid.all():
        raise ValueError(f"OHLC 异常：{daily.index[~valid][0].date()}")


def evaluate(daily: pd.DataFrame, signal: Signal) -> dict:
    stamp = pd.Timestamp(signal.date, tz="UTC")
    start = daily.index.get_loc(stamp) + 1
    window = daily.iloc[start:start + DAYS]
    record = {
        "date": signal.date,
        "side": signal.direction,
        "strategy": strategy_name(signal),
        "signal_close": signal.close,
        "entry_date": (stamp.date() + timedelta(days=1)).isoformat(),
        "end_date": (stamp.date() + timedelta(days=DAYS)).isoformat(),
        "entry": None if window.empty else float(window.open.iloc[0]),
        "complete": len(window) == DAYS,
    }
    if not record["complete"]:
        return record
    entry = record["entry"]
    last = float(window.close.iloc[-1])
    high_date, low_date = window.high.idxmax(), window.low.idxmin()
    high, low = float(window.high.at[high_date]), float(window.low.at[low_date])
    buy = signal.direction == "买入"
    move = last / entry - 1
    directional = move if buy else -move
    return {
        **record,
        "last": last,
        "high": high,
        "low": low,
        "high_date": high_date.date().isoformat(),
        "low_date": low_date.date().isoformat(),
        "move": move,
        "directional": directional,
        "win": directional > 0,
        "best": high / entry - 1 if buy else 1 - low / entry,
        "days": ((high_date if buy else low_date) - stamp).days,
        "risk": 1 - low / entry if buy else high / entry - 1,
    }


def summarize(records: list[dict], side: str, name: str) -> dict:
    completed = [record for record in records if record["complete"]]
    count = len(completed)
    wins = sum(record["win"] for record in completed)
    return {
        "side": side, "strategy": name, "signals": len(records), "count": count,
        "pending": len(records) - count, "wins": wins,
        "rate": wins / count if count else None,
        "mean_end": fmean(record["directional"] for record in completed) if count else None,
        "mean_best": fmean(record["best"] for record in completed) if count else None,
        "mean_days": fmean(record["days"] for record in completed) if count else None,
        "mean_risk": fmean(record["risk"] for record in completed) if count else None,
        "best_ever": max((record["best"] for record in completed), default=None),
    }


def analyze(daily: pd.DataFrame, end: pd.Timestamp) -> dict:
    start = end + timedelta(days=1) - pd.DateOffset(years=5)
    first = start - timedelta(days=WARMUP)
    daily = daily.loc[first:end]
    validate_daily(daily, first, end)
    indicators = add_indicators(daily, CONFIG)
    signals = detect_signals(indicators, "日线", CONFIG)
    records = [evaluate(daily, signal) for signal in signals if signal.date >= start.date().isoformat()]
    records.sort(key=lambda record: (record["date"], record["side"], record["strategy"]))
    by_strategy = []
    totals = []
    for side in SIDES:
        group = [record for record in records if record["side"] == side]
        totals.append(summarize(group, side, f"{side}合计"))
        for name in strategy_names(side):
            by_strategy.append(summarize([record for record in group if record["strategy"] == name], side, name))
    if sum(row["signals"] for row in by_strategy) != len(records):
        raise RuntimeError("有信号未归入 30 类统计")
    return {
        "start": start.date().isoformat(), "end": end.date().isoformat(),
        "last_eligible": (end.date() - timedelta(days=DAYS)).isoformat(),
        "days": DAYS, "summary": by_strategy, "totals": totals, "events": records,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-csv", type=Path, help="含额外 365 天预热的 UTC 日线 OHLCV 文件")
    parser.add_argument("--end", type=date.fromisoformat, help="最后已收盘日 YYYY-MM-DD，默认 UTC 昨日")
    parser.add_argument("--output-dir", type=Path, default=Path("results_90d"))
    args = parser.parse_args()
    today = pd.Timestamp.now(tz="UTC").normalize()
    end = pd.Timestamp(args.end, tz="UTC") if args.end else today - timedelta(days=1)
    if end >= today:
        parser.error("截止日必须早于 UTC 今天")
    if args.input_csv:
        daily = clean_ohlcv(pd.read_csv(args.input_csv))
    else:
        daily = fetch_binance_daily(DEFAULT_SYMBOL, end - pd.DateOffset(years=6), end_exclusive=end + timedelta(days=1))
    result = analyze(daily, end)
    result["source"] = "csv" if args.input_csv else "Binance"
    if not args.input_csv:
        result["symbol"] = DEFAULT_SYMBOL
    folder = args.output_dir
    folder.mkdir(parents=True, exist_ok=True)
    for table in ("summary", "events"):
        pd.DataFrame(result[table]).to_csv(folder / f"{table}.csv", index=False, encoding="utf-8-sig")
    (folder / "stats.json").write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    print(f"{result.get('symbol', 'CSV')} | {result['start']} 至 {result['end']} | 完整信号截至 {result['last_eligible']}")
    print(pd.DataFrame(result["summary"] + result["totals"]).round(6).to_string(index=False))


if __name__ == "__main__":
    main()
