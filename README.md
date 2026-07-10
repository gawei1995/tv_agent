# Signal Desk：单一美股 TradingView 报警 Agent

一个已经可以本地运行的基础版本，提供单一美股 SMA 交叉监控、历史回测、TradingView Pine v6 脚本、Webhook 报警接收、重复事件去重，以及供 Codex 调用的本地 MCP 服务。

本版本明确禁用真实下单：所有成交都是内部或 TradingView Broker Emulator 的模拟结果，Webhook 只会写入报警 Inbox。系统不连接券商、不读取 TradingView 行情 API，也不需要 OpenAI API Key。

## 已实现

- 单一美股快/慢 SMA 交叉策略配置；仅接受 `NASDAQ:`、`NYSE:`、`AMEX:` 前缀并固定为 USD。
- 确认收盘产生报警，下一根开盘模拟成交，避免前视。
- 手续费、滑点、仓位比例、权益曲线、最大回撤和信号记录。
- 内置确定性示例 OHLCV，也可在页面上传单标的 CSV。
- 自动生成带配置指纹的 Pine Script v6；内部 `slippage_bps` 只写入说明，不会冒充 TradingView 的 tick 滑点设置。
- TradingView 兼容 JSON Webhook，SQLite 持久化并按 `source_event_id` 幂等去重。
- 当前单标的策略配置和 K 线快照持久化，服务重启后继续校验同一报警上下文。
- 响应式本地 Dashboard，不依赖前端 CDN 或 Python 第三方包。
- 健康检查、输入校验和明确的 `execution_enabled=false` 安全标记。
- 本地 STDIO MCP：Codex 可读取状态、预览回测、生成 Pine、查看报警，并在用户审批后保存活动策略。

## 运行

要求 Python 3.11 或更高版本。

```bash
cd /path/to/tv_agent
python3 -m app.server
```

也可以：

```bash
./scripts/run.sh --host 127.0.0.1 --port 8000
```

打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)。

默认数据库位于 `.runtime/tv_agent.db`。本地回环地址默认不启用 Dashboard 登录。

### 启用 Codex MCP

HTTP Dashboard 保持 Python 标准库零依赖。只有使用 Codex MCP 时才安装官方 MCP SDK：

```bash
cd /path/to/tv_agent
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[mcp]'
```

仓库包含 [`.codex/config.toml.example`](.codex/config.toml.example)。复制为 `.codex/config.toml`，把三个 `/absolute/path/to/tv_agent` 替换为本机项目绝对路径。该配置将 MCP 限定为五个本地工具，并要求 `update_active_strategy` 获得明确审批。随后在 Codex 中打开并信任此项目，重启 Codex，使用 `/mcp` 检查 `tv_agent`；项目级 MCP 配置只会在 trusted project 中加载：

| MCP 工具 | 行为 | 是否改状态 |
|---|---|---|
| `get_status` | 当前美股配置、数据边界、下单禁用状态 | 否 |
| `preview_backtest` | 预览当前快照或显式 K 线回测 | 否 |
| `get_pine_script` | 为已激活配置生成脱敏 Pine v6 | 否 |
| `list_alerts` | 查看本地报警 Inbox | 否 |
| `update_active_strategy` | 校验、回测并保存活动策略 | 是，需审批 |

这条链路是“Codex 调用本地 Agent”，不会从 Agent 调用 OpenAI 模型 API。Codex 本身仍受现有 ChatGPT/Codex 计划额度约束。若移动项目目录，需要同步更新本地 `.codex/config.toml` 中的绝对路径；该本机配置已被 Git 忽略。

公开监听时服务会强制要求 HTTPS 公共地址、至少 32 位 Webhook token 和 Dashboard 登录密码：

```bash
TV_AGENT_WEBHOOK_TOKEN='replace-with-at-least-32-url-safe-chars' \
TV_AGENT_DASHBOARD_TOKEN='replace-with-a-strong-dashboard-password' \
TV_AGENT_PUBLIC_BASE_URL='https://alerts.example.com' \
python3 -m app.server --host 0.0.0.0 --port 8000
```

Dashboard 的 Basic Auth 用户名固定为 `agent`。Webhook 本身不使用 Dashboard 密码；Pine 脚本和 HTTP 日志会隐藏 Webhook token。

Python 服务本身监听 HTTP；公网部署时不得直接暴露该端口，只允许受控的 HTTPS 反向代理访问。

## 测试

基础测试只使用 Python 标准库；安装 MCP extra 后还会执行真实 STDIO 初始化与工具调用测试：

```bash
python3 -m unittest discover -s tests -v
.venv/bin/python -m unittest discover -s tests -v
node --check static/app.js
```

当前覆盖策略计算时点、下一根开盘模拟成交、美股边界、参数与 OHLC 校验、Pine JSON 字段、Webhook 校验、幂等去重、API、MCP 和静态页面。

## CSV 格式

页面支持本地上传，不会把文件发送到第三方。列名不区分大小写：

```csv
timestamp,open,high,low,close,volume,symbol,timeframe
2026-07-01,210.0,213.0,209.0,212.5,32000000,NASDAQ:AAPL,D
2026-07-02,212.7,214.2,211.4,213.8,29500000,NASDAQ:AAPL,D
```

时间必须严格递增，至少需要 `slow_period + 2` 根 K 线。浏览器上传要求包含 `symbol/timeframe`，且必须与策略配置严格一致；`symbol` 必须使用支持的美股交易所命名空间，例如 `NASDAQ:AAPL` 或 `NYSE:BRK.B`。本地没有证券主数据，只能验证前缀和代码语法；生成的 Pine 会在 TradingView 内继续要求 `syminfo.type == "stock"`。浏览器和后端都限制为 5 MB、10,000 根。默认 TradingView 日线周期写作 `D`。

## 接入 TradingView

1. 在 Dashboard 调整参数并复制生成的 Pine v6 脚本。
2. 粘贴到 TradingView Pine Editor，保存并添加到配置指定的单一标的和周期图表；上下文不一致时脚本会停止并报错。
3. 创建 Strategy Alert，优先选择 `alert() function calls only`；部分 UI 版本显示 `Any alert() function call`。不要选择包含 `Order fills` 的选项。
4. 填写系统显示的 Webhook URL，并把 Notification schedule 设为所需时段。

均线周期等受 `config_hash` 保护的参数已固化在 Pine 中。不要在 TradingView Strategy Properties 中改参数；需要调整时回到 Dashboard 或 Codex，先保存活动策略，再重新复制脚本并重建 Alert。

本地 `127.0.0.1` URL 只能用于页面内测试，TradingView 无法访问。真实接收需要把服务部署到公网 HTTPS 443、启用 TradingView 2FA，并配置防火墙、证书验证和高熵 token。Pine 注释不会包含 token，完整 URL 只在已认证 Dashboard 中显示。即使收到 `ENTRY_LONG` 或 `EXIT_LONG`，本版本也不会创建订单。

内部引擎与 Pine 使用相同的 SMA 信号、确认收盘和下一根开盘时点；模拟收益仍可能因 TradingView 的 tick 撮合、整股舍入和滑点模型不同而有差异。

TradingView Alert 只监控创建后的实时 bar，不会补发页面中的历史回测信号。策略参数变化会产生新的 `config_hash`；旧 Alert 的 Webhook 会返回 `409 state_conflict`，因此必须删除并重建 Alert。

### 行情边界

TradingView 可以在其网站内为图表、Pine、Strategy Tester 和 Alert 提供行情，但没有面向终端用户、供本地 Agent 拉取实时或历史数据的 API。当前本地 Sandbox 因此只使用确定性示例、已保存快照或用户显式上传的单标的 CSV；它不会抓取 TradingView 页面或伪装成实时行情。

零额外行情 API 费的推荐用法是：在 TradingView 内完成真实行情相关的 Pine 回测与原生报警，本地 Agent 只负责策略配置、离线验证和人工可读 Inbox。详见 [TradingView + Codex 使用说明](docs/codex-tradingview-setup.md)。

## API

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/healthz` | 服务状态与下单禁用标记 |
| `GET` | `/api/bootstrap` | 示例行情、默认配置、回测结果、Pine 脚本 |
| `POST` | `/api/backtest` | 对单标的 OHLCV 运行回测 |
| `GET` | `/api/alerts` | 查询已接收报警 |
| `GET` | `/api/pine` | 为当前已激活配置生成 Pine 脚本 |
| `POST` | `/hooks/tradingview/{token}` | 接收 TradingView JSON 报警 |

普通 JSON 请求体最大 5 MB，Webhook 最大 64 KB；回测最多 10,000 根 K 线，Inbox 最多保留 10,000 条且只持久化已知字段，报警查询最多返回 200 条。错误统一为 `{"error":{"code":"...","message":"..."}}`；同一 `source_event_id` 携带不同 payload 会返回 `409 idempotency_conflict`，过期策略或并发修改返回 `409 state_conflict`。

`POST /api/backtest` 必须回传最近一次 `/api/bootstrap` 或成功回测响应中的 `state_revision`，并标记 `data_source` 为 `deterministic_demo` 或 `user_supplied`，以防 Dashboard 与 MCP 并发覆盖。

完整的后续架构、风控和演进路线见 [系统架构设计](docs/architecture.md)。换电脑继续开发时，直接执行 [迁移到另一台电脑 SOP](docs/migrate-to-another-computer.md)。
