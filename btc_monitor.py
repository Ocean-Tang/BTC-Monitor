#!/usr/bin/env python3
"""BTC 日线信号邮件提醒与现货交易监控。"""

from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import smtplib
import ssl
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import getaddresses
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Any

import pandas as pd

from btc_alerts import (
    DEFAULT_SYMBOL, Signal, add_indicators, clean_ohlcv, detect_signals, fetch_binance_daily, require_latest_daily,
)
from stats_90d import CONFIG, strategy_name, strategy_names, validate_daily


ROOT = Path(__file__).resolve().parent
ALL_STRATEGIES = {name for side in ("买入", "卖出") for name in strategy_names(side)}
EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
SECRET_PATTERN = re.compile(r"(?i)\b(SMTP_PASSWORD|MAIL_PASSWORD|AUTH_CODE)\s*([=:])\s*([^\s,;]+)")


def load_env_file(path: Path | None = None) -> set[str]:
    target = ROOT / ".env" if path is None else path
    if not target.exists():
        return set()
    loaded: set[str] = set()
    for line_number, raw_line in enumerate(target.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, separator, raw_value = line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f".env 第 {line_number} 行格式错误，应为 KEY=VALUE")
        raw_value = raw_value.strip()
        if raw_value.startswith('"'):
            try:
                value, end = json.JSONDecoder().raw_decode(raw_value)
            except json.JSONDecodeError as exc:
                raise ValueError(f".env 第 {line_number} 行双引号字符串格式错误") from exc
            if not isinstance(value, str):
                raise ValueError(f".env 第 {line_number} 行必须是字符串")
            trailing = raw_value[end:].strip()
        elif raw_value.startswith("'"):
            end = raw_value.find("'", 1)
            if end < 0:
                raise ValueError(f".env 第 {line_number} 行单引号未闭合")
            value = raw_value[1:end]
            trailing = raw_value[end + 1:].strip()
        else:
            value = re.split(r"\s+#", raw_value, maxsplit=1)[0].strip()
            trailing = ""
        if trailing and not trailing.startswith("#"):
            raise ValueError(f".env 第 {line_number} 行引号后只能跟注释")
        if key not in os.environ:
            os.environ[key] = value
            loaded.add(key)
    return loaded


def redact_text(text: str) -> str:
    secret = os.getenv("SMTP_PASSWORD", "")
    if secret:
        text = text.replace(secret, "[REDACTED]")
    text = SECRET_PATTERN.sub(lambda match: f"{match.group(1)}{match.group(2)}[REDACTED]", text)
    return EMAIL_PATTERN.sub("[EMAIL_REDACTED]", text)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_text(record.getMessage())
        record.args = ()
        if record.exc_info:
            record.exc_text = redact_text(
                "".join(traceback.format_exception(*record.exc_info)).rstrip()
            )
            record.exc_info = None
        if record.stack_info:
            record.stack_info = redact_text(record.stack_info)
        return True


def prune_old_logs(log_dir: Path, keep_days: int = 30, today: date | None = None) -> None:
    if not log_dir.exists():
        return
    cutoff = (today or datetime.now().date()) - timedelta(days=keep_days)
    for path in log_dir.iterdir():
        match = re.fullmatch(r"monitor\.log\.(\d{4}-\d{2}-\d{2})", path.name)
        if match and path.is_file():
            try:
                if date.fromisoformat(match.group(1)) < cutoff:
                    path.unlink()
            except (OSError, ValueError):
                continue


def configure_logging(data_dir: Path) -> logging.Logger:
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = TimedRotatingFileHandler(
        log_dir / "monitor.log",
        when="midnight",
        interval=1,
        backupCount=30,
        encoding="utf-8",
        utc=False,
    )
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s [pid=%(process)d] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S%z",
        )
    )
    handler.addFilter(RedactingFilter())
    logger = logging.getLogger("btc_monitor")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for existing in list(logger.handlers):
        logger.removeHandler(existing)
        existing.close()
    logger.addHandler(handler)
    prune_old_logs(log_dir)
    return logger


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"无法读取 {path.name}，请先检查 JSON 内容：{exc}") from exc


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    temporary.replace(path)


def load_statistics(path: Path) -> dict:
    payload = read_json(path, {})
    required = {"start", "end", "days", "summary", "events"}
    if not required.issubset(payload) or payload["days"] != 90:
        raise ValueError(f"统计文件必须是 stats_90d.py 生成的 90 天统计：{path}")
    names = {row["strategy"] for row in payload["summary"]}
    if names != ALL_STRATEGIES:
        raise ValueError("统计文件未完整覆盖 MA20、MA50、MA200 的 30 类信号")
    return payload


def format_pct(value: float | None) -> str:
    return "n.a." if value is None else f"{value * 100:+.2f}%"


def format_rate(value: float | None) -> str:
    return "n.a." if value is None else f"{value * 100:.2f}%"


def format_price(value: float | None, currency: str = "USDT") -> str:
    return "n.a." if value is None else f"{value:,.2f} {currency}"


def parse_day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("日期格式必须为 YYYY-MM-DD") from exc


def positive(value: float, label: str) -> float:
    number = float(value)
    if not 0 < number < float("inf"):
        raise ValueError(f"{label}必须大于 0")
    return number


def add_trade(store_path: Path, args: argparse.Namespace) -> dict:
    opened = parse_day(args.date)
    if opened > datetime.now(timezone.utc).date():
        raise ValueError("交易日期不能晚于 UTC 今天")
    entry = positive(args.price, "买入价格")
    quantity = positive(args.quantity, "BTC 数量")
    if args.signal and args.signal not in ALL_STRATEGIES:
        raise ValueError(f"未知信号：{args.signal}。可用 trade strategies 查看 30 类名称")
    stop = args.stop_loss
    target = args.take_profit
    if args.stop_loss_pct is not None:
        stop = entry * (1 - positive(args.stop_loss_pct, "止损百分比") / 100)
    if args.take_profit_pct is not None:
        target = entry * (1 + positive(args.take_profit_pct, "止盈百分比") / 100)
    if stop is not None:
        stop = positive(stop, "止损价")
        if stop >= entry:
            raise ValueError("现货买入的止损价必须低于买入价")
    if target is not None:
        target = positive(target, "止盈价")
        if target <= entry:
            raise ValueError("现货买入的止盈价必须高于买入价")
    store = read_json(store_path, {"next_id": 1, "trades": []})
    trade_id = f"T{store['next_id']:04d}"
    store["next_id"] += 1
    trade = {
        "id": trade_id,
        "symbol": DEFAULT_SYMBOL,
        "status": "open",
        "entry_date": opened.isoformat(),
        "entry_price": entry,
        "quantity_btc": quantity,
        "cost_usd": entry * quantity,
        "signal": args.signal or "手动记录",
        "stop_loss": stop,
        "take_profit": target,
        "note": args.note or "",
        "created_at_utc": utc_now(),
    }
    store["trades"].append(trade)
    write_json(store_path, store)
    return trade


def close_trade(store_path: Path, args: argparse.Namespace) -> dict:
    closed = parse_day(args.date)
    if closed > datetime.now(timezone.utc).date():
        raise ValueError("平仓日期不能晚于 UTC 今天")
    price = positive(args.price, "平仓价格")
    store = read_json(store_path, {"next_id": 1, "trades": []})
    for trade in store["trades"]:
        if trade["id"] == args.id.upper():
            if trade["status"] != "open":
                raise ValueError(f"{trade['id']} 已平仓")
            if closed < parse_day(trade["entry_date"]):
                raise ValueError("平仓日期不能早于买入日期")
            trade.update(
                status="closed",
                exit_date=closed.isoformat(),
                exit_price=price,
                realized_pnl_usd=(price - trade["entry_price"]) * trade["quantity_btc"],
                realized_return=price / trade["entry_price"] - 1,
                closed_at_utc=utc_now(),
            )
            write_json(store_path, store)
            return trade
    raise ValueError(f"找不到交易 {args.id}")


def trade_snapshot(trade: dict, latest_date: date, price: float) -> dict | None:
    opened = parse_day(trade["entry_date"])
    if latest_date < opened:
        return None
    entry = trade["entry_price"]
    quantity = trade["quantity_btc"]
    event = None
    if trade.get("stop_loss") is not None and price <= trade["stop_loss"]:
        event = "STOP_LOSS"
    elif trade.get("take_profit") is not None and price >= trade["take_profit"]:
        event = "TAKE_PROFIT"
    return {
        "id": trade["id"],
        "signal": trade["signal"],
        "entry_date": trade["entry_date"],
        "entry_price": entry,
        "quantity_btc": quantity,
        "current_date": latest_date.isoformat(),
        "current_price": price,
        "days_held": (latest_date - opened).days,
        "return": price / entry - 1,
        "unrealized_pnl_usd": (price - entry) * quantity,
        "stop_loss": trade.get("stop_loss"),
        "take_profit": trade.get("take_profit"),
        "event": event,
    }


def print_trade(trade: dict) -> None:
    currency = "USDT" if trade.get("symbol") == DEFAULT_SYMBOL else "USD"
    if trade["status"] == "closed":
        print(
            f"{trade['id']} 已平仓 | {trade['entry_date']} 买入 {format_price(trade['entry_price'], currency)} "
            f"| {trade['exit_date']} 卖出 {format_price(trade['exit_price'], currency)} "
            f"| 收益 {format_pct(trade['realized_return'])} | 盈亏 {trade['realized_pnl_usd']:+,.2f} {currency}"
        )
        return
    print(
        f"{trade['id']} 持仓 | {trade['entry_date']} | {format_price(trade['entry_price'], currency)} "
        f"| {trade['quantity_btc']:.8f} BTC | 止损 {format_price(trade.get('stop_loss'), currency)} "
        f"| 止盈 {format_price(trade.get('take_profit'), currency)} | {trade['signal']}"
    )


def signal_statistics(statistics: dict, signal: Signal) -> dict:
    name = strategy_name(signal)
    return next(row for row in statistics["summary"] if row["strategy"] == name)


def statistics_text(row: dict) -> str:
    buy = row["side"] == "买入"
    favorable = "平均最大涨幅" if buy else "平均最大跌幅"
    extreme = "历史单次最大涨幅" if buy else "历史单次最大跌幅"
    reverse = "平均最大下跌" if buy else "平均最大上涨"
    peak = "平均达峰天数" if buy else "平均达底天数"
    end = "90天平均收益" if buy else "90天平均跌幅"
    lines = [
        f"触发 {row['signals']} 次；完整样本 {row['count']} 次；命中 {row['wins']} 次\n"
        f"90天胜率：{format_rate(row['rate'])}",
        f"{end}：{format_pct(row['mean_end'])}\n"
        f"{favorable}：{format_pct(row['mean_best'])}\n"
        f"{extreme}：{format_pct(row['best_ever'])}\n"
        f"{reverse}：{format_pct(row['mean_risk'])}\n"
        f"{peak}：n.a." if row["mean_days"] is None else f"{peak}：{row['mean_days']:.1f} 天",
    ]
    return "\n".join(lines)


def statistics_html(row: dict) -> str:
    buy = row["side"] == "买入"
    labels = [
        ("90天胜率", format_rate(row["rate"])),
        ("90天平均收益" if buy else "90天平均跌幅", format_pct(row["mean_end"])),
        ("平均最大涨幅" if buy else "平均最大跌幅", format_pct(row["mean_best"])),
        ("历史单次最大涨幅" if buy else "历史单次最大跌幅", format_pct(row["best_ever"])),
        ("平均最大下跌" if buy else "平均最大上涨", format_pct(row["mean_risk"])),
        (
            "平均达峰天数" if buy else "平均达底天数",
            "n.a." if row["mean_days"] is None else f"{row['mean_days']:.1f} 天",
        ),
    ]
    cells = "".join(
        f"<tr><th style='text-align:left;padding:6px 12px'>{html.escape(label)}</th>"
        f"<td style='text-align:right;padding:6px 12px'>{html.escape(value)}</td></tr>"
        for label, value in labels
    )
    warning = ""
    if row["count"] < 10:
        warning = "<p style='color:#8d5314'>有效样本少于 10 次，统计结果仅供参考。</p>"
    return (
        f"<p>触发 {row['signals']} 次，完整样本 {row['count']} 次，命中 {row['wins']} 次，"
        f"未满90天 {row['pending']} 次。</p>"
        f"<table style='border-collapse:collapse;width:100%'>{cells}</table>{warning}"
    )


def build_signal_email(
    signals: list[Signal], statistics: dict, indicators: pd.Series, snapshots: list[dict]
) -> tuple[str, str, str]:
    names = [strategy_name(signal) for signal in signals]
    subject = f"[BTC 日线提醒] {names[0]}" + (f" 等 {len(names)} 个信号" if len(names) > 1 else "")
    text = [
        f"{DEFAULT_SYMBOL} 于 {signals[0].date} 收盘触发 {len(signals)} 个信号。",
        f"统计区间：{statistics['start']} 至 {statistics['end']}；统一观察90天。",
    ]
    sections = []
    for signal in signals:
        row = signal_statistics(statistics, signal)
        text.extend(["", f"{strategy_name(signal)}｜{signal.detail}", f"收盘价：{format_price(signal.close)}", statistics_text(row)])
        sections.append(
            f"<section style='border:1px solid #dce3e2;border-radius:10px;padding:16px;margin:14px 0'>"
            f"<h2 style='color:#13354d'>{html.escape(strategy_name(signal))}</h2>"
            f"<p>{html.escape(signal.detail)}</p><p>信号日：{signal.date}，收盘价：{format_price(signal.close)}</p>"
            f"{statistics_html(row)}</section>"
        )
    ma_text = "；".join(f"MA{period} {format_price(indicators[f'ma_{period}'])}" for period in CONFIG.ma_periods)
    text.extend(["", ma_text, "观察窗口可能重叠；卖出统计代表现货避险，不代表做空收益。"])
    positions = ""
    if snapshots:
        text.append("\n当前持仓：")
        rows = []
        for item in snapshots:
            text.append(
                f"{item['id']}：{format_pct(item['return'])}，浮动盈亏 {item['unrealized_pnl_usd']:+,.2f} USDT，"
                f"持有 {item['days_held']} 天"
            )
            rows.append(
                f"<tr><td>{item['id']}</td><td>{html.escape(item['signal'])}</td>"
                f"<td>{format_pct(item['return'])}</td><td>{item['unrealized_pnl_usd']:+,.2f}</td>"
                f"<td>{item['days_held']}</td></tr>"
            )
        positions = (
            "<h2>当前持仓</h2><table style='border-collapse:collapse;width:100%'>"
            "<tr><th>编号</th><th>依据</th><th>涨跌幅</th><th>浮动盈亏 USDT</th><th>持有天数</th></tr>"
            + "".join(rows)
            + "</table>"
        )
    body = (
        "<main style='font-family:Arial,Microsoft YaHei,sans-serif;max-width:720px;margin:auto;color:#18313b'>"
        f"<h1>{DEFAULT_SYMBOL} 日线信号提醒</h1><p>{signals[0].date} 已收盘，触发 {len(signals)} 个信号。</p>"
        f"<p>统计区间：{statistics['start']} 至 {statistics['end']}，统一观察90天。</p>"
        + "".join(sections)
        + f"<p>{html.escape(ma_text)}</p>{positions}"
        + "<p style='color:#62757d'>观察窗口可能重叠。卖出统计代表现货避险，不代表做空收益。本程序不会自动下单。</p></main>"
    )
    return subject, "\n".join(text), body


def build_trade_email(alerts: list[dict]) -> tuple[str, str, str]:
    subject = f"[BTC 持仓预警] {alerts[0]['id']} " + ("止损" if alerts[0]["event"] == "STOP_LOSS" else "止盈")
    text = ["以下持仓已按日线收盘触发止盈或止损提醒："]
    rows = []
    for item in alerts:
        label = "止损" if item["event"] == "STOP_LOSS" else "止盈"
        threshold = item["stop_loss"] if item["event"] == "STOP_LOSS" else item["take_profit"]
        text.append(
            f"{item['id']} {label}｜阈值 {format_price(threshold)}｜收盘 {format_price(item['current_price'])}"
            f"｜收益 {format_pct(item['return'])}｜浮动盈亏 {item['unrealized_pnl_usd']:+,.2f} USDT"
        )
        rows.append(
            f"<tr><td>{item['id']}</td><td>{label}</td><td>{format_price(threshold)}</td>"
            f"<td>{format_price(item['current_price'])}</td><td>{format_pct(item['return'])}</td>"
            f"<td>{item['unrealized_pnl_usd']:+,.2f}</td></tr>"
        )
    body = (
        "<main style='font-family:Arial,Microsoft YaHei,sans-serif;max-width:720px;margin:auto'>"
        "<h1>BTC 持仓预警</h1><p>以下持仓按已收盘日线触发提醒，程序未自动平仓。</p>"
        "<table style='border-collapse:collapse;width:100%'><tr><th>编号</th><th>类型</th><th>阈值</th>"
        "<th>收盘价</th><th>收益</th><th>浮动盈亏 USDT</th></tr>"
        + "".join(rows)
        + "</table></main>"
    )
    return subject, "\n".join(text), body


@dataclass(frozen=True)
class MailSettings:
    host: str
    port: int
    username: str
    password: str
    sender: str
    recipients: tuple[str, ...]
    security: str

    @classmethod
    def from_env(cls, recipient_override: str | None = None) -> "MailSettings | None":
        recipient_text = recipient_override if recipient_override is not None else os.getenv("MAIL_TO", "")
        if not recipient_text.strip():
            return None
        recipients = tuple(address for _, address in getaddresses([recipient_text]) if address)
        if not recipients or any("@" not in address for address in recipients):
            raise ValueError("收件邮箱格式不正确，多个邮箱用英文逗号分隔")
        host = os.getenv("SMTP_HOST", "").strip()
        username = os.getenv("SMTP_USERNAME", "").strip()
        password = os.getenv("SMTP_PASSWORD", "")
        sender = os.getenv("MAIL_FROM", username).strip()
        security = os.getenv("SMTP_SECURITY", "starttls").lower()
        if not host or not sender:
            raise ValueError("邮件提醒需要 SMTP_HOST 和 MAIL_FROM（或 SMTP_USERNAME）")
        if security not in {"starttls", "ssl", "none"}:
            raise ValueError("SMTP_SECURITY 只能是 starttls、ssl 或 none")
        if bool(username) != bool(password):
            raise ValueError("SMTP_USERNAME 与 SMTP_PASSWORD 必须同时设置")
        port = int(os.getenv("SMTP_PORT", "465" if security == "ssl" else "587"))
        return cls(host, port, username, password, sender, recipients, security)


def send_email(settings: MailSettings, subject: str, text: str, body: str) -> None:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.sender
    message["To"] = ", ".join(settings.recipients)
    message.set_content(text)
    message.add_alternative(body, subtype="html")
    context = ssl.create_default_context()
    if settings.security == "ssl":
        with smtplib.SMTP_SSL(settings.host, settings.port, timeout=30, context=context) as server:
            if settings.username:
                server.login(settings.username, settings.password)
            server.send_message(message)
        return
    with smtplib.SMTP(settings.host, settings.port, timeout=30) as server:
        server.ehlo()
        if settings.security == "starttls":
            server.starttls(context=context)
            server.ehlo()
        if settings.username:
            server.login(settings.username, settings.password)
        server.send_message(message)


def run_monitor(args: argparse.Namespace, logger: logging.Logger | None = None) -> None:
    log = logger or logging.getLogger("btc_monitor")
    run_started = time.monotonic()
    log.info("监控开始 dry_run=%s data_dir=%s", args.dry_run, args.data_dir)
    statistics = load_statistics(Path(args.stats_file))
    log.info(
        "统计基准已加载 start=%s end=%s days=%s",
        statistics["start"], statistics["end"], statistics["days"],
    )
    data_dir = Path(args.data_dir)
    store_path = data_dir / "trades.json"
    state_path = data_dir / "alert_state.json"
    store = read_json(store_path, {"next_id": 1, "trades": []})
    state = read_json(state_path, {"notified": []})
    if args.input_csv:
        daily = clean_ohlcv(pd.read_csv(args.input_csv))
    else:
        today = pd.Timestamp.now(tz="UTC").normalize()
        start = today - timedelta(days=800)
        daily = fetch_binance_daily(DEFAULT_SYMBOL, start, end_exclusive=today)
        require_latest_daily(daily, today)
        validate_daily(daily, start, today - timedelta(days=1))
        if statistics.get("symbol") != DEFAULT_SYMBOL or statistics.get("source") != "Binance":
            raise ValueError("请用 python stats_90d.py 重新生成币安 BTCUSDT 统计，避免混用不同市场的数据")
    if daily.empty:
        raise RuntimeError("没有可用的已收盘 BTC 日线")
    log.info(
        "行情加载完成 source=%s bars=%d first_date=%s latest_date=%s",
        "csv" if args.input_csv else f"Binance {DEFAULT_SYMBOL}",
        len(daily), daily.index[0].date().isoformat(), daily.index[-1].date().isoformat(),
    )
    frame = add_indicators(daily, CONFIG)
    latest_date = frame.index[-1]
    latest_close = float(frame.close.iloc[-1])
    log.info(
        "均线 date=%s close=%.2f " + " ".join(f"ma{period}=%.2f" for period in CONFIG.ma_periods),
        latest_date.date().isoformat(), latest_close,
        *(float(frame.iloc[-1][f"ma_{period}"]) for period in CONFIG.ma_periods),
    )
    all_latest = [
        signal
        for signal in detect_signals(frame, "日线", CONFIG)
        if signal.date == latest_date.date().isoformat()
    ]
    notified = set(state.get("notified", []))
    fresh_signals = [signal for signal in all_latest if f"signal:{signal.key}" not in notified]
    if all_latest:
        for signal in all_latest:
            log.info(
                "日线信号 name=%s rule=%s signal_date=%s close=%.4f new=%s",
                strategy_name(signal), signal.detail, signal.date, signal.close, signal in fresh_signals,
            )
    else:
        log.info("日线信号 date=%s count=0", latest_date.date().isoformat())
    snapshots = []
    for trade in store["trades"]:
        if trade["status"] != "open":
            continue
        if trade.get("symbol") != DEFAULT_SYMBOL:
            log.warning("跳过非 BTCUSDT 持仓 id=%s，不能直接按 USDT 估值", trade["id"])
            continue
        snapshot = trade_snapshot(trade, latest_date.date(), latest_close)
        if snapshot is not None:
            snapshots.append(snapshot)
    trade_alerts = [
        item
        for item in snapshots
        if item["event"]
        and f"trade:{item['id']}:{item['event']}:{item[item['event'].lower()]}" not in notified
    ]
    if snapshots:
        for item in snapshots:
            log.info(
                "持仓监控 id=%s return=%.4f unrealized_pnl_usd=%.2f days_held=%d threshold_event=%s",
                item["id"], item["return"], item["unrealized_pnl_usd"], item["days_held"], item["event"],
            )
    else:
        log.info("持仓监控 count=0")
    print(f"{DEFAULT_SYMBOL} {latest_date:%Y-%m-%d} 已收盘：{format_price(latest_close)}")
    print("；" .join(f"MA{period}={format_price(frame.iloc[-1][f'ma_{period}'])}" for period in CONFIG.ma_periods))
    if not all_latest:
        print("最新日线没有新信号。")
    for signal in all_latest:
        state_text = "新提醒" if signal in fresh_signals else "已提醒"
        print(f"[{state_text}] {strategy_name(signal)}｜{signal.detail}｜收盘 {format_price(signal.close)}")
    for item in snapshots:
        event = ""
        if item["event"] == "STOP_LOSS":
            event = "｜已触发止损"
        elif item["event"] == "TAKE_PROFIT":
            event = "｜已触发止盈"
        print(
            f"{item['id']}｜{item['signal']}｜持仓收益 {format_pct(item['return'])}"
            f"｜浮动盈亏 {item['unrealized_pnl_usd']:+,.2f} USDT｜持有 {item['days_held']} 天{event}"
        )
    settings = MailSettings.from_env(args.email_to)
    if settings is None:
        log.info("邮件配置 configured=False")
    else:
        log.info(
            "邮件配置 configured=True recipients=%d security=%s port=%d",
            len(settings.recipients), settings.security, settings.port,
        )
    if not args.dry_run and (fresh_signals or trade_alerts):
        if settings is None:
            print("未配置收件邮箱，本次只在终端显示，未标记为已邮件通知。")
            log.warning("未配置收件邮箱，提醒未发送且未标记为已通知")
        else:
            if fresh_signals:
                log.info(
                    "信号邮件发送开始 signals=%d names=%s",
                    len(fresh_signals), ",".join(strategy_name(signal) for signal in fresh_signals),
                )
                send_email(settings, *build_signal_email(fresh_signals, statistics, frame.iloc[-1], snapshots))
                notified.update(f"signal:{signal.key}" for signal in fresh_signals)
                write_json(state_path, {"notified": sorted(notified)[-10000:], "last_run_utc": utc_now()})
                log.info("信号邮件 SMTP 提交成功 signals=%d", len(fresh_signals))
            if trade_alerts:
                log.info(
                    "持仓邮件发送开始 alerts=%d ids=%s",
                    len(trade_alerts), ",".join(item["id"] for item in trade_alerts),
                )
                send_email(settings, *build_trade_email(trade_alerts))
                notified.update(
                    f"trade:{item['id']}:{item['event']}:{item[item['event'].lower()]}"
                    for item in trade_alerts
                )
                write_json(state_path, {"notified": sorted(notified)[-10000:], "last_run_utc": utc_now()})
                log.info("持仓邮件 SMTP 提交成功 alerts=%d", len(trade_alerts))
            print(f"邮件已提交 SMTP：{len(fresh_signals)} 个信号，{len(trade_alerts)} 个持仓预警。")
    elif args.dry_run:
        log.info("预览模式，不发送邮件 fresh_signals=%d trade_alerts=%d", len(fresh_signals), len(trade_alerts))
    else:
        log.info("没有待发送的新提醒")
    if not args.dry_run:
        write_json(state_path, {"notified": sorted(notified)[-10000:], "last_run_utc": utc_now()})
    status = {
        "symbol": DEFAULT_SYMBOL,
        "as_of_date": latest_date.date().isoformat(),
        "close": latest_close,
        "ma": {str(period): float(frame.iloc[-1][f"ma_{period}"]) for period in CONFIG.ma_periods},
        "latest_signals": [strategy_name(signal) for signal in all_latest],
        "open_trades": snapshots,
        "statistics_period": {"start": statistics["start"], "end": statistics["end"], "days": 90},
        "dry_run": args.dry_run,
    }
    write_json(data_dir / "latest_status.json", status)
    log.info("监控完成 latest_status已保存 elapsed_seconds=%.3f", time.monotonic() - run_started)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default=str(ROOT / "monitor_data"), help="本地交易与提醒状态目录")
    monitor = subparsers.add_parser("monitor", parents=[common], help="检测新信号并监控持仓")
    monitor.add_argument("--stats-file", default=str(ROOT / "results_90d" / "stats.json"))
    monitor.add_argument("--email-to", help="收件邮箱，多个用英文逗号分隔；也可用 MAIL_TO")
    monitor.add_argument("--input-csv", help="可选：使用本地连续 OHLCV 日线，跳过网络")
    monitor.add_argument("--dry-run", action="store_true", help="只预览，不发邮件、不写入已提醒状态")
    monitor.add_argument("--watch-minutes", type=int, default=0, help="循环检测间隔；0 为运行一次")
    trade = subparsers.add_parser("trade", parents=[common], help="管理 BTC 现货交易记录")
    trade_commands = trade.add_subparsers(dest="trade_command", required=True)
    add = trade_commands.add_parser("add", help="录入一笔买入")
    add.add_argument("--date", required=True, help="买入日期 YYYY-MM-DD")
    add.add_argument("--price", required=True, type=float, help="实际买入均价 USDT")
    add.add_argument("--quantity", required=True, type=float, help="BTC 数量，例如 0.01")
    add.add_argument("--signal", help="关联信号，例如 'MA200 买入点4'")
    add.add_argument("--note", help="备注")
    stops = add.add_mutually_exclusive_group()
    stops.add_argument("--stop-loss", type=float, help="止损价 USDT")
    stops.add_argument("--stop-loss-pct", type=float, help="止损百分比，例如 12 表示低于买价 12%%")
    targets = add.add_mutually_exclusive_group()
    targets.add_argument("--take-profit", type=float, help="止盈价 USDT")
    targets.add_argument("--take-profit-pct", type=float, help="止盈百分比，例如 25 表示高于买价 25%%")
    close = trade_commands.add_parser("close", help="录入实际卖出并结束监控")
    close.add_argument("--id", required=True, help="交易编号，例如 T0001")
    close.add_argument("--date", required=True, help="卖出日期 YYYY-MM-DD")
    close.add_argument("--price", required=True, type=float, help="实际卖出均价 USDT")
    trade_commands.add_parser("list", help="列出交易记录")
    trade_commands.add_parser("strategies", help="列出 30 类信号名称")
    test = subparsers.add_parser("email-test", parents=[common], help="发送一封 SMTP 配置测试邮件")
    test.add_argument("--email-to", help="收件邮箱；也可用 MAIL_TO")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    data_dir = Path(args.data_dir)
    store_path = data_dir / "trades.json"
    logger = configure_logging(data_dir)
    started = time.monotonic()
    logger.info("程序启动 command=%s data_dir=%s", args.command, data_dir)
    exit_code = 0
    try:
        loaded_keys = load_env_file()
        if loaded_keys:
            logger.info("已加载 .env 字段 keys=%s", ",".join(sorted(loaded_keys)))
        if args.command == "trade":
            if args.trade_command == "add":
                trade = add_trade(store_path, args)
                logger.info(
                    "交易录入 id=%s entry_date=%s entry_price=%.2f quantity_btc=%s "
                    "stop_loss=%s take_profit=%s signal=%s",
                    trade["id"], trade["entry_date"], trade["entry_price"], trade["quantity_btc"],
                    trade["stop_loss"], trade["take_profit"], trade["signal"],
                )
                print("已录入：", end="")
                print_trade(trade)
            elif args.trade_command == "close":
                trade = close_trade(store_path, args)
                logger.info(
                    "交易平仓 id=%s exit_date=%s exit_price=%.2f realized_return=%.6f realized_pnl_usd=%.2f",
                    trade["id"], trade["exit_date"], trade["exit_price"],
                    trade["realized_return"], trade["realized_pnl_usd"],
                )
                print_trade(trade)
            elif args.trade_command == "list":
                store = read_json(store_path, {"next_id": 1, "trades": []})
                logger.info("交易查询 count=%d", len(store["trades"]))
                if not store["trades"]:
                    print("还没有交易记录。")
                for trade in store["trades"]:
                    print_trade(trade)
            else:
                for side in ("买入", "卖出"):
                    print(f"\n{side}信号：")
                    for name in strategy_names(side):
                        print(name)
            return 0
        if args.command == "email-test":
            settings = MailSettings.from_env(args.email_to)
            if settings is None:
                raise ValueError("请用 --email-to 或 MAIL_TO 设置收件邮箱")
            logger.info(
                "测试邮件发送开始 recipients=%d security=%s port=%d",
                len(settings.recipients), settings.security, settings.port,
            )
            send_email(
                settings,
                "[BTC 监控] 邮件配置测试",
                "SMTP 配置可用。这是一封测试邮件。",
                "<h1>BTC 监控</h1><p>SMTP 配置可用。这是一封测试邮件。</p>",
            )
            logger.info("测试邮件 SMTP 提交成功")
            print("测试邮件已提交 SMTP。")
            return 0
        if args.watch_minutes < 0:
            raise ValueError("watch-minutes 不能小于 0")
        while True:
            try:
                run_monitor(args, logger)
            except (OSError, RuntimeError, ValueError, smtplib.SMTPException) as exc:
                if not args.watch_minutes:
                    raise
                logger.exception("本轮监控失败 error_type=%s", type(exc).__name__)
                print(f"本轮失败：{exc}", file=sys.stderr)
            if not args.watch_minutes:
                break
            print(f"等待 {args.watch_minutes} 分钟后再次检测，按 Ctrl+C 停止。")
            time.sleep(args.watch_minutes * 60)
    except KeyboardInterrupt:
        exit_code = 130
        logger.warning("用户中断运行")
        print("\n已停止。")
    except (OSError, RuntimeError, ValueError, smtplib.SMTPException) as exc:
        exit_code = 1
        logger.exception("程序异常 error_type=%s", type(exc).__name__)
        print(f"错误：{exc}", file=sys.stderr)
    finally:
        logger.info(
            "程序结束 command=%s exit_code=%d elapsed_seconds=%.3f",
            args.command, exit_code, time.monotonic() - started,
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
