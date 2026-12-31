# BTC 均线与葛兰碧法则提醒

信号邮件、现货交易录入和持仓监控见 `README_monitor.md`，主程序为 `btc_monitor.py`。

## 五年日线统计（独立于原提醒程序）

`python stats_90d.py` 统计币安现货 BTC/USDT 的 20、50、200 日简单均线。每条均线各有 8 个葛兰碧信号，3 对均线各有金叉和死叉，共 30 类。使用下文同一套判定规则。只统计日线，不合并信号，不修改提醒状态。

- 默认截止 UTC 昨日，向前取 5 个日历年。`--end 2026-12-30` 可复算这次的区间。计算均线和前置信号时，额外使用前 365 天数据。可用 `--input-csv` 传入含预热期的连续 OHLCV 日线，另指定 `--output-dir results_csv` 避免覆盖在线基准。
- 信号日收盘确认，次日开盘为基价。次日算第 1 天，第 90 天收盘时，买入后上涨或卖出后下跌算命中，持平不算。观察期不足 90 天的信号只计入触发次数。每次触发分别计算，窗口可以重叠，结果不是账户回报。
- `results_90d/summary.csv` 为分组统计，`events.csv` 为逐次明细，`stats.json` 包含两者和分方向合计。用 `--output-dir` 更改输出目录。比例 0.1 表示 10%。
- `rate` 为命中数除以完整样本数。`mean_end` 依次为买入后平均涨幅、卖出后平均跌幅（负数表示反向）。`mean_best` 为平均最大有利幅度，`best_ever` 为单次最大有利幅度。`mean_days` 指第一次达到期间最高价或最低价的平均天数，不是连续上涨或下跌的天数。`mean_risk` 为相对基价的平均最大反向幅度，按正数表示。
- 明细里的 `move` 是 BTC 实际涨跌幅，`directional` 对卖出取反，用于衡量避险方向，不代表做空收益。未计手续费、杠杆或止盈止损。

## 原日线及周线提醒程序

对 BTC/USDT 最近 5 年的**已收盘日线和周线**计算 SMA50、SMA200，检测：

- 金叉、死叉：MA50/MA200。
- 葛兰碧八大法则：MA50 和 MA200 各自的 4 个买入点与 4 个卖出点。
- 输出完整历史信号、最新 K 线提醒，并记录已通知信号避免重复提醒。

> 这是量化条件提醒，不是收益回测或投资建议。规则是把原本带主观性的描述转为可执行条件，不预测未来。

## 安装与运行

需要 Python 3.10 或更新版本。在本目录执行：

```powershell
pip install -r requirements.txt
python btc_alerts.py
```

持续每小时检测一次：

```powershell
python btc_alerts.py --watch-minutes 60
```

也可在 Windows 任务计划程序中定时执行 `python btc_alerts.py`。默认输出到当前工作目录的 `results`，通知状态保存在 `results/alert_state.json`。删除状态文件会允许最新 K 线上的信号再次提醒。

常用选项：

```powershell
python btc_alerts.py --output-dir results --years 5
python btc_alerts.py --near-tolerance 0.01 --extreme-atr 2 --recovery-bars 5
python btc_alerts.py --input-csv my_btc_daily.csv
```

本地 CSV 必须含 `date,open,high,low,close,volume`。本地数据仍应包含分析起点前的预热数据，否则前 200 根 K 线及其趋势无法计算 MA200。

## 信号判定

所有判断只使用当前及此前的数据，在当前 K 线收盘后确认。默认均线趋势为当前均线相对 3 根 K 线前的变化率；绝对变化率不超过 0.1% 视为走平。同一根 K 线可能同时出现交叉信号和葛兰碧信号，它们会被分别保留。

| 信号 | 可执行条件 |
| --- | --- |
| 买入 1 | 价格上穿均线；均线由走平/下降转为上升。 |
| 买入 2 | 均线上升；此前 5 根内发生向下跌破，本根重新收复均线。 |
| 买入 3 | 均线上升；前一根最低价距均线 0～1% 且未跌破，收盘仍在均线上方；本根价格上涨并收于均线上方。 |
| 买入 4 | 收盘价首次进入 `MA - 2×ATR14` 下方；只在进入阈值时提醒，不连续重复。 |
| 卖出 1 | 价格下穿均线；均线由走平/上升转为下降。 |
| 卖出 2 | 均线下降；此前 5 根内发生向上突破，本根重新跌破均线。 |
| 卖出 3 | 均线下降；前一根最高价距均线 0～1% 且未突破，收盘仍在均线下方；本根价格下跌并收于均线下方。 |
| 卖出 4 | 收盘价首次进入 `MA + 2×ATR14` 上方；只在进入阈值时提醒，不连续重复。 |

葛兰碧第 4 点属于逆势偏离提醒，并不表示价格必然回归。`--near-tolerance`、`--recovery-bars` 和 `--extreme-atr` 可调整上述参数。

## 数据口径

- 数据源：币安现货公开接口 `https://data-api.binance.vision/api/v3/klines`，默认 `--symbol BTCUSDT`，无需 API Key。
- 日线：UTC 自然日，排除尚未收盘的当天。
- 周线：由日线聚合，UTC 周一至周日，排除尚未结束的本周。
- 历史范围：最近 5 个日历年；额外请求预热数据，确保区间内 MA200 和趋势判断有效。
- ATR：Wilder 平滑的 14 周期真实波幅。

## 输出文件

- `btcusdt_daily.csv`、`btcusdt_weekly.csv`：OHLCV、均线、趋势、ATR 和偏离值。
- `signal_history.csv`：最近 5 年全部信号，UTF-8 BOM 编码，可直接用 Excel 打开。
- `latest_alerts.csv`：最新已收盘日线、周线上的信号。
- `summary.json`：最新价格、三条均线及信号数量。
- `alert_state.json`：去重状态，不属于行情结果。

## 测试

```powershell
python -m unittest discover -s tests -v
```
