# BTC-Monitor

BTC-USD 日线信号监控与历史统计工具。当前分析使用 **MA20、MA50、MA200 日均线**，在 UTC 日线收盘后确认信号；交易监控只计算现货持仓，不连接交易所、不自动下单。

> 历史统计不是收益保证。原提醒程序支持日线和周线，新的 `btc_monitor.py` 只发送日线提醒，统计基准为 `results_90d/stats.json`。

## 主要文件

| 路径 | 用途 |
| --- | --- |
| `btc_monitor.py` | 新主程序：30 类日线信号邮件、模拟持仓盈亏、止盈止损提醒、交易台账。 |
| `stats_90d.py` | 最近 5 年信号触发后统一 90 个自然日的统计；生成 CSV 和 JSON。 |
| `btc_alerts.py` | 原日线/周线提醒库；当前提供行情抓取、指标和信号规则，供其他脚本复用。 |
| `results_90d/stats.json` | 本次邮件提醒使用的基准统计快照，截至 2026-12-29。 |
| `results_90d/summary.csv` | 30 类信号及买卖合计的胜率、平均幅度、持续时间、风险。 |
| `results_90d/events.csv` | 575 条逐次信号明细，其中 552 条有完整 90 天观察期。 |
| `reports/BTC_90D.xlsx` | 可筛选的统计报表，包含统计汇总、逐次明细和日线行情。 |
| `monitor_data/logs/monitor.log` | 运行时自动生成的日志，按天轮转，保留30天；该目录不会提交到 Git。 |
| `data/btc_daily_warmup.csv` | 复现本次统计的 BTC-USD 日线，含额外预热数据。 |
| `README_monitor.md` | 邮件配置、每天定时运行、录入交易、止盈止损的使用说明。 |
| `README_ALERTS.md` | 原日线/周线提醒程序和信号规则说明。 |

原提醒程序的详细信号定义在 [原使用说明](README_ALERTS.md)，新监控程序的配置步骤在 [监控使用说明](README_monitor.md)。

## 快速开始

需要 Python 3.10 或更新版本。在本目录执行：

```powershell
pip install -r requirements.txt
python btc_monitor.py monitor --dry-run
```

配置 SMTP 环境变量后先测试邮件：

```powershell
python btc_monitor.py email-test
```

每天运行一次，或每 24 小时循环：

```powershell
python btc_monitor.py monitor
python btc_monitor.py monitor --watch-minutes 1440
```

录入真实买入（以下数值仅为格式示例，请替换）：

```powershell
python btc_monitor.py trade add --date 2026-12-01 --price 50000 --quantity 0.02 --signal "MA200 买入点4" --stop-loss-pct 18 --take-profit-pct 30
python btc_monitor.py trade list
```

实际卖出后结束监控：

```powershell
python btc_monitor.py trade close --id T0001 --date 2026-12-20 --price 55000
```

交易和去重状态写入 `monitor_data/`，该目录已加入 Git 忽略规则。不得把 `.env`、SMTP 授权码或真实交易数据提交到仓库。

## 统计口径

- 数据源：Yahoo Finance `BTC-USD`，UTC 日线，美元计价。
- 区间：2021-12-30 至 2026-12-29；均线和前置信号使用分析期前的预热数据。
- 信号：MA20、MA50、MA200 各自的葛兰碧 4 个买入点与 4 个卖出点，加上 3 对均线的金叉、死叉，共 30 类。
- 起算：信号日收盘确认，以次日开盘价为基价；第 90 天收盘判断方向，买入后上涨或卖出后下跌算命中，持平不算胜。
- 样本：共触发 575 次，完整观察 552 次；未满 90 天的 23 次只计触发次数。
- 信号各自统计，不合并共振信号，不重复过滤同一观察窗口，不计算手续费、杠杆和止盈止损。
- `summary.csv` 中比例为小数，`0.65` 表示 65%；`mean_end` 对卖出按方向取反，负值表示 BTC 反而上涨。
- `mean_best` 是买入后平均最大涨幅或卖出后平均最大跌幅，`best_ever` 是历史单次最大有利幅度；`mean_days` 是首次达到最高价或最低价的时间，不代表连续涨跌；`mean_risk` 是平均最大反向幅度。

## 复现统计

本地 CSV 已包含预热数据，不依赖网络即可复算：

```powershell
python stats_90d.py --end 2026-12-29 --input-csv data/btc_daily_warmup.csv --output-dir results_90d
```

不带 `--input-csv` 时从 Yahoo Finance 获取行情，默认截止 UTC 昨日并向前取 5 年。更新统计后，邮件将读取新生成的 `results_90d/stats.json`。

## 测试

```powershell
python -m unittest discover -s tests -v
```

测试覆盖信号规则、90 天边界与收益方向、统计分组、交易录入与平仓、盈亏、止盈止损阈值、邮件内容、SMTP 认证流程和提醒去重。
