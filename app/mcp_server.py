"""Local STDIO MCP adapter for Codex.

This module intentionally exposes no order, broker, arbitrary URL, or arbitrary
filesystem tools.  The optional official MCP SDK is loaded only when this entry
point is used, so the standard-library HTTP dashboard can still run by itself.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Callable, TypeVar

from app.service import SignalDeskService, load_service


T = TypeVar("T")

SERVER_INSTRUCTIONS = (
    "Signal Desk 只管理单一美股（NASDAQ/NYSE/AMEX）的本地策略配置、"
    "沙盒回测、Pine v6 脚本和报警 Inbox。真实下单永久禁用；"
    "不得声称本地数据是 TradingView 实时行情，不得请求券商凭据，"
    "也不得把 TradingView 警报用于自动交易。"
)


def build_mcp_server(service: SignalDeskService) -> Any:
    """Build a FastMCP server around an already configured local service."""

    try:
        from mcp.server.fastmcp import FastMCP
        from mcp.server.fastmcp.exceptions import ToolError
        from mcp.types import ToolAnnotations
    except ImportError as exc:  # pragma: no cover - exercised by CLI smoke test
        raise RuntimeError(
            "MCP 可选依赖未安装；请运行：python3 -m pip install -e '.[mcp]'"
        ) from exc

    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    local_write = ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    )
    mcp = FastMCP("Signal Desk", instructions=SERVER_INSTRUCTIONS)

    def call(operation: Callable[[], T]) -> T:
        try:
            return operation()
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool(annotations=read_only)
    def get_status() -> dict[str, Any]:
        """读取本地 Agent 状态、当前单一美股配置及下单禁用标记。"""

        return call(service.status)

    @mcp.tool(annotations=read_only)
    def preview_backtest(
        bars: list[dict[str, Any]] | None = None,
        config_overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """运行不落库的沙盒回测；省略 bars 时使用当前本地快照。"""

        return call(
            lambda: service.preview_backtest(
                bars=bars,
                config_overrides=config_overrides,
                include_series=False,
            )
        )

    @mcp.tool(annotations=read_only)
    def get_pine_script() -> dict[str, Any]:
        """为已激活配置生成脱敏 Pine v6；不修改状态或联系 TradingView。"""

        return call(service.pine_script)

    @mcp.tool(annotations=read_only)
    def list_alerts(limit: int = 20) -> dict[str, Any]:
        """读取本地 SQLite 报警 Inbox；结果不会触发任何订单。"""

        return call(lambda: service.alerts(limit))

    @mcp.tool(annotations=local_write)
    def update_active_strategy(
        config_overrides: dict[str, Any] | None = None,
        bars: list[dict[str, Any]] | None = None,
        use_demo_data: bool = False,
    ) -> dict[str, Any]:
        """校验、回测并保存活动策略；更换标的需匹配 bars 或日线示例。"""

        return call(
            lambda: service.update_active_strategy(
                overrides=config_overrides,
                bars=bars,
                use_demo_data=use_demo_data,
            )
        )

    return mcp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="运行 Signal Desk 本地 MCP 服务")
    default_db = os.environ.get("TV_AGENT_DB_PATH")
    if default_db is None:
        default_db = str(Path(__file__).resolve().parents[1] / ".runtime" / "tv_agent.db")
    parser.add_argument(
        "--db",
        default=default_db,
        help="与本地 Dashboard 共用的 SQLite 路径",
    )
    args = parser.parse_args(argv)
    db_path = Path(args.db).expanduser().resolve()

    try:
        service = load_service(db_path)
        mcp = build_mcp_server(service)
    except (RuntimeError, ValueError) as exc:
        parser.error(str(exc))
    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["SERVER_INSTRUCTIONS", "build_mcp_server", "main"]
