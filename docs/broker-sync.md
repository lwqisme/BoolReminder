# 用 IBKR 和长桥同步美股与期权

长桥沿用服务器的 OAuth。IBKR 使用只读的 Flex Web Service，服务器直接取报表。以下两份查询都选同一个实盘账户。无需开启 TWS、IB Gateway，也无需提供交易密码。

## 在 IBKR 客户端门户设置

1. 登录 [IBKR 客户端门户](https://www.interactivebrokers.com/sso/Login)。打开「业绩与报告」→「Flex 查询」(Performance & Reports → Flex Queries)，部分界面在「报告」(Reporting) 下。
2. 找到 **Flex Web Service Configuration**，点齿轮启用并保存。记录 Current Token，留意到期日。如果已有令牌，不要重新生成，以免其他应用断开。[官方说明](https://www.interactivebrokers.com/docs/web-api/flex-web-service/client-portal-configuration/enable-and-create-access-token)
3. 在 **Activity Flex Query** 旁点 +，名称可用 `BoolReminderActivity`。选 **Trades → Executions** 和 **Open Positions → Summary**。只选这两个明细级别，持仓按报告期末汇总。保存时记下 Query ID。
4. 在 **Trade Confirmation Flex Query** 旁点 +，名称可用 `BoolReminderFills`。选 **Trade Confirmations → Executions**，保存并记下另一个 Query ID。
5. 两份查询的输出均选 **XML**，日期选 **yyyyMMdd**，时间选 **HHmmss**，分隔符选分号，时区可选时用纽约。选择最近的滚动时间段，成交确认包含今天。程序会通过 Flex API 分别请求最近 365 天和 7 天。不要汇总订单、合并账户或过滤掉已平仓交易。

| 区段 | 需要的字段，界面名称可能有空格 |
|---|---|
| 三个区段都选 | Client Account ID、Currency、Asset Class、Symbol、Underlying Symbol、Multiplier、Expiry、Put/Call、Strike、Level of Detail |
| 两个成交区段另选 | Trade ID、IB Execution ID 或 Exec ID、Trade Date、Date/Time、Buy/Sell、Quantity、Trade Price 或 Price、Transaction Type |
| Open Positions 另选 | Report Date、Position 或 Quantity |

不确定字段名时，可以在上述三个区段分别选全部字段。保持明细级别不变。系统只保存核对需要的交易和持仓字段。[成交确认字段](https://www.ibkrguides.com/reportingreference/reportguide/trade%20confirmation%20configuration.htm) · [活动报表字段](https://ibkrguides.com/reportingreference/reportguide/tradesfq.htm)

## 在 Mac 上完成接入

双击项目 scripts 目录里的「接入IBKR.command」。在终端依次输入两个查询 ID 和令牌，令牌输入时不回显。通过 SSH 在服务器上检查报表，凭证保存在挂载配置目录的独立文件，权限 600。不要把令牌发到聊天、URL、Git 或命令行参数里。

- 接入前持续使用原有快照。以初始化时最后的记账日为界，保留截至该日的历史，只追加其后两家券商的成交。请确认截止日已记完整，服务器可重做预览。
- 只有两份查询来自相同账户、日期范围覆盖需要的区间、合约能识别、两家合计持仓与逐笔回放一致时，程序才会启用新来源。旧表缺少券商归属，因此迁移核对是逐标的合计。IBKR 用活动报表期末持仓，加上以后已经出现在成交确认中的交易推算盘中持仓，无法独立验证尚未出现在报表中的盘中成交。
- 正式启用后旧上报接口会关闭，保留原始数据、策略绑定、初始投入和每月投入。此时可在 Google 表格里点 **Trade Sync → Delete Auto Triggers** 停止旧脚本。服务端关闭接收不会删除 Google 端触发器。
- 新数据有缺口时保留上次核对成功的快照，暂停使用过期数据发送定时策略信号。拆股、转仓、到期、行权、指派、空头和非标准合约可能需要单独核对，程序不会自动编造补差成交。范围为普通美元美股、ETF 和标准美股期权。
- 在服务器项目目录使用 `docker exec boll-reminder python -m trade_sync.broker_sync status` 查看状态，`docker exec boll-reminder python -m trade_sync.broker_sync sync` 立即重试。对账差异仅存放在服务器的 `data/trade_sync/brokers/check.json`。需要回滚时先核对旧表的滞后时间，再运行 `docker exec -it boll-reminder python -m trade_sync.broker_sync rollback`，将恢复旧表接收和原有快照。
- 定时任务采用北京时间，在 22 点至次日 5 点每小时的 09、24、39、54 分运行，另在 08:09、20:09 补同步。23:30 发送信号前会检查同步结果。报表有延迟，不适用于实时交易。同步程序没有下单功能。

切换成功后，回撤、策略实验室页面和信号接口会要求登录。使用 HTTPS 访问，用户名为 `bool`，密码为现有网站更新密码。Flex Token 只用于报表查询。

### 交易报表

从 BOLL 首页或参数实验室打开「交易报表」。`/portfolio/holding` 显示持仓，`/portfolio/sold` 显示已卖出。页面和数据接口 `/portfolio/report` 始终要求同一套网站登录凭据。只读取通过核对的记录，不触发券商同步、下单或表格上报。

- 默认使用历史成交、已核实的补录和两家券商的逐笔成交。选择「原表快照」可对照迁移时保留的历史数据与当时的报价。原表快照依赖 `data/trade_sync/by_symbol/` 和 `latest/trades_latest.json`，请和 `brokers/baseline.json` 一起保留。
- 原表同一行买卖优先配对。没有原表配对的卖出按先进先出扣减，原表未标记券商，已标记的成交仅匹配同券商。部分卖出按数量分摊买入成本。报表按原表规则排除 AAC，按美元汇总，不含佣金、分红和税费。股数可含零股，标准期权数量按张统计，金额按每张 100 股计算。
- Holding 按持仓成本降序，Sold 按已实现盈亏升序。盈亏率按汇总盈亏除以对应成本计算。期初成本缺失的标的保留数量和可取得的市值，未填目标的标的留空「剩余可买」。点击标的查看批次，筛选后可以在浏览器本地导出 CSV。
- 股票取长桥最新成交价，期权取项目已有的 Polygon 日终报价。请求时按需刷新，失败时保留成交明细并标记缺价。最新同步未通过时显示上次成功时间，页面的刷新按钮只重新读取快照和行情缓存。

### 迁移对账

迁移时可以在服务器的私有 baseline.json 中为已人工核实的历史差异保留 verified_history，其中包括原截止日 asof、账户摘要 account_hash、券商报表原始成交标准化后的 executions，以及原截止日报表持仓 statement_positions。旧表没有交易记录的期初持仓 opening_positions 只参加数量核对，不进入成本、回测或交易信号。核对时须验证截止日、当前两次余额，并避免重复补录。此文件只在服务器保存，重新 init 会重置迁移副本。请先备份并核实差异，不要对正在使用的副本直接重新初始化。
