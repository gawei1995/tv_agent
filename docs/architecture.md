# TradingView 兼容股票交易 Agent 架构设计

状态：方案草案 1.0
核实日期：2026-07-10
适用范围：股票监控、分析、策略配置、回测/回放、预警、模拟交易、人工确认及受控自动交易

> 本文是产品和系统设计，不构成投资或法律意见。实盘前必须确认目标市场、券商、行情授权和适用监管要求。

> **当前 0.2 MVP 边界**：实际实现仅支持单一美股（NASDAQ/NYSE/AMEX）、本地示例或用户 CSV 回测、Pine 生成、人工可读报警 Inbox 和本地 Codex MCP。本文后续出现的独立行情、OMS、券商、paper/live 状态均为未启用的远期架构，不属于当前交付，也不会被 Webhook 或 MCP 调用。

## 1. 结论与关键决策

TradingView 对需求的支持不是简单的“支持/不支持”，而是三层边界：

1. **原生支持**：Pine 指标/策略、策略参数、Strategy Tester、Deep Backtesting、服务器告警、Webhook、Watchlist Alert，以及通过已集成券商的 Trading Panel 手工/one-click 下单。
2. **技术上需要外部系统**：Pine 不能直接把策略单发到真实交易所、TradingView 券商账户或 TradingView Paper Trading。真正的 OMS、风控、账户对账和券商 API 需要自建。
3. **授权上需要特别注意**：当前 TradingView 条款把 charts、alerts、webhooks 等内容限定为 display-only，并明确禁止将其用于自动交易、自动订单生成、算法决策、价格校验或机器风控，除非另有单独协议。官方 Webhook 页面也明确说明 Alerts 不是为自动交易设计的。

因此，本项目采用“**同一策略规范、两个运行时**”的架构：

- TradingView 运行时：用于 Pine 展示、单标的模拟回测、人工告警和人工研究。
- 内部运行时：使用独立授权行情，负责可复现回测、实时信号、确定性风控、OMS 和券商执行。
- 默认策略：来自 TradingView 的事件只进入展示/通知通道，不进入自动下单通道。
- 只有取得 TradingView 和相关数据商书面授权后，才允许把 TradingView Webhook 配置成自动执行信号源。

Pine FAQ 从纯技术角度提到外部工具可解析 Webhook 并执行，但现行使用条款和 Webhook 安全页给出了更严格的实际使用边界。上线门槛应以合同和书面授权为准，而不是只以技术可达为准。

## 2. TradingView 能力矩阵

| 需求 | TradingView 是否支持 | 设计结论 |
|---|---|---|
| 股票看盘、Watchlist、指标分析 | 支持 | 可作为研究和人工监控入口 |
| Pine 自定义指标和策略参数 | 支持 | 用 Pine v6 作为兼容目标之一 |
| 单标的历史回测和前向模拟 | 支持 | Broker Emulator 是模拟成交，不是真实券商撮合 |
| Deep Backtesting | 支持，Premium 及以上 | 最多 200 万 bars、100 万 trades；结果只在 Strategy Report |
| 多股票组合回测 | 不原生支持 | 每个 Pine strategy 一次只跑一个主标的；组合回测放内部引擎 |
| 策略/指标预警 | 支持 | Alert 运行在 TradingView 服务器，但需要用户在 UI 创建 |
| Webhook JSON POST | 支持 | 作为不可信、至少一次投递的外部事件处理 |
| Pine 直接真实下单 | 不支持 | Pine 订单只进入 Broker Emulator |
| 已集成券商的图表下单 | 支持 | 是用户点击订单票据/one-click，不等于 Pine 自动下单 |
| 面向个人的行情/指标 API | 不支持 | TradingView 官方 REST API 是券商接入 API，不是终端用户数据 API |
| 在自有网站嵌入完整 Pine/Alert/Tester | 不支持 | Advanced Charts/Trading Platform 不包含 Pine、Alerts、Strategy Tester 或 TradingView 行情 |

额外限制：

- Alert 只在实时 bar 触发，不会为历史订单补发通知。
- 创建 Alert 时，TradingView 保存脚本、参数、主标的和周期的服务器快照。之后修改脚本或参数不会更新已运行的 Alert，必须删除并重建。
- 普通 Alert 超过 3 分钟 15 次会自动停止；Watchlist Alert 每标的仍受该限制。
- Notification schedule 在非活跃时段会完全屏蔽 Webhook、邮件和推送；关键 Alert 必须显式审计为 `24/7` 或正确的交易时段。
- Webhook 仅接受 80/443 端口，要求接收方 3 秒内响应，不支持 IPv6，并要求 TradingView 账户启用 2FA。
- 对多数 `500-599` 响应，TradingView 5 秒后最多重发 3 次，一次触发最多投递 4 次，所以接收端必须幂等。

## 3. 目标架构

```mermaid
flowchart LR
    U["用户 / Agent UI"] --> CP["策略控制面"]
    CP --> REG["StrategySpec 版本库"]
    REG --> PC["Pine v6 编译器"]
    REG --> IC["内部策略 IR 编译器"]

    PC --> TV["TradingView 图表 / 回测 / 人工告警"]
    TV --> WH["Webhook Gateway"]
    WH --> INBOX["Inbox + 持久队列"]
    INBOX --> NOTICE["通知 / 人工研究"]

    DATA["独立授权行情"] --> NORMAL["标准化 / 交易日历 / 公司行动"]
    NORMAL --> HIST["历史数据快照"]
    NORMAL --> LIVE["实时行情流"]
    IC --> BT["回测 / 事件重放引擎"]
    HIST --> BT
    IC --> SIGNAL["实时信号引擎"]
    LIVE --> SIGNAL

    SIGNAL --> INTENT["OrderIntent"]
    INTENT --> RISK["确定性风控"]
    RISK --> APPROVAL["审批策略"]
    APPROVAL --> OMS["OMS / 执行路由"]
    OMS --> ADAPTER["券商适配器"]
    ADAPTER --> BROKER["券商 API / FIX"]

    NOTICE --> AUDIT["审计与可观测性"]
    SIGNAL --> AUDIT
    RISK --> AUDIT
    OMS --> AUDIT
    BROKER --> AUDIT
```

系统分为两个安全域：

- **控制面**：自然语言 Agent、策略配置、版本、编译、回测任务、部署审批和报表。
- **交易数据面**：行情、信号、风控、订单、成交、持仓和券商连接。

LLM Agent 只能生成策略草案、解释结果和发起结构化请求，不能持有券商密钥、绕过风控或直接调用券商下单。任何可交易行为都必须经过确定性规则和权限控制。

## 4. 统一策略规范 StrategySpec

`StrategySpec` 是唯一事实来源，并且不可变、可版本化。它可以编译为：

- Pine Script v6：在 TradingView 展示、人工验证和模拟回测。
- 内部策略 IR：在自有回测和实时信号引擎执行。
- 可选 JavaScript Custom Study：在取得 Advanced Charts 使用权并建设自有前端后用于展示。

示例：

```yaml
schema_version: "1.0"
strategy_id: st_ma_atr
version: 7
market: US
universe:
  - instrument_id: ins_aapl
    tradingview_symbol: NASDAQ:AAPL
    broker_symbol: AAPL
bar:
  timeframe: 5m
  session: regular
  timezone: America/New_York
  decision_on: bar_close
  adjustment: split_and_dividend
features:
  - { id: fast, type: sma, source: close, length: 20 }
  - { id: slow, type: sma, source: close, length: 50 }
  - { id: atr, type: atr, length: 14 }
rules:
  enter_long: { cross_over: [fast, slow] }
  exit_long: { cross_under: [fast, slow] }
sizing:
  method: risk_pct
  risk_pct: 0.005
  max_notional: 10000
orders:
  entry_type: market
  time_in_force: day
  stop_loss: { atr_multiple: 2.0 }
  take_profit: { atr_multiple: 4.0 }
risk_profile_id: risk_conservative_v3
execution:
  mode: paper
  confirmation: human
tradingview:
  automation_license: false
  alert_schedule: "24/7"
```

规范必须显式定义：

- 标的映射、交易所、币种、交易日历、时区和交易时段。
- K 线周期、复权方式、指标 warm-up、空值和舍入语义。
- 信号发生在 bar close、下一 bar open 还是 tick。
- 目标仓位还是订单增量，是否允许加仓、做空和隔夜。
- 订单类型、有效期、止损止盈、手续费、税费、滑点和流动性模型。
- 单笔/单标的/单策略/账户级风险限制。

策略状态机：

```text
DRAFT -> VALIDATED -> BACKTESTED -> PAPER -> SHADOW -> LIVE -> PAUSED/RETIRED
```

每次修改都生成新版本，不能原地改变已部署版本。发布物必须记录 `spec_hash`、编译器版本、Pine artifact hash 和内部 artifact hash。

### 4.1 双运行时一致性约束

首期只支持能够明确映射到 Pine 和内部引擎的 DSL 子集：

- 默认 `calc_on_every_tick=false`，只在确认收盘后出信号。
- 明确配置 `process_orders_on_close`，并在报告中说明下单/成交时点。
- 禁止 lookahead 和未来数据；检测跨周期 `request.*()` 的重绘风险。
- 默认禁止 Heikin-Ashi、Renko、Kagi 等合成价格作为执行回测价格。
- 同一份固定 OHLC golden dataset 逐 bar 对比两边指标值和信号。

TradingView 没有公开的无界面 Pine 执行 API，因此不能承诺任意 Pine 代码都能自动转换并完全一致。产品只对受限 DSL 子集提供一致性保证，任意 Pine 代码只能作为人工研究脚本。

## 5. TradingView Webhook 适配

标准事件示例：

```json
{
  "schema": "tv.signal.v1",
  "source_event_id": "dep_123:NASDAQ_AAPL:5m:1783684800:ENTRY_LONG:0",
  "deployment_id": "dep_123",
  "config_hash": "sha256:...",
  "strategy_version_id": "sv_7",
  "spec_hash": "sha256:...",
  "symbol": "NASDAQ:AAPL",
  "timeframe": "5m",
  "bar_time": "2026-07-10T14:00:00Z",
  "event_time": "2026-07-10T14:05:00Z",
  "event_type": "ENTRY_LONG",
  "order_ref": "LE",
  "price_hint": 215.30,
  "quantity_hint": 10
}
```

`price_hint` 和 `quantity_hint` 只能用于人类可读的解释或对照，不能直接成为真实订单参数。实盘价格、数量、购买力和持仓必须用独立授权行情及券商账户重新计算。

入口处理顺序：

1. 通过 HTTPS 443 接收；目标响应 p99 小于 500ms，先持久化再返回 `202`。
2. 使用高熵 endpoint token；数据库只存 token hash，日志必须脱敏。
3. 校验 TradingView 官方源 IP；若基础设施支持，再校验其官方文档描述的客户端证书字段。IP 不能作为唯一认证。
4. 严格校验 JSON Schema、部署状态、`spec_hash`、标的、周期、时间戳和新鲜度。
5. 原始 payload、payload hash 和接收时间写入 Inbox，然后异步处理。
6. 以 `(tenant_id, source, source_event_id)` 做唯一约束，重复投递只返回同一处理结果。
7. 在默认 `automation_license=false` 策略下，事件只能到 `NOTICE`，执行策略在代码层面阻止它生成 `OrderIntent`。

TradingView 当前官方文档没有提供 Webhook HMAC 或自定义认证头。所有 Webhook 都要视为不可信输入；不要在 URL 或消息里放券商账号、密码、API key 或其他敏感信息。

生产部署检查清单必须记录：

- TradingView 账户已启用 2FA。
- Webhook URL 为 HTTPS 443，公网 IPv4 可达。
- Alert 的策略版本、参数、标的、周期和 `spec_hash` 正确。
- Notification schedule 与交易需求一致，关键链路为 `24/7`。
- Alert 修改策略后已经删除并重建，而不是继续使用旧快照。
- 超过 3 分钟 15 次的高频场景已经改走内部实时引擎。

## 6. 回测与生产回放

“回溯”分为两种能力：

1. **历史回测**：在历史行情上评估策略表现。
2. **生产事件回放**：重建某一信号、风控结论和订单为何产生。

内部回测与实时引擎共享同一策略 IR，只替换时钟、行情源和成交模型。每次回测必须冻结：

- 策略版本、artifact hash 和引擎版本。
- 数据供应商、数据快照 ID、校验和、复权方式和授权信息。
- 交易日历、时区、历史指数/股票池成分，避免生存者偏差。
- 手续费、税费、滑点、延迟、流动性和随机种子。
- 所有参数、逐笔模拟成交、权益曲线和诊断日志。

成交模型至少支持：

- Market、Limit、Stop、Stop-Limit。
- 下一 tick/下一 bar 成交语义。
- 部分成交、成交量占比上限、价格滑移和网络延迟。
- 手续费、印花税、融资和借券成本。
- 公司行动、停牌、涨跌停/价格带、最小数量和 tick size。

评估指标除总收益外，至少包括：最大回撤、Sharpe/Sortino、利润因子、换手率、成本敏感度、容量、样本外表现、滚动前推和参数稳定性。

TradingView Strategy Tester 作为人工对照，不作为实盘事实源。其 Broker Emulator、K 线内路径假设、Bar Magnifier 和实时计算语义与真实券商均可能不同。

生产事件必须保留：

```text
event_time, ingest_time, trace_id, strategy_version,
data_snapshot/version, risk_policy_version, model_version,
account_snapshot, decision, approval, broker_order/fill
```

这样可以从任一成交反向追溯到信号、数据、策略、风控和审批人。

## 7. Agent、风控和执行边界

### 7.1 Agent 可以做什么

- 把自然语言需求转换为 `StrategySpec` 草案。
- 解释指标、回测结果、风险暴露和信号原因。
- 生成 Pine artifact 和部署检查清单。
- 发起回测、Paper 部署、暂停请求或人工审批请求。

### 7.2 Agent 不能做什么

- 直接读取或持有券商凭据。
- 根据自由文本绕过 Schema、权限或风控。
- 修改已经审批的策略/风险版本后继续实盘。
- 直接调用券商下单工具。
- 把新闻、网页、Pine 源码中的文字当作系统指令。

### 7.3 执行模式

| 模式 | 信号源 | 是否下真实订单 | 用途 |
|---|---|---:|---|
| `ALERT_ONLY` | TradingView 或内部引擎 | 否 | 展示、通知、人工研究 |
| `PAPER` | 内部授权行情 | 否 | 模拟账户和全链路演练 |
| `LIVE_CONFIRM` | 内部授权行情 | 用户确认后 | 受控实盘 |
| `LIVE_AUTO` | 内部授权行情 | 是 | 只有授权和上线门禁全部通过后开放 |
| `TV_LICENSED_AUTO` | TradingView Webhook | 是 | 仅在取得明确书面许可后存在，默认禁用 |

### 7.4 确定性预交易风控

- 全局、租户、账户、策略、标的五级 kill switch。
- 行情、现金、订单和持仓快照新鲜度检查；过期即 fail closed。
- 重复、乱序、过期信号和交易时段检查。
- 标的白名单、受限证券、做空资格、订单类型和 TIF。
- 单笔金额、价格偏离、数量和 fat-finger 限制。
- 仓位集中度、杠杆、购买力、日内亏损、最大回撤和订单频率。
- 停牌、价格带、涨跌停、T+1、整手规则等市场插件。
- 风险额度原子预占；订单终态后释放或转成持仓占用。
- 内部与券商持仓无法解释地不一致时，自动暂停相关账户。

关闭交易允许单人立即执行；重新开启实盘需要 MFA、权限校验，必要时双人审批。

## 8. OMS、幂等和对账

订单状态机：

```text
INTENT_CREATED
  -> RISK_APPROVED
  -> APPROVAL_PENDING
  -> SUBMITTING
  -> ACKED / WORKING
  -> PARTIALLY_FILLED
  -> FILLED / CANCELLED / REJECTED / EXPIRED
```

券商提交超时进入 `UNKNOWN`。系统必须先用确定性 `client_order_id` 查询券商，再决定补偿，绝不能盲目重试下单。

采用“至少一次传输、业务效果恰好一次”：

- Signal：`(deployment_id, instrument_id, timeframe, bar_time, action, sequence)` 唯一。
- OrderIntent：`(account_id, signal_id, intent_type)` 唯一。
- Order：使用券商支持的确定性 `client_order_id`。
- Fill：`(broker_account_id, broker_execution_id)` 唯一。
- Inbox/Outbox 与业务状态在同一数据库事务提交。
- 状态更新使用数据库版本号/CAS，防止乱序回调让状态倒退。
- 账户或账户+标的维度串行化关键下单过程。

系统启动、券商重连、提交超时和盘中定时执行以下对账：

```text
内部订单 <-> 券商订单 <-> 成交 <-> 持仓 <-> 现金
```

## 9. 核心数据模型

| 模型 | 关键字段/约束 |
|---|---|
| `Instrument` | exchange、currency、tick、lot、calendar |
| `SymbolMapping` | TradingView、行情商、券商 symbol，带有效期 |
| `StrategyVersion` | immutable spec、spec hash、编译 artifact hash |
| `Deployment` | 策略版本、账户、标的、模式、风险版本、状态 |
| `MarketDataSnapshot` | vendor、范围、复权、checksum、entitlement |
| `BacktestRun` | 策略版本、数据快照、引擎版本、参数和指标 |
| `WebhookEndpoint` | token hash、deployment、rotation、状态 |
| `SignalEvent` | source event ID、bar/event/ingest time、payload hash |
| `OrderIntent` | signal、account、目标仓位/增量、幂等键、状态 |
| `RiskDecision` | policy version、输入快照、verdict、原因 |
| `Approval` | approver、MFA context、decision、expiry |
| `Order` | client/broker order ID、状态版本、parent order |
| `Fill` | broker execution ID、price、quantity、fees |
| `PositionSnapshot` | account、instrument、quantity、cost、as-of |
| `AuditEvent` | actor、action、resource、trace、prev hash、event hash |
| `Inbox / Outbox` | 外部消息去重、事务性事件发布 |

券商凭据只保存 Vault/KMS 引用，不得进入普通数据库字段、Agent prompt、日志或审计 payload。

## 10. 核心 API

```text
POST /v1/agent/strategy-drafts
POST /v1/strategies
POST /v1/strategies/{id}/versions
POST /v1/strategy-versions/{id}:validate
POST /v1/strategy-versions/{id}:compile?target=pine_v6|internal

POST /v1/backtests
GET  /v1/backtests/{id}
POST /v1/deployments
POST /v1/deployments/{id}:promote
POST /v1/deployments/{id}:pause

POST /hooks/tradingview/{endpoint_token}

GET  /v1/signals
GET  /v1/order-intents
POST /v1/order-intents/{id}:approve
POST /v1/order-intents/{id}:reject
GET  /v1/orders
POST /v1/orders/{id}:cancel
GET  /v1/positions

POST /v1/trading/kill-switch
POST /v1/trading/resume
GET  /v1/audit-events
GET  /v1/events/stream
```

所有写 API 接受 `Idempotency-Key`。租户身份只从认证令牌取得，不能信任客户端 body 里的 `tenant_id`。

## 11. 推荐实现形态

首期采用模块化单体和独立 worker，而不是立即拆成大量微服务：

- API/控制面：Python + FastAPI + Pydantic。
- 策略/回测：Python 的确定性事件驱动内核；计算层可使用列式数据处理。
- 数据库：PostgreSQL；行情规模扩大后再引入专用时序/列式存储。
- 队列：MVP 可用 PostgreSQL Outbox + Redis Streams；吞吐扩大后换 NATS/Kafka。
- 前端：TypeScript/React；需要 TradingView 风格嵌入时再评估 Advanced Charts 许可。
- 密钥：云 KMS/Vault；日志与链路：OpenTelemetry + 指标/告警平台。
- 部署：MVP 用容器和托管 PostgreSQL；先做好双可用区、备份恢复和券商 egress allowlist，再考虑 Kubernetes。

执行 worker 与 Agent 服务必须使用不同身份、不同网络策略和最小权限。Agent 服务不能访问券商网络或密钥。

## 12. MVP 路线

### Phase 0：合规与接入验证

- 选择首个市场、券商和独立行情供应商。
- 书面确认 TradingView、行情商和券商的允许用途。
- 做 Pine -> Webhook -> Inbox PoC，但不接实盘。
- 验证券商 sandbox、查询订单、部分成交和 `client_order_id` 能力。

### MVP 1：监控、分析、回测、告警、Paper

- 受限 `StrategySpec` DSL 和 Pine v6 生成。
- 单市场历史数据、内部回测和 TradingView 人工对照。
- Watchlist、实时监控、Webhook 接收、站内通知。
- Paper OMS、基础风控、审计和事件回放。
- 只开放 `ALERT_ONLY` 和 `PAPER`。

### MVP 2：人工确认实盘

- 一个券商适配器和独立实时行情。
- 内部实时信号、完整 OMS、部分成交、取消、对账和 kill switch。
- 开放 `LIVE_CONFIRM`；每笔订单二次确认。
- TradingView 与内部引擎做 shadow parity 监控。

### V1：受限自动交易

- 仅由独立授权行情和内部信号驱动。
- 只对白名单账户、策略、标的和小额名义敞口开放。
- 高可用、灾备、异常补偿、职责分离和运营监控通过验收。
- 若要启用 TradingView Webhook 自动路径，另设合同/授权门禁。

### V2：自有 TradingView 风格终端

- 申请 Advanced Charts 或 Trading Platform。
- 接入自己的 Datafeed API 和 Broker API。
- Pine、告警、回测和 Bar Replay 仍由 TradingView.com 或内部引擎分别承担；嵌入库本身不提供这些服务。

## 13. 实盘上线验收门槛

- 同一 Webhook 重放 1,000 次，只落一条业务事件，不产生重复订单。
- 券商提交超时或服务重启后不重复下单。
- 行情、账户或持仓状态过期时 fail closed。
- 内部与券商持仓不一致时自动暂停。
- 任一订单可追溯到策略、数据、信号、风控版本和审批人。
- Paper/Shadow 经过完整观察期，无重复单、孤儿单和重大信号漂移。
- Kill switch、凭据轮换、跨租户隔离和灾备恢复演练通过。
- 数据授权、券商协议和适用监管审批均有记录。

## 14. 开工前必须确定的四项输入

1. 首个市场：A 股、港股、美股或其他市场。
2. 首个券商及其 Sandbox/API 能力。
3. 实时/历史行情供应商及机器使用授权。
4. 首期模式：建议从 `ALERT_ONLY + PAPER` 开始，再逐步到 `LIVE_CONFIRM`。

不同市场会显著改变交易日历、复权、T+1、整手、涨跌停、做空、税费和订单状态模型，因此不应在这四项确定前写死执行适配层。

## 15. TradingView 官方依据

- [Pine 策略与 Broker Emulator](https://www.tradingview.com/pine-script-docs/concepts/strategies/)
- [Pine 策略 FAQ：单标的回测与不能直接下真实订单](https://www.tradingview.com/pine-script-docs/faq/strategies/)
- [Pine Alerts、实时触发与服务器快照](https://www.tradingview.com/pine-script-docs/concepts/alerts/)
- [Pine 执行和数据限制](https://www.tradingview.com/pine-script-docs/writing/limitations/)
- [Deep Backtesting 限制](https://www.tradingview.com/support/solutions/43000666265-how-deep-backtesting-works/)
- [Webhook 配置、IP、端口、3 秒超时与 2FA](https://www.tradingview.com/support/solutions/43000529348-how-to-configure-webhook-alerts/)
- [Webhook 身份验证](https://www.tradingview.com/support/solutions/43000680459-webhook-authentication/)
- [Webhook 重发机制](https://www.tradingview.com/support/solutions/43000735201-webhook-resubmission/)
- [Webhook 凭据与“Alerts 并非为自动交易设计”说明](https://www.tradingview.com/support/solutions/43000722015-using-credentials-for-webhooks/)
- [Alert 触发限频](https://www.tradingview.com/support/solutions/43000690939-alert-was-triggered-too-often-and-stopped/)
- [Alert Notification schedule](https://www.tradingview.com/support/solutions/43000787196-notification-schedule-for-alerts/)
- [Trading Panel 下单方式](https://www.tradingview.com/support/solutions/43000786671-how-to-place-an-order-on-tradingview/)
- [TradingView 没有面向终端用户的行情/指标 API](https://www.tradingview.com/support/solutions/43000474413-i-need-access-to-your-api-in-order-to-get-data-or-indicator-values/)
- [Advanced Charts/Trading Platform 不支持 Pine、Alerts、Strategy Tester，且不附带行情](https://www.tradingview.com/charting-library-docs/latest/resources/Frequently-Asked-Questions/)
- [TradingView 当前使用条款，第 3 节](https://www.tradingview.com/policies/)
