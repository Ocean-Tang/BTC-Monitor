# BTC-Monitor

币安现货 BTC/USDT 日线信号监控与历史统计工具。使用 **MA20、MA50、MA200 日均线**，在 UTC 日线收盘后确认信号。只读取公开行情，无需币安 API Key，不访问交易账户、不下单。

> 历史统计不是收益保证。原提醒程序支持日线和周线，新的 `btc_monitor.py` 只发送日线提醒，统计基准为 `results_90d/stats.json`。

## 主要文件

| 路径 | 用途 |
| --- | --- |
| `btc_monitor.py` | 新主程序：30 类日线信号邮件、模拟持仓盈亏、止盈止损提醒、交易台账。 |
| `stats_90d.py` | 最近 5 年信号触发后统一 90 个自然日的统计；生成 CSV 和 JSON。 |
| `btc_alerts.py` | 原日线/周线提醒库；当前提供行情抓取、指标和信号规则，供其他脚本复用。 |
| `results_90d/stats.json` | 邮件使用的币安 BTCUSDT 统计快照及买卖合计，截至 2026-12-30。 |
| `results_90d/summary.csv` | 30 类信号的胜率、平均幅度、持续时间、风险。 |
| `results_90d/events.csv` | 557 条逐次信号明细，其中 535 条有完整 90 天观察期。 |
| `reports/BTC_90D.xlsx` | 旧 Yahoo BTC-USD 统计报表，并非当前币安基准。 |
| `monitor_data/logs/monitor.log` | 运行时自动生成的日志，按天轮转，保留30天；该目录不会提交到 Git。 |
| `data/btc_daily_warmup.csv` | 旧 Yahoo BTC-USD 日线，含额外预热数据，仅供历史复算。 |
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

- 数据源：币安现货 `BTCUSDT`，UTC 日线，USDT 计价；北京时间次日 08:00 收盘。
- 区间：2021-12-31 至 2026-12-30；均线和前置信号使用分析期前的预热数据。
- 信号：MA20、MA50、MA200 各自的葛兰碧 4 个买入点与 4 个卖出点，加上 3 对均线的金叉、死叉，共 30 类。
- 起算：信号日收盘确认，以次日开盘价为基价；第 90 天收盘判断方向，买入后上涨或卖出后下跌算命中，持平不算胜。
- 样本：共触发 557 次，完整观察 535 次；未满 90 天的 22 次只计触发次数。
- 信号各自统计，不合并共振信号，不重复过滤同一观察窗口，不计算手续费、杠杆和止盈止损。
- `summary.csv` 中比例为小数，`0.65` 表示 65%；`mean_end` 对卖出按方向取反，负值表示 BTC 反而上涨。
- `mean_best` 是买入后平均最大涨幅或卖出后平均最大跌幅，`best_ever` 是历史单次最大有利幅度；`mean_days` 是首次达到最高价或最低价的时间，不代表连续涨跌；`mean_risk` 是平均最大反向幅度。

## 复现统计

从币安公开行情复算当前基准；省略 `--end` 时默认截止 UTC 昨日：

```powershell
python stats_90d.py --end 2026-12-30 --output-dir results_90d
```

在线监控会检查统计来源与交易对。使用 `--input-csv` 离线复算时请指定单独目录，例如 `--output-dir results_csv`，以免覆盖币安基准。

## 测试

```powershell
python -m unittest discover -s tests -v
```

测试覆盖信号规则、90 天边界与收益方向、统计分组、交易录入与平仓、盈亏、止盈止损阈值、邮件内容、SMTP 认证流程和提醒去重。
