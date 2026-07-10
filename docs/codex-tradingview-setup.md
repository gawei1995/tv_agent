# TradingView + Codex 本地使用说明

核实日期：2026-07-10
当前范围：单一美股、报警、模拟回测、人工决策；无真实下单。

## 1. 实际运行边界

```mermaid
flowchart LR
    C["Codex"] <-->|"本地 STDIO MCP"| A["Signal Desk 本地 Agent"]
    A --> D["本地示例 / 用户 CSV / SQLite Inbox"]
    A -->|"生成 Pine v6"| T["TradingView.com"]
    T -->|"TV 内行情"| P["Pine / Strategy Tester / 原生 Alert"]
    P -. "可选：公网 HTTPS Webhook，仅供 Inbox/人工查看" .-> A
```

- 可直接在 TradingView 内使用的是生成的 Pine 策略、Strategy Tester 和原生 Alert。
- 完整 Agent UI 运行在本地，不能作为普通第三方原生面板嵌进 TradingView.com。
- TradingView 行情留在 TradingView 内。本地 Agent 没有、也不会模拟一个 TradingView 行情 API。
- Codex 通过本地 MCP 调用 Agent；Agent 不反向调用 OpenAI 模型 API。

## 2. 启动本地 Dashboard

```bash
cd /path/to/tv_agent
python3 -m app.server
```

浏览器打开 <http://127.0.0.1:8000>。默认使用 `NASDAQ:AAPL`、`D`、`USD` 和确定性示例 K 线。

当前只允许以下 TradingView ticker ID：

- `NASDAQ:<ticker>`
- `NYSE:<ticker>`
- `AMEX:<ticker>`

无前缀代码、非美股交易所前缀、加密货币、外汇和期货命名空间会被后端拒绝。由于本地不接证券主数据，前缀和代码语法不能独立证明资产类型；Pine 在 TradingView 内还会要求 `syminfo.type == "stock"`，指数等非股票图表会停止运行。

## 3. 在 TradingView 中使用

1. 在 Dashboard 调整参数并成功运行一次回测。
2. 复制生成的 Pine v6，粘贴到 TradingView Pine Editor。
3. 打开与配置完全一致的美股和周期，保存并添加脚本到图表。
4. 在 Strategy Tester 查看 TradingView Broker Emulator 的模拟结果。
5. 创建 Strategy Alert，优先选择 `alert() function calls only`；部分 UI 版本显示 `Any alert() function call`。不要选择包含 `Order fills` 的选项，否则会混入 Broker Emulator 事件。
6. 不需要本地 Inbox 时，直接启用 TradingView App、弹窗、邮件等原生通知。

Alert 是创建时脚本、参数、标的和周期的服务器快照，并且只监控创建后的实时 bar，不会补发 Dashboard 中的历史回测信号。修改脚本或配置后，应删除旧 Alert 并重新创建。系统会校验 Pine 消息中的 `config_hash`，旧 Alert 会得到 `409 state_conflict`。

快慢均线等受指纹保护的参数在生成脚本中是常量。不要在 TradingView Strategy Properties 中改参数；只在 Dashboard/Codex 修改并激活，然后重新复制完整脚本。

### Webhook 与 localhost

TradingView 服务器不能访问 `127.0.0.1`、`localhost` 或私网地址。本地按钮可以测试 Inbox；若确实需要接收 TradingView Webhook，必须提供受控的公网 HTTPS 入口，再转发到本机服务，并满足 TradingView 的端口、超时和 2FA 要求。

Webhook 在本项目中只进入人工可读 Inbox，永远不会创建 OrderIntent 或调用券商。使用方式还应服从 TradingView 当前条款与数据许可。

## 4. 启用 Codex MCP

```bash
cd /path/to/tv_agent
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[mcp]'
codex mcp list
```

先复制 [`.codex/config.toml.example`](../.codex/config.toml.example) 为 `.codex/config.toml`，将模板中的 `/absolute/path/to/tv_agent` 替换为本机项目绝对路径。然后在 Codex 中打开并信任该项目；项目级配置只在 trusted project 中加载。模板已包含工具白名单和写操作审批，本地 `.codex/config.toml` 已被 Git 忽略。信任后重启 Codex，再使用 `/mcp` 检查 `tv_agent`。

工具分工：

| 工具 | 作用 | 安全属性 |
|---|---|---|
| `get_status` | 查看当前配置、数据边界和禁用状态 | 只读、闭域 |
| `preview_backtest` | 预览回测，不修改活动状态 | 只读、闭域 |
| `get_pine_script` | 为已激活配置生成脱敏 Pine | 只读、闭域 |
| `list_alerts` | 查看 SQLite Inbox | 只读、闭域 |
| `update_active_strategy` | 保存活动配置或匹配 K 线 | 写入、需审批 |

MCP 不暴露 Webhook token、Dashboard 密码、任意 URL、任意文件路径、券商或下单工具。

## 5. 行情与费用

零额外 API 费模式下：

- 实时/历史计算留在 TradingView 的图表、Pine 和 Strategy Tester 内。
- 本地回测只使用确定性示例或用户明确提供且有权使用的 CSV。
- Codex 使用现有 ChatGPT/Codex 计划额度；不配置 `OPENAI_API_KEY`。

TradingView 不向终端用户提供用于获取其行情或指标值的 API。Advanced Charts/Trading Platform 嵌入库同样不附带 TradingView 行情，而且不支持 Pine、Alerts 或 Strategy Tester。因此，把 TradingView 图表嵌入本地 Dashboard 并不能解决免费行情问题。

美国股票默认可使用 TradingView 提供的 Cboe 实时数据，但它不等同于完整的 NASDAQ/NYSE/Arca 官方交易所行情；主交易所数据可能需要额外订阅或通过支持的券商验证。

## 6. 验证

```bash
python3 -m unittest discover -s tests -v
.venv/bin/python -m unittest discover -s tests -v
node --check static/app.js
```

第二条命令会额外用官方 MCP 客户端启动真实 STDIO 子进程，完成初始化、工具枚举和 `get_status` 调用。

## 官方资料

- [Codex MCP 配置](https://developers.openai.com/codex/mcp)
- [官方 MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x)
- [TradingView Pine 策略](https://www.tradingview.com/pine-script-docs/concepts/strategies/)
- [TradingView Alert](https://www.tradingview.com/pine-script-docs/concepts/alerts/)
- [Strategy 的 `alert()` 条件](https://www.tradingview.com/support/solutions/43000597494-alerts-on-alert-function/)
- [TradingView Webhook 限制](https://www.tradingview.com/support/solutions/43000529348-how-to-configure-webhook-alerts/)
- [TradingView 终端用户 API 说明](https://www.tradingview.com/support/solutions/43000474413-i-need-access-to-your-api-in-order-to-get-data-or-indicator-values/)
- [Advanced Charts 能力边界](https://www.tradingview.com/charting-library-docs/latest/resources/Frequently-Asked-Questions/)
- [TradingView 使用条款](https://www.tradingview.com/policies/)
- [美国股票默认数据说明](https://www.tradingview.com/support/solutions/43000473924-is-us-stock-market-data-free-by-default/)
