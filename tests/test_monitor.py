import argparse
import logging
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from btc_alerts import add_indicators, make_signal
from btc_monitor import (
    MailSettings,
    add_trade,
    build_signal_email,
    build_trade_email,
    close_trade,
    configure_logging,
    load_env_file,
    load_statistics,
    main as monitor_main,
    read_json,
    prune_old_logs,
    run_monitor,
    send_email,
    trade_snapshot,
    write_json,
)
from stats_90d import CONFIG, analyze


def arguments(**values):
    return argparse.Namespace(**values)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Path(self.temp.name) / "trades.json"
        self.entry = arguments(
            date="2024-01-01", price=100.0, quantity=0.5, signal="MA200 买入点4", note="测试",
            stop_loss=None, stop_loss_pct=12.0, take_profit=None, take_profit_pct=25.0,
        )

    def tearDown(self):
        logger = logging.getLogger("btc_monitor")
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        self.temp.cleanup()

    def test_trade_lifecycle_and_thresholds(self):
        trade = add_trade(self.store, self.entry)
        self.assertEqual(trade["id"], "T0001")
        self.assertEqual(trade["symbol"], "BTCUSDT")
        self.assertEqual((trade["stop_loss"], trade["take_profit"]), (88.0, 125.0))
        below = trade_snapshot(trade, pd.Timestamp("2024-01-10").date(), 87.9)
        above = trade_snapshot(trade, pd.Timestamp("2024-01-10").date(), 125.0)
        self.assertEqual(below["event"], "STOP_LOSS")
        self.assertEqual(above["event"], "TAKE_PROFIT")
        self.assertEqual(above["days_held"], 9)
        self.assertAlmostEqual(above["return"], 0.25)
        self.assertAlmostEqual(above["unrealized_pnl_usd"], 12.5)
        closed = close_trade(self.store, arguments(id="t0001", date="2024-02-01", price=130.0))
        self.assertEqual(closed["status"], "closed")
        self.assertAlmostEqual(closed["realized_return"], 0.3)
        with self.assertRaisesRegex(ValueError, "已平仓"):
            close_trade(self.store, arguments(id="T0001", date="2024-02-02", price=131.0))

    def test_invalid_trade_inputs(self):
        bad = vars(self.entry).copy()
        bad.update(stop_loss_pct=None, stop_loss=101.0)
        with self.assertRaisesRegex(ValueError, "止损价"):
            add_trade(self.store, arguments(**bad))
        bad.update(stop_loss=None, take_profit_pct=None, take_profit=100.0)
        with self.assertRaisesRegex(ValueError, "止盈价"):
            add_trade(self.store, arguments(**bad))

    def test_statistics_and_email_content(self):
        index = pd.date_range("2020-01-01", periods=2400, freq="D", tz="UTC")
        daily = pd.DataFrame(
            {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1.0}, index=index
        )
        statistics = analyze(daily, index[-1])
        signal = make_signal(index[-1], "日线", "葛兰碧法则", "BUY_4", "买入", 100.0, "测试", ma=200)
        subject, text, body = build_signal_email([signal], statistics, add_indicators(daily, CONFIG).iloc[-1], [])
        self.assertIn("MA200 买入点4", subject)
        self.assertIn("BTCUSDT", body)
        self.assertIn("100.00 USDT", text)
        self.assertIn("90天胜率：n.a.", text)
        self.assertIn("平均达峰天数：n.a.", text)
        self.assertIn("有效样本少于 10 次", body)
        snapshot = {"id": "T0001", "event": "STOP_LOSS", "stop_loss": 88.0, "take_profit": 125.0,
                    "current_price": 87.0, "return": -0.13, "unrealized_pnl_usd": -6.5}
        _, trade_text, _ = build_trade_email([snapshot])
        self.assertIn("止损", trade_text)
        self.assertIn("-13.00%", trade_text)

    def test_statistics_file_validation(self):
        path = Path(self.temp.name) / "stats.json"
        write_json(path, {"start": "2021-01-01", "end": "2026-01-01", "days": 90, "summary": [], "events": []})
        with self.assertRaisesRegex(ValueError, "30 类"):
            load_statistics(path)

    def test_smtp_starttls_and_authentication(self):
        settings = MailSettings("smtp.example.com", 587, "user@example.com", "secret", "user@example.com", ("to@example.com",), "starttls")
        server = MagicMock()
        context = MagicMock()
        context.__enter__.return_value = server
        with patch("btc_monitor.smtplib.SMTP", return_value=context) as smtp:
            send_email(settings, "测试", "纯文本", "<p>HTML</p>")
        server.starttls.assert_called_once()
        server.login.assert_called_once_with("user@example.com", "secret")
        sent = server.send_message.call_args.args[0]
        self.assertEqual(sent["To"], "to@example.com")
        self.assertEqual(sent["Subject"], "测试")
        smtp.assert_called_once_with("smtp.example.com", 587, timeout=30)

    def test_mail_recipient_and_missing_host(self):
        with patch.dict(os.environ, {"MAIL_TO": "one@example.com,two@example.com"}, clear=True):
            with self.assertRaisesRegex(ValueError, "SMTP_HOST"):
                MailSettings.from_env()
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(MailSettings.from_env())

    def test_main_loads_dotenv_and_cli_recipient_wins(self):
        dotenv = Path(self.temp.name) / ".env"
        dotenv.write_text(
            'SMTP_HOST="smtp.example.com"\n'
            'SMTP_PORT=587 # STARTTLS\n'
            "SMTP_USERNAME='from@example.com'\n"
            'SMTP_PASSWORD="secret#123"\n'
            'MAIL_FROM=from@example.com\n'
            'MAIL_TO="dotenv@example.com"\n',
            encoding="utf-8",
        )
        with patch.dict(os.environ, {}, clear=True), patch("btc_monitor.ROOT", Path(self.temp.name)), patch(
            "btc_monitor.send_email"
        ) as send, patch.object(
            sys, "argv", ["btc_monitor.py", "email-test", "--email-to", "cli@example.com"]
        ):
            self.assertEqual(monitor_main(), 0)
        settings = send.call_args.args[0]
        self.assertEqual(settings.recipients, ("cli@example.com",))
        self.assertEqual(settings.password, "secret#123")
        self.assertEqual(settings.port, 587)
        self.assertIsInstance(send.call_args.args[0], MailSettings)
        log_file = Path(self.temp.name) / "monitor_data" / "logs" / "monitor.log"
        contents = log_file.read_text(encoding="utf-8")
        self.assertIn("程序启动 command=email-test", contents)
        self.assertIn("测试邮件 SMTP 提交成功", contents)
        self.assertIn("程序结束 command=email-test exit_code=0", contents)
        self.assertNotIn("cli@example.com", contents)
        self.assertNotIn("secret#123", contents)

    def test_dotenv_does_not_override_process_environment(self):
        dotenv = Path(self.temp.name) / ".env"
        dotenv.write_text(
            "MAIL_TO=file@example.com\nexport SMTP_HOST=file.example.com\n"
            "MAIL_FROM=sender@example.com\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"MAIL_TO": "process@example.com"}, clear=True):
            loaded = load_env_file(dotenv)
            settings = MailSettings.from_env()
        self.assertEqual(loaded, {"SMTP_HOST", "MAIL_FROM"})
        self.assertEqual(settings.recipients, ("process@example.com",))
        self.assertEqual(settings.host, "file.example.com")

    def test_malformed_dotenv_reports_line(self):
        dotenv = Path(self.temp.name) / ".env"
        dotenv.write_text('MAIL_TO="unterminated\n', encoding="utf-8")
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "第 1 行"):
                load_env_file(dotenv)

    def test_log_redaction_and_exception_traceback(self):
        with patch.dict(os.environ, {"SMTP_PASSWORD": "top-secret-code"}, clear=True):
            logger = configure_logging(Path(self.temp.name))
            logger.info("mail=alice@example.com password=top-secret-code SMTP_PASSWORD=other-secret")
            try:
                raise RuntimeError("delivery failed for bob@example.com with top-secret-code")
            except RuntimeError:
                logger.exception("邮件发送失败")
            for handler in logger.handlers:
                handler.flush()
        text = (Path(self.temp.name) / "logs" / "monitor.log").read_text(encoding="utf-8")
        self.assertNotIn("alice@example.com", text)
        self.assertNotIn("bob@example.com", text)
        self.assertNotIn("top-secret-code", text)
        self.assertNotIn("other-secret", text)
        self.assertIn("[EMAIL_REDACTED]", text)
        self.assertIn("SMTP_PASSWORD=[REDACTED]", text)
        self.assertIn("Traceback (most recent call last)", text)
        self.assertIn("RuntimeError: delivery failed", text)

    def test_old_log_pruning(self):
        logs = Path(self.temp.name) / "logs"
        logs.mkdir()
        old = logs / "monitor.log.2026-10-01"
        recent = logs / "monitor.log.2026-12-20"
        active = logs / "monitor.log"
        for path in (old, recent, active):
            path.write_text("test", encoding="utf-8")
        prune_old_logs(logs, keep_days=30, today=date(2026, 12, 30))
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(active.exists())

    def test_new_signal_is_marked_only_after_email(self):
        root = Path(__file__).resolve().parents[1]
        csv_path = Path(self.temp.name) / "daily.csv"
        index = pd.date_range("2026-04-24", "2026-12-29", freq="D", tz="UTC")
        daily = pd.DataFrame(
            {"date": index, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1.0}
        )
        daily.loc[daily.index[-1], ["high", "close"]] = [111.0, 110.0]
        daily.to_csv(csv_path, index=False)
        args = arguments(
            data_dir=self.temp.name, stats_file=str(root / "results_90d" / "stats.json"),
            email_to="to@example.com", input_csv=str(csv_path), dry_run=False, watch_minutes=0,
        )
        environment = {
            "SMTP_HOST": "smtp.example.com", "SMTP_USERNAME": "from@example.com",
            "SMTP_PASSWORD": "secret", "MAIL_FROM": "from@example.com",
        }
        with patch.dict(os.environ, environment, clear=True), patch("btc_monitor.send_email") as send:
            run_monitor(args)
            self.assertEqual(send.call_count, 1)
            state = read_json(Path(self.temp.name) / "alert_state.json", {})
            self.assertTrue(any(key.startswith("signal:") for key in state["notified"]))
            run_monitor(args)
            self.assertEqual(send.call_count, 1)

    def test_stale_binance_data_is_rejected(self):
        root = Path(__file__).resolve().parents[1]
        index = pd.date_range("2024-01-01", periods=2, freq="D", tz="UTC")
        daily = pd.DataFrame(
            {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1.0}, index=index
        )
        args = arguments(
            data_dir=self.temp.name, stats_file=str(root / "results_90d" / "stats.json"),
            email_to=None, input_csv=None, dry_run=True, watch_minutes=0,
        )
        with patch("btc_monitor.fetch_binance_daily", return_value=daily):
            with self.assertRaisesRegex(RuntimeError, "未更新到最新已收盘日线"):
                run_monitor(args)
        self.assertFalse((Path(self.temp.name) / "latest_status.json").exists())

    def test_live_monitor_rejects_gaps_and_unrelated_statistics(self):
        root = Path(__file__).resolve().parents[1]
        today = pd.Timestamp.now(tz="UTC").normalize()
        index = pd.date_range(end=today, periods=801, freq="D")[:-1]
        daily = pd.DataFrame(
            {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1.0}, index=index
        )
        args = arguments(
            data_dir=self.temp.name, stats_file=str(root / "results_90d" / "stats.json"),
            email_to=None, input_csv=None, dry_run=True, watch_minutes=0,
        )
        with patch("btc_monitor.fetch_binance_daily", return_value=daily.drop(index[-2])):
            with self.assertRaisesRegex(ValueError, "缺少"):
                run_monitor(args)
        statistics = load_statistics(Path(args.stats_file))
        statistics["symbol"] = "BTC-USD"
        with patch("btc_monitor.fetch_binance_daily", return_value=daily), patch(
            "btc_monitor.load_statistics", return_value=statistics
        ):
            with self.assertRaisesRegex(ValueError, "混用"):
                run_monitor(args)


if __name__ == "__main__":
    unittest.main()
