# BTC 信号邮件与持仓监控

`btc_monitor.py` 使用币安现货 BTC/USDT 的 MA20、MA50、MA200 日均线，覆盖 24 个葛兰碧信号和 6 个均线交叉。信号在 UTC 日线收盘后确认，只在首次发现时发送邮件。仅查询公开行情，无需币安 API Key，不访问账户、不下单。

## 1. 准备

在本目录执行：

```powershell
pip install -r requirements.txt
python btc_monitor.py monitor --dry-run
```

邮件中的胜率、平均涨跌幅、最大幅度等读取 `results_90d/stats.json`，使用最近 5 年、统一 90 天的统计。本次币安基准截至 2026-12-30。若仍是旧版或 CSV 基准，在线监控会拒绝混用。重新统计时执行：

```powershell
python stats_90d.py --output-dir results_90d
```

## 2. 配置邮件

以 QQ 邮箱 SSL 为例。密码应使用邮箱提供的 SMTP 授权码，不要使用登录密码。

```powershell
$env:SMTP_HOST="smtp.qq.com"
$env:SMTP_PORT="465"
$env:SMTP_SECURITY="ssl"
$env:SMTP_USERNAME="你的发件邮箱@qq.com"
$env:SMTP_PASSWORD="你的SMTP授权码"
$env:MAIL_FROM="你的发件邮箱@qq.com"
$env:MAIL_TO="你的收件邮箱@example.com"
python btc_monitor.py email-test
```

其他邮箱常用设置：

- SSL：`SMTP_PORT=465`，`SMTP_SECURITY=ssl`。
- STARTTLS：`SMTP_PORT=587`，`SMTP_SECURITY=starttls`。
- 多个收件人：`MAIL_TO="one@example.com,two@example.com"`。
- 无用户名和密码的本地 SMTP 可以不设置这两个变量。公网邮箱通常需要认证。

程序启动时会自动读取与 `btc_monitor.py` 同目录的 `.env`，因此可以把上述 `KEY=VALUE` 写入该文件，无需每次在终端设置。系统环境变量优先于 `.env`；`--email-to` 优先于 `MAIL_TO`。支持空行、注释、单双引号和 `export KEY=VALUE`，但不会执行文件中的命令或展开变量。

`.env.example` 只是字段模板，不会作为配置文件读取。可以执行 `Copy-Item .env.example .env` 后编辑 `.env`。真实授权码只保存在 `.env`，该文件已被 Git 忽略。以上 PowerShell 变量仅对当前终端有效；长期定时运行时，可以直接使用项目根目录的 `.env`。

## 3. 开始监控

```powershell
python btc_monitor.py monitor
```

持续运行，每24小时检查一次：

```powershell
python btc_monitor.py monitor --watch-minutes 1440
```

也可以让 Windows 任务计划程序每天 08:15（香港时间）运行一次 `monitor`，避开 UTC 日线刚收盘的时间。命令行 `monitor` 比旧提醒程序的 `run_once` 更适合本任务，不会输出周线信号。

在线监控要求最近 800 根 UTC 日线连续，最新一根须为 UTC 昨日。缺日或行情异常时记录错误并停止本轮，不用旧价格发信。`--input-csv` 可回放历史 BTCUSDT 日线，不检查是否更新至昨日。

邮件内容：

- 信号名称、规则、触发日期和收盘价。
- 触发次数、有效样本数、命中数、90天胜率。
- 90天平均收益或跌幅、平均及历史单次最大有利幅度。
- 平均最大反向幅度、平均达峰或达底天数。
- 当前 MA20、MA50、MA200，以及已录入持仓的实时估值（按最新已收盘日线）。
- 样本少于10次时显示低样本提示。

止盈价或止损价被日线收盘触及时，也会发送邮件。同一信号和同一持仓阈值只提醒一次。邮件成功提交 SMTP 后才写入去重状态。

## 4. 录入与管理交易

以下是格式示例，请替换成真实成交数据。按金额或百分比设置止盈止损均可。

```powershell
python btc_monitor.py trade add --date 2026-12-01 --price 50000 --quantity 0.02 --signal "MA200 买入点4" --stop-loss-pct 18 --take-profit-pct 30
python btc_monitor.py trade list
python btc_monitor.py trade strategies
```

使用指定价格：

```powershell
python btc_monitor.py trade add --date 2026-12-01 --price 50000 --quantity 0.02 --stop-loss 41000 --take-profit 65000
```

实际卖出后结束该笔监控：

```powershell
python btc_monitor.py trade close --id T0001 --date 2026-12-20 --price 55000
```

买卖价、止损价、止盈价和盈亏均按 USDT 计。为兼容旧台账，JSON 仍保留 `cost_usd`、`realized_pnl_usd`、`unrealized_pnl_usd` 字段名。旧 BTC-USD 持仓不会自动换算；监控会跳过并记录警告。

## 5. 数据与限制

- `monitor_data/trades.json`：交易台账。
- `monitor_data/alert_state.json`：邮件去重状态。
- `monitor_data/latest_status.json`：最近一次行情、信号和持仓快照。
- `monitor_data/logs/monitor.log`：运行日志。记录启动和结束、耗时、行情日期与收盘价、三条均线、信号、持仓盈亏、止盈止损事件、邮件提交结果以及完整异常堆栈。日志每天本地时间零点轮转，保留最近30个历史文件。邮箱地址和 SMTP 密码会在写入前自动脱敏，日志不记录交易备注。
- 盈亏按最新已收盘日线估值，不是交易所实时价格。
- 止盈止损按日线收盘判断，只提醒，不自动平仓。盘中可能提前穿越阈值，实际成交也可能有滑点。
- 暂时只记录 BTC 现货买入和卖出，不处理做空、杠杆、手续费、部分平仓或资金费率。
- 历史统计窗口可能重叠。胜率和涨跌幅不是未来收益保证。

测试：

```powershell
python -m unittest discover -s tests -v
```
